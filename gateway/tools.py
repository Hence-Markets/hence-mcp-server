"""The tools an agent can call. Four of them, all reads.

A tool handler takes validated arguments and an Upstream, and returns a plain dict. It raises
ToolError for anything the calling model can act on (a bad argument, a thesis that is not
public, Hence not answering); the protocol layer turns that into an error result the model
reads. A handler never returns an empty list in place of a failed read: when one of two sources
fails, the result says which one and is marked partial.

Why so few tools: every tool's description is paid for in the caller's context on every turn,
and a model picks better among four clear tools than among forty thin ones.
"""
import base64
import concurrent.futures
import json
import os
import re
import threading
import time

from . import config, shape
from . import appauth
from .upstream import Expired, NotFound, Unavailable

WORKSPACE = '/api/thesis-workspace'


class ToolError(Exception):
    """A failure to tell the model about, in a sentence it can act on."""


# ── argument reading ────────────────────────────────────────────────────────────────────────

def _string(args, key, limit, default=''):
    v = args.get(key, default)
    if v is None:
        return default
    if not isinstance(v, str):
        raise ToolError('`%s` must be text.' % key)
    v = v.strip()
    if len(v) > limit:
        raise ToolError('`%s` is too long (at most %d characters).' % (key, limit))
    return v


def _integer(args, key, low, high, default):
    v = args.get(key, default)
    if v is None:
        return default
    if isinstance(v, bool) or not isinstance(v, int):
        raise ToolError('`%s` must be a whole number.' % key)
    if not low <= v <= high:
        raise ToolError('`%s` must be between %d and %d.' % (key, low, high))
    return v


def _choice(args, key, allowed, default):
    v = args.get(key, default)
    if v is None:
        return default
    if v not in allowed:
        raise ToolError('`%s` must be one of: %s.' % (key, ', '.join(str(a) for a in allowed)))
    return v


def _boolean(args, key, default):
    v = args.get(key, default)
    if v is None:
        return default
    if not isinstance(v, bool):
        raise ToolError('`%s` must be true or false.' % key)
    return v


def _unknown_keys(args, schema):
    extra = sorted(set(args) - set(schema['properties']))
    if extra:
        raise ToolError('Unknown argument: %s.' % ', '.join(extra))


def _no_trades_here():
    """What a read says about trading from here. Until agent trading this server could place
    nothing and said so; with it switched on, "cannot place trades" would be false and would
    hide place_trade from the model, so the sentence says what it can do and for whom."""
    if config.trading_active():
        return ('This server places an order only with place_trade: one Hyperliquid perpetual, for a person who turned on agent trading '
                'in Hence.')
    return 'This server cannot place trades.'


# ── results pages ───────────────────────────────────────────────────────────────────────────
# The app pages a search through a saved selection ("snapshot") so page 2 is page 2 of the same
# list. The cursor carries that selection and the filters it was made with; the app refuses a
# cursor whose filters changed, and one older than 12 hours.

def _cursor_pack(snapshot, offset, filters):
    raw = json.dumps({'s': snapshot, 'o': offset, 'f': filters}, separators=(',', ':')).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip('=')


def _cursor_unpack(cursor, keys=('q', 'sort', 'venue')):
    try:
        raw = base64.urlsafe_b64decode(cursor + '=' * (-len(cursor) % 4))
        c = json.loads(raw.decode())
        s, o, f = c['s'], c['o'], c['f']
        if not (isinstance(s, str) and 0 < len(s) <= 64 and isinstance(o, int) and not isinstance(o, bool)
                and 0 <= o <= 100000 and isinstance(f, dict)
                and all(isinstance(k, str) and isinstance(v, str) and len(v) <= 200 for k, v in f.items())
                and set(f) <= set(keys)):
            raise ValueError
        return s, o, f
    except Exception:
        raise ToolError('That `cursor` is not valid. Search again without it.')


# ── tools ───────────────────────────────────────────────────────────────────────────────────

SEARCH_THESES = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {
        'query': {'type': 'string', 'maxLength': 200,
                  'description': 'Words to look for in thesis titles and text, e.g. "AI capex", "oil", "rate cuts". Leave out to browse.'},
        'basket': {'type': 'string', 'enum': ['all', 'perps', 'spot'], 'default': 'all',
                   'description': 'Keep theses that can be bought mostly as perps, or mostly as spot tokens. "all" keeps every thesis.'},
        'sort': {'type': 'string', 'enum': ['relevant', 'latest', 'return_30d'], 'default': 'relevant',
                 'description': '"return_30d" orders by the last 30 days of hypothetical price history.'},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 12, 'default': 6},
        'cursor': {'type': 'string', 'maxLength': 600,
                   'description': 'Pass `next_cursor` from a previous result to get the next page of the same search.'},
    },
}


# ── a list row's price history ────────────────────────────────────────────────
#
# 2026-11-30 (Ivan): a list of theses said nothing about how any of them had done, where the same row on
# Hence's own Discover shows a figure. Each row now carries THAT figure: the thesis's best view
# (shape.best_history), the one Hence's row shows and opens on. It is one more read per row, so a page's
# rows are read side by side and waited for a bounded time. A row whose read did not come back, or came
# back as something that is not a best view, is marked NOT READ (`best_history_unread`): that is never
# the same as "this thesis has no history", and the answer's note says so.
# How long a LIST waits for its rows, and how long one row's read may run. They differ on purpose. Measured against
# production on 2026-11-30: a best view Hence has already worked out answers in about a second, and one it has not
# can take 35 seconds (up to twelve replays, each reading every holding's prices). A list must not wait for that,
# so it waits HISTORY_WAIT_S and says "not read" for the rest. But a read that is dropped at 20 seconds never
# finishes, the app never keeps the answer, and the row would say "not read" for ever. So the read itself is given
# HISTORY_READ_S and left to finish behind the answer: its figure is kept, and the next list has it at once.
HISTORY_WAIT_S = 4.0
HISTORY_READ_S = 60
HISTORY_KEPT_S = 600           # a closed-day replay: it changes once a day, and the app itself keeps it for 30 minutes
HISTORY_NOTE = ('`best_history` is the figure the thesis shows on Hence Discover: the best of the baskets and periods its page '
                'offers (`period_days`; `basket` null is its main basket). It is hypothetical price history before costs, not a '
                'live track record: name the period when you state it. Null means the thesis has no complete history.')
_history_pool = concurrent.futures.ThreadPoolExecutor(max_workers=12, thread_name_prefix='row-history')     # a page is at most 12 rows


def _public_history(up, thesis_id, version):
    """A public thesis's best view, read as a visitor reads it. Kept as the figure alone (see Upstream.get_json)."""
    return up.get_json('%s/theses/%s/best-view' % (WORKSPACE, thesis_id), {'version': version}, ttl=HISTORY_KEPT_S, keep=shape.best_history,
                       timeout=HISTORY_READ_S)


def _row_histories(pairs, read):
    """`pairs` is [(card, the app's row)]; `read(row, thesis_id, version)` answers the row's history (None: it has
    none) and raises when it could not be read. Sets each card's `best_history`, and `best_history_unread` where
    the read failed or did not come back in time. -> how many rows were not read."""
    jobs = []
    for card, row in pairs:
        card['best_history'] = None
        if row.get('research_pending') is True:
            continue                                            # still being built: there is no basket to replay yet
        tid, version = row.get('id'), row.get('current_version')
        if not isinstance(tid, str) or not shape.UUID_RE.match(tid) or isinstance(version, bool) or not isinstance(version, int) or version < 1:
            card['best_history_unread'] = True                  # the row does not say which version to read: unread, never "none"
            continue
        jobs.append((card, _history_pool.submit(read, row, tid.lower(), version)))
    if jobs:
        concurrent.futures.wait([job for _, job in jobs], timeout=HISTORY_WAIT_S)
    for card, job in jobs:
        if job.done() and not job.cancelled() and job.exception() is None:
            card['best_history'] = job.result()
        else:
            job.cancel()                                        # one that has not started yet is dropped; one in flight finishes and is kept for next time
            card['best_history_unread'] = True
    return sum(1 for card, _ in pairs if card.get('best_history_unread'))


def _history_note(unread):
    if not unread:
        return HISTORY_NOTE
    return HISTORY_NOTE + (' The price history of %d of these could not be read just now (`best_history_unread`): for those, a '
                           'missing figure does not mean there is no history. Ask again shortly.' % unread)


def search_theses(args, up):
    _unknown_keys(args, SEARCH_THESES)
    limit = _integer(args, 'limit', 1, 12, 6)
    cursor = _string(args, 'cursor', 600)
    if cursor:
        snapshot, offset, filters = _cursor_unpack(cursor)
    else:
        snapshot, offset = None, 0
        filters = {
            'q': _string(args, 'query', 200),
            'sort': {'relevant': '', 'latest': 'latest', 'return_30d': 'return_30d'}[
                _choice(args, 'sort', ('relevant', 'latest', 'return_30d'), 'relevant')],
            'venue': {'all': 'all', 'perps': 'perp', 'spot': 'spot'}[
                _choice(args, 'basket', ('all', 'perps', 'spot'), 'all')],
        }
    query = {'view': 'discover', 'venue': filters.get('venue', 'all'), 'q': filters.get('q', ''),
             'sort': filters.get('sort', ''), 'limit': limit, 'offset': offset, 'snapshot': snapshot}
    try:
        data = up.get_json(WORKSPACE + '/catalogue', query, ttl=60)
    except Expired:
        raise ToolError('That page of results has expired. Search again without `cursor`.')
    except NotFound:
        raise ToolError('Hence theses are not open to agents right now.')
    except Unavailable as e:
        raise ToolError('%s. No theses were read; try again shortly.' % e)
    items = data.get('items')
    if not isinstance(items, list):
        raise ToolError('Hence gave an answer that could not be read. No theses were read.')
    base = config.public_base()
    pairs = [(shape.thesis_card(r, base), r) for r in items if isinstance(r, dict)]
    unread = _row_histories(pairs, lambda row, thesis_id, version: _public_history(up, thesis_id, version))
    out = {
        'theses': [card for card, _ in pairs],
        'total_matching': shape.num(data.get('total')),
        'next_cursor': None,
        'as_of': shape.text(data.get('as_of')),
        'history_note': _history_note(unread),
        'note': shape.DISCLAIMER,
    }
    nxt = data.get('next_offset')
    if isinstance(nxt, int) and not isinstance(nxt, bool) and isinstance(data.get('snapshot'), str):
        out['next_cursor'] = _cursor_pack(data['snapshot'], nxt, filters)
    if data.get('coverage_partial') is True:
        # the app could not read one venue's listings, so a basket filter may have dropped theses
        out['incomplete'] = 'One venue\'s listings could not be read, so this list may be missing theses.'
    return out


GET_THESIS = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['thesis_id'],
    'properties': {
        'thesis_id': {'type': 'string', 'description': 'The `thesis_id` from search_theses or get_featured_theses.'},
        'period_days': {'type': 'integer', 'enum': [30, 90, 180, 365], 'default': 90,
                        'description': 'Window for the hypothetical price history.'},
        'basket': {'type': 'string', 'enum': list(shape.HISTORY_BASKETS),
                   'description': 'Which basket the price history is for. Left out: the main basket. '
                                  'Pass a row\'s `best_history.basket` with its `period_days` to read that same view.'},
        'include_performance': {'type': 'boolean', 'default': True},
        'include_paper': {'type': 'boolean', 'default': False,
                          'description': 'Also list the paper basket: names Hence cannot trade, followed on paper. Often long.'},
        'include_related': {'type': 'boolean', 'default': False,
                            'description': 'Also list a few theses on nearby subjects.'},
    },
}


def get_thesis(args, up):
    _unknown_keys(args, GET_THESIS)
    thesis_id = _string(args, 'thesis_id', 36)
    if not shape.UUID_RE.match(thesis_id):
        raise ToolError('`thesis_id` must be an id returned by search_theses or get_featured_theses.')
    thesis_id = thesis_id.lower()
    days = _choice(args, 'period_days', (30, 90, 180, 365), 90)
    basket = _choice(args, 'basket', shape.HISTORY_BASKETS, None)
    want_perf = _boolean(args, 'include_performance', True)
    want_paper = _boolean(args, 'include_paper', False)
    want_related = _boolean(args, 'include_related', False)
    path = '%s/theses/%s' % (WORKSPACE, thesis_id)
    try:
        detail = up.get_json(path, ttl=60)
    except (NotFound, Expired):
        raise ToolError('There is no public thesis with that id. It may be private or removed.')
    except Unavailable as e:
        raise ToolError('%s. The thesis was not read; try again shortly.' % e)
    if not isinstance(detail, dict) or not isinstance(detail.get('body'), dict):
        raise ToolError('Hence gave an answer that could not be read. The thesis was not read.')
    base = config.public_base()
    out = shape.thesis_detail(detail, base, with_paper=want_paper)
    out['note'] = shape.DISCLAIMER
    out['how_to_trade'] = 'Open the url in Hence to review and buy this basket. ' + _no_trades_here()
    # The price history is a second read. If it fails the thesis is still worth returning, but
    # the result must say the figures are missing rather than leave them out silently.
    if want_perf:
        try:
            raw = up.get_json(path + '/performance', dict({'days': days, 'live': 1}, **({'basket': basket} if basket else {})), ttl=300)
            perf = shape.performance(raw, days, basket)
            if perf is None:
                raise Unavailable('Hence gave an answer that could not be read')
            out['performance'] = perf
            line = shape.curve(raw)
            if line:
                out[shape.CARD_ONLY] = {'curve': line}       # the chart's points: drawn by the card, not read out by a model
        except (Unavailable, NotFound, Expired) as e:
            out['performance'] = None
            out['performance_unavailable'] = 'The price history could not be read (%s). Do not state a return for this thesis.' % (
                e if isinstance(e, Unavailable) else 'not available')
    if want_related:
        try:
            rel = up.get_json(path + '/related', ttl=300)
            out['related'] = [{'thesis_id': r.get('id'), 'title': shape.text(r.get('title'), 200),
                               'url': shape.thesis_url(base, r.get('id'))}
                              for r in (rel.get('items') if isinstance(rel, dict) and isinstance(rel.get('items'), list) else [])[:5]
                              if isinstance(r, dict) and shape.UUID_RE.match(str(r.get('id') or ''))]
        except (Unavailable, NotFound, Expired):
            out['related'] = None
            out['related_unavailable'] = 'Related theses could not be read.'
    return out


FEATURED = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {
        'topic': {'type': 'string', 'maxLength': 80,
                  'description': 'Keep one subject, e.g. "AI & compute", "Macro & rates", "Crypto". Leave out for all.'},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 12, 'default': 6},
    },
}


def get_featured_theses(args, up):
    _unknown_keys(args, FEATURED)
    limit = _integer(args, 'limit', 1, 12, 6)
    topic = _string(args, 'topic', 80).lower()
    try:
        data = up.get_json(WORKSPACE + '/discovery/features', ttl=300)
    except (NotFound, Expired):
        raise ToolError('Hence theses are not open to agents right now.')
    except Unavailable as e:
        raise ToolError('%s. Today\'s selection was not read; try again shortly.' % e)
    rows = data.get('candidates') if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ToolError('Hence gave an answer that could not be read. Today\'s selection was not read.')
    base = config.public_base()
    cards = [shape.featured_card(r, base) for r in rows if isinstance(r, dict)]
    topics = sorted({c['topic'] for c in cards if c['topic']})
    if topic:
        cards = [c for c in cards if (c['topic'] or '').lower() == topic]
    out = {
        'edition': shape.text(data.get('edition')),
        'theses': cards[:limit],
        'topics': topics,
        'selection_rule': 'Public theses with a complete, positive one-month price history and cited sources. '
                          'A positive past month is how they were chosen, so it says nothing about what comes next.',
        'note': shape.DISCLAIMER,
    }
    if data.get('warming') is True:
        out['incomplete'] = 'Today\'s selection is still being prepared, so this list may be short.'
    return out


SEARCH_MARKETS = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {
        'query': {'type': 'string', 'maxLength': 64,
                  'description': 'A ticker or name, e.g. "NVDA", "bitcoin", "OpenAI", or words from an outcome market\'s question, '
                                 'e.g. "fed", "election". Leave out for the most traded perps.'},
        'kind': {'type': 'string', 'enum': ['all', 'perp', 'spot', 'outcome'], 'default': 'all',
                 'description': '"outcome" lists outcome (event) markets on Hyperliquid: one row per side, each its own contract.'},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 25, 'default': 10},
    },
}

_NAMES = None


def _display_names():
    """data/market-display.json: names for venue contracts whose ticker is not a name
    (io:OAI -> OpenAI). Missing file = no names, which is a display loss and nothing else."""
    global _NAMES
    if _NAMES is None:
        names = {}
        try:
            with open(os.path.join(config.data_dir(), 'market-display.json'), encoding='utf-8') as f:
                contracts = json.load(f).get('contracts')
            if isinstance(contracts, dict):
                names = contracts
        except Exception:
            names = {}
        _NAMES = names
    return _NAMES


def _outcome_events(up, settled_too=False):
    """Hence's own list of outcome markets (the Predictions page's): the events, or Unavailable.
    Without `settled_too` it holds only what can still be traded."""
    data = up.get_json('/api/hip4/events', {'all': '1'} if settled_too else None, ttl=15)
    events = data.get('events') if isinstance(data, dict) and data.get('ok') is True else None
    if not isinstance(events, list):
        raise Unavailable('Hence gave an answer that could not be read')
    return events


def _solana_offered(up):
    """Does this Hence serve its Solana catalog at all? From the app's public config. False
    only when the app SAYS it does not: a config that could not be read is not "off", so a
    Solana read that failed is still reported as a failed read."""
    try:
        cfg = up.get_json('/api/config', ttl=300)
    except (Unavailable, NotFound, Expired):
        return True
    return not (isinstance(cfg, dict) and cfg.get('solanaSpot') is False and cfg.get('solanaResearch') is False)


# what each list is called when it could not be read: "spot could not be read" beside Solana spot
# rows read as a contradiction, when the list that failed was Robinhood Chain's
_LISTS = {'perp': 'perps', 'spot': 'Robinhood Chain spot', 'solana': 'Solana spot', 'outcome': 'outcome markets'}
# The app's perp list is one read per venue. When a venue does not answer the app serves the rest, and says so.
_PERPS_SHORT = 'One or more perp venues did not answer, so their markets are missing from this answer.'


def search_markets(args, up):
    _unknown_keys(args, SEARCH_MARKETS)
    query = _string(args, 'query', 64)
    kind = _choice(args, 'kind', ('all', 'perp', 'spot', 'outcome'), 'all')
    limit = _integer(args, 'limit', 1, 25, 10)
    base = config.public_base()
    names = _display_names()
    found, failed, as_of = [], {}, None
    short = False                    # the app read only some of the perp venues, and said so
    asked = []                       # the lists this search actually read, so "every one failed" is judged against those
    if kind in ('all', 'perp'):
        asked.append('perp')
        try:
            data = up.get_json('/api/screener/hl', ttl=30)
            rows = data.get('rows') if isinstance(data, dict) else None
            if not isinstance(rows, dict):
                raise Unavailable('Hence gave an answer that could not be read')
            as_of = shape.num(data.get('ts'))
            short = data.get('incomplete') is True
            for coin, row in rows.items():
                if isinstance(coin, str) and isinstance(row, dict):
                    m = shape.perp_market(coin, row, names, base)
                    common = shape.core_name(coin)
                    score = shape.match_score(query, m['symbol'], m['name'], shape.CORE_NAME_FLOOR if common else 0)
                    if common and common != m['name']:
                        # the app named it something else: its common name still finds it
                        score = max(score, shape.match_score(query, m['symbol'], common, shape.CORE_NAME_FLOOR))
                    if score:
                        found.append((score, m['volume_24h_usd'] or 0, m))
        except (Unavailable, NotFound, Expired) as e:
            failed['perp'] = str(e) if isinstance(e, Unavailable) else 'not available'
    if kind in ('all', 'spot') and (query or kind == 'spot'):
        # spot tokens are only listed for a search: without a query the perps' volume order
        # would bury them, and they carry no figure here to order by
        asked.append('spot')
        try:
            data = up.get_json('/api/screener/spot', ttl=120)
            rows = data.get('rows') if isinstance(data, dict) else None
            if not isinstance(rows, list):
                raise Unavailable('Hence gave an answer that could not be read')
            for row in rows:
                m = shape.spot_market(row, base, config.spot_figures()) if isinstance(row, dict) else None
                if m:
                    score = shape.match_score(query, m['symbol'], m['name'])
                    if score:
                        found.append((score, m.get('volume_24h_usd') or 0, m))
        except (Unavailable, NotFound, Expired) as e:
            failed['spot'] = str(e) if isinstance(e, Unavailable) else 'not available'
        # stocks and tokens on Solana, from the app's own catalog: one row per stock. Where this Hence
        # does not serve Solana at all, that is not a failed read and nothing is said about it.
        try:
            data = up.get_json('/api/solana/assets', ttl=300)
            assets = data.get('assets') if isinstance(data, dict) else None
            if not isinstance(assets, list):
                raise Unavailable('Hence gave an answer that could not be read')
            asked.append('solana')
            for asset in assets:
                m = shape.solana_market(asset, base)
                if m:
                    score = shape.match_score(query, m['symbol'], m['name'])
                    if score:
                        found.append((score, 0, m))
        except (Unavailable, NotFound, Expired) as e:
            if _solana_offered(up):
                asked.append('solana')
                failed['solana'] = str(e) if isinstance(e, Unavailable) else 'not available'
    if kind in ('all', 'outcome') and (query or kind == 'outcome'):
        # like spot, outcome markets are listed for a search or when asked for by kind: they have
        # no volume here to rank against the perps
        asked.append('outcome')
        try:
            events = _outcome_events(up)
            unquoted = shape.unquoted_mids(events)        # judged over the whole list, so every row of this answer is treated alike
            for event in events:
                for m in shape.outcome_markets(event, base, unquoted):
                    score = shape.match_score(query, m['symbol'], m['name'])
                    if score:
                        found.append((score, 0, m))
        except (Unavailable, NotFound, Expired) as e:
            failed['outcome'] = str(e) if isinstance(e, Unavailable) else 'not available'
    if failed and all(k in failed for k in asked):
        raise ToolError('Hence markets could not be read (%s). No markets were read; try again shortly.'
                        % '; '.join('%s: %s' % (_LISTS[k], v) for k, v in sorted(failed.items())))
    found.sort(key=lambda t: (-t[0], -t[1], t[2]['market_id']))
    out = {
        'markets': [m for _, _, m in found[:limit]],
        'matches': len(found),
        'prices_as_of_unix': as_of,
        'coverage': 'Perps on Hyperliquid and its builder venues, spot tokens on Robinhood Chain, stocks and tokens on Solana where this Hence '
                    'serves them (one row per stock), and outcome (event) markets on Hyperliquid. '
                    'An outcome market is listed one row per side: each side is its own contract, bought and never shorted. '
                    'Elysium tokens and Polymarket are in the Hence app but not in this search yet.',
        'how_to_trade': 'Open a market\'s url in Hence to trade it. ' + _no_trades_here()
                        + (' It can prepare ONE order for the person to review and sign in Hence (propose_trade): a perpetual, a purchase of a '
                           'Robinhood Chain token or of a stock on Solana, or a purchase of one side of an outcome market.' if config.trades_active() else ''),
    }
    if failed:
        # one of the two lists did not answer: say so, or a missing market reads as "not listed"
        out['incomplete'] = 'Not all markets were searched: %s could not be read.' % ' and '.join(_LISTS[k] for k in sorted(failed))
    if short:
        out['incomplete'] = (out.get('incomplete', '') + ' ' + _PERPS_SHORT + ' A market not shown here may still be listed.').strip()
    if kind == 'all' and not query:
        out['not_listed_here'] = 'Without a query only perps are listed. Search by name, or ask for kind "spot" or "outcome".'
    return out


GET_ASSET = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['id'],
    'properties': {
        'id': {'type': 'string', 'maxLength': 80,
               'description': 'A perpetual\'s market_id from search_markets ("perp:xyz:NVDA", "perp:BTC"), one side of an outcome market '
                              '("hip4:1212:0"), or a plain ticker ("NVDA"). A US-listed company that Hence does not trade can be looked up by its '
                              'ticker; write "ALT.US" for a company whose ticker is also a crypto.'},
        'sections': {'type': 'array', 'maxItems': 9, 'items': {'type': 'string', 'enum': list(shape.ASSET_SECTIONS)},
                     'description': 'What to read. Left out: quote, history and profile. analysts, insiders, earnings, news and fundamentals are for '
                                    'companies; analysis is Hence\'s own daily report, when one exists.'},
    },
}
_ASSET_ID = re.compile(r'^(perp:(?:[a-z0-9]{1,12}:)?[A-Za-z0-9._/-]{1,40}|[A-Za-z0-9.\-]{1,12})$')


def get_asset(args, up):
    _unknown_keys(args, GET_ASSET)
    asset_id = _string(args, 'id', 80)
    outcome = bool(shape.OUTCOME_ID_RE.match(asset_id))
    if not outcome and not _ASSET_ID.match(asset_id):
        raise ToolError('`id` is a market_id from search_markets (perp:xyz:NVDA, hip4:1212:0) or a plain ticker (NVDA).')
    sections = args.get('sections')
    if sections is not None and (not isinstance(sections, list) or any(s not in shape.ASSET_SECTIONS for s in sections)):
        raise ToolError('`sections` is a list of: %s.' % ', '.join(shape.ASSET_SECTIONS))
    if outcome:
        return _outcome_asset(asset_id, sections, up)
    # asked in the answer's own order, so the same request is always the same address (and the same cached answer)
    query = {'id': asset_id, 'sections': ','.join(s for s in shape.ASSET_SECTIONS if s in set(sections or []))}
    try:
        data = up.get_json('/api/research/asset', query, ttl=120)
    except (NotFound, Expired):
        raise ToolError('Hence has no market and no research data for "%s". Find a market with search_markets, or check the ticker.' % asset_id)
    except Unavailable as e:
        raise ToolError('%s. The asset was not read; try again shortly.' % e)
    out = shape.asset_research(data, config.public_base(), list(sections) if sections else list(DEFAULT_ASSET_SECTIONS))
    if out is None:
        raise ToolError('Hence gave an answer that could not be read. The asset was not read.')
    return out


GET_PRICE_HISTORY = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['id'],
    'properties': {
        'id': {'type': 'string', 'maxLength': 80,
               'description': 'A perpetual\'s market_id from search_markets ("perp:BTC", "perp:xyz:NVDA"), or a plain ticker ("NVDA"), which reads '
                              'the largest market for it and names that market in the answer.'},
        'interval': {'type': 'string', 'enum': list(shape.CANDLE_WINDOWS), 'default': '1d',
                     'description': 'The length of one candle. Left out: 1d.'},
        'days': {'type': 'integer', 'enum': sorted({d for w in shape.CANDLE_WINDOWS.values() for d in w}),
                 'description': 'How far back. 1h candles: 7 or 30 (left out: 7). 4h: 7, 30 or 90 (left out: 30). 1d: 30, 90 or 365 (left out: 90). '
                                'No other combination is served. Ask for the shortest window that answers the question: the longest are over 700 candles.'},
    },
}


def get_price_history(args, up):
    _unknown_keys(args, GET_PRICE_HISTORY)
    asset_id = _string(args, 'id', 80)
    if not _ASSET_ID.match(asset_id):
        raise ToolError('`id` is a perpetual\'s market_id from search_markets (perp:xyz:NVDA) or a plain ticker (NVDA).')
    interval = _choice(args, 'interval', tuple(shape.CANDLE_WINDOWS), '1d')
    allowed = shape.CANDLE_WINDOWS[interval]
    days = args.get('days')
    if days is None:
        days = shape.CANDLE_DEFAULT_DAYS[interval]
    elif isinstance(days, bool) or not isinstance(days, int) or days not in allowed:
        raise ToolError('`days` for %s candles is one of: %s.' % (interval, ', '.join(str(d) for d in allowed)))
    try:
        # every part is sent, in one order, so the same question is always the same address (and the same held answer)
        data = up.get_json('/api/research/history', {'id': asset_id, 'interval': interval, 'days': str(days)}, ttl=60)
    except NotFound as e:
        # The app answers "not found" for a market it does not list, and also when it does not serve this read at
        # all. Those are different things to tell a person. The app says which: its own judgement, made on the
        # markets it had just read, and not a second guess here from a list that may be older or matched differently.
        if isinstance(e.said, dict) and e.said.get('listed') is False:
            raise ToolError('Hence lists no perpetual for "%s", and this read is a market\'s own candles. Find the market with search_markets. '
                            'A listed company that Hence does not trade has 90 days of daily closes in get_asset.' % asset_id)
        raise ToolError('This Hence does not serve price history. No candles were read. get_asset has 90 days of daily closes.')
    except (Unavailable, Expired) as e:
        if getattr(e, 'status', None) == 400:
            raise ToolError('Hence does not serve %s candles over %d days for "%s". No candles were read.' % (interval, days, asset_id))
        raise ToolError('%s. The price history was not read; try again shortly.' % (e if isinstance(e, Unavailable) else 'Hence gave no answer'))
    out = shape.price_history(data, config.public_base(), interval, days)
    if out is None:
        raise ToolError('Hence gave an answer that could not be read. The price history was not read.')
    return out


GET_MARKET_MOVERS = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {
        'rank': {'type': 'string', 'enum': list(shape.MOVER_RANKS), 'default': 'gainers',
                 'description': 'What to rank by. gainers and losers: 24h price change. volume: 24h dollar volume. open_interest: dollars of open '
                                'positions. funding_high: where longs pay the most to hold. funding_low: where shorts pay the most.'},
        'venue': {'type': 'string', 'enum': list(shape.MOVER_VENUES), 'default': 'all',
                  'description': '"hyperliquid" is Hyperliquid\'s own book: crypto. "builder_venues" are the venues built on it (trade.xyz, Entropy '
                                 'and others): stocks, indices, commodities, currencies and pre-IPO valuations.'},
        'min_volume_usd': {'type': 'integer', 'minimum': 0, 'maximum': 1000000000, 'default': 1000000,
                           'description': 'Leave out markets with less 24h volume than this, so a thin market\'s jump does not lead the list.'},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 25, 'default': 10},
    },
}


def get_market_movers(args, up):
    _unknown_keys(args, GET_MARKET_MOVERS)
    rank = _choice(args, 'rank', tuple(shape.MOVER_RANKS), 'gainers')
    venue = _choice(args, 'venue', shape.MOVER_VENUES, 'all')
    floor = _integer(args, 'min_volume_usd', 0, 1000000000, 1000000)
    limit = _integer(args, 'limit', 1, 25, 10)
    try:
        data = up.get_json('/api/screener/hl', ttl=30)
    except (Unavailable, NotFound, Expired) as e:
        raise ToolError('Hence\'s markets could not be read (%s). Nothing was ranked; try again shortly.'
                        % (e if isinstance(e, Unavailable) else 'not available'))
    rows = data.get('rows') if isinstance(data, dict) else None
    if not isinstance(rows, dict) or not rows:
        # an empty list of markets is a read that failed, never "nothing is moving"
        raise ToolError('Hence gave an answer that could not be read. Nothing was ranked.')
    markets, ranked, left_out, readable = shape.movers(rows, _display_names(), config.public_base(), rank, venue, floor, limit)
    if not readable:
        # rows, and not one of them a market with a price: the list changed shape or was not read. "No market rose"
        # would be a sentence about the markets, and nothing is known about them.
        raise ToolError('Hence gave a list of markets that could not be read. Nothing was ranked.')
    out = {
        'rank': rank, 'ranked_by': shape.MOVER_RANKS[rank][3], 'venue': venue, 'min_volume_usd': floor,
        'markets': markets, 'ranked': ranked, 'left_out': left_out,
        'prices_as_of_unix': shape.num(data.get('ts')),
        'coverage': 'Perpetuals on Hyperliquid and its builder venues. Spot tokens and outcome markets are not ranked here: their figures '
                    'come from a snapshot that can be hours old, and would not compare with these.',
        'how_to_read': shape.MOVERS_HOW_TO_READ,
        'disclaimer': 'Nothing here is investment advice.',
    }
    if not markets:
        said = {'gainers': 'No market that met the volume floor rose over the last 24 hours.',
                'losers': 'No market that met the volume floor fell over the last 24 hours.',
                'funding_high': 'No market that met the volume floor has longs paying funding right now.',
                'funding_low': 'No market that met the volume floor has shorts paying funding right now.'}.get(
                    rank, 'No market met the volume floor.')
        out['note'] = said + (' %d more had no figure to rank by and are not covered by that.' % left_out['no_figure'] if left_out['no_figure'] else '')
    if data.get('incomplete') is True:
        out['incomplete'] = _PERPS_SHORT + ' The ranking is of the venues that answered.'
    return out


def _kept(shaped):
    """For Upstream's `keep`: a shaped answer, or the read counted as failed. What it raises is not remembered, so an
    answer that could not be read is asked for again next time instead of being served for the length of its hold."""
    if shaped is None:
        raise Unavailable('Hence gave an answer that could not be read')
    return shaped


def _not_read(e):
    return str(e) if isinstance(e, Unavailable) else 'not available'


def _none_ranked(said, compared, left_out, things):
    """The note for a ranking with nothing in it, or the error when not even that can be said. `said` is a sentence
    about the markets that were compared ("none of them rose"). With none compared and some whose figure was not
    read, nothing is known about them, so the sentence would be a guess: that is an error. With some compared and
    some not read, the sentence is true of the ones compared, and the note says which those were."""
    unread = left_out['no_figure']
    if not compared and unread:
        under = left_out['below_min_volume']
        raise ToolError('Hence has no figure to rank by for %d of the %s it read%s. Nothing was ranked; try again shortly.'
                        % (unread, things, ', and the other %d are under the volume floor' % under if under else ''))
    return said + (' %d more had no figure to rank by and are not covered by that.' % unread if unread else '')


GET_MEMECOINS = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {
        'rank': {'type': 'string', 'enum': list(shape.MEME_RANKS), 'default': 'gainers',
                 'description': 'What to rank by. gainers, losers and volume cover both venues. net_buying, net_selling and holder_growth are '
                                'Robinhood Chain figures; open_interest_growth is a perpetuals figure.'},
        'venue': {'type': 'string', 'enum': list(shape.MEME_VENUES), 'default': 'all',
                  'description': '"perps" are Hyperliquid\'s memecoin perpetuals. "spot" are memecoins on Robinhood Chain.'},
        'min_volume_usd': {'type': 'integer', 'minimum': 0, 'maximum': 1000000000, 'default': 25000,
                           'description': 'Leave out markets with less 24h volume than this, so a token nobody trades does not lead the list.'},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 25, 'default': 10},
    },
}


def get_memecoins(args, up):
    _unknown_keys(args, GET_MEMECOINS)
    rank = _choice(args, 'rank', tuple(shape.MEME_RANKS), 'gainers')
    venue = _choice(args, 'venue', shape.MEME_VENUES, 'all')
    floor = _integer(args, 'min_volume_usd', 0, 1000000000, 25000)
    limit = _integer(args, 'limit', 1, 25, 10)
    only = shape.MEME_RANKS[rank][3]
    if only and venue not in ('all', only):
        raise ToolError('`%s` is a figure only %s have. Ask for it with venue "%s", or leave venue out.' % (rank, shape.MEME_VENUE_NAMES[only], only))
    venue = only or venue
    # Robinhood Chain figures are the data vendor's, and one switch withdraws them from every tool (config.spot_figures).
    # A memecoin with no figures cannot be ranked, so with the switch off this tool is the perpetuals alone, and says so.
    withheld = not config.spot_figures()
    if withheld:
        if venue == 'spot':
            raise ToolError('This Hence does not pass on Robinhood Chain figures%s. Hyperliquid\'s memecoin perpetuals are ranked with venue "perps".'
                            % (', and `%s` is one of them' % rank if only else ''))
        venue = 'perps'
    names, base = _display_names(), config.public_base()
    try:
        universe = up.get_json('/api/trenches', ttl=60, keep=lambda d: _kept(shape.meme_universe(d, names, base)))
    except (Unavailable, NotFound, Expired) as e:
        raise ToolError('Hence\'s memecoin list could not be read (%s). Nothing was ranked; try again shortly.' % _not_read(e))
    asked = ('perps', 'spot') if venue == 'all' else (venue,)
    missing = [v for v in asked if v in universe['not_read']]
    if len(missing) == len(asked):
        # the venue asked for is the one that was not read: nothing is known about it, so nothing is ranked
        raise ToolError('Hence could not read %s just now. Nothing was ranked; try again shortly.' % shape.MEME_VENUE_NAMES[missing[0]])
    markets, ranked, left_out, compared = shape.memecoins(universe, rank, venue, floor, limit)
    out = {
        'rank': rank, 'ranked_by': shape.MEME_RANKS[rank][4], 'venue': venue, 'min_volume_usd': floor,
        'markets': markets, 'ranked': ranked, 'left_out': left_out,
        'read': {v: len(universe[v]) for v in asked if v not in missing},
        'read_at_unix': universe['as_of'],
    }
    if 'spot' in asked and 'spot' not in missing:
        out['spot_figures_as_of_unix'] = universe['spot_as_of']
    out.update(coverage=('Memecoins only: the ones Hyperliquid lists as perpetuals. This Hence does not pass on Robinhood Chain figures, so '
                         'the memecoins there are not in this answer. For every other market use get_market_movers.' if withheld else
                         'Memecoins only: the ones Hyperliquid lists as perpetuals and the ones Hence lists on Robinhood Chain. Solana tokens '
                         'are not in this list. For every other market use get_market_movers.'),
               how_to_read=shape.MEME_HOW_TO_READ, disclaimer='Nothing here is investment advice.')
    if not markets:
        said = {'gainers': 'No memecoin that met the volume floor rose over the last 24 hours.',
                'losers': 'No memecoin that met the volume floor fell over the last 24 hours.',
                'net_buying': 'No memecoin that met the volume floor was bought more than it was sold over the last 24 hours.',
                'net_selling': 'No memecoin that met the volume floor was sold more than it was bought over the last 24 hours.',
                'holder_growth': 'No memecoin that met the volume floor has a recorded gain in holders over the last day.',
                'open_interest_growth': 'No memecoin perpetual that met the volume floor has a recorded rise in open interest over the last day.',
                }.get(rank, 'No memecoin met the volume floor.')
        out['note'] = _none_ranked(said, compared, left_out, 'memecoins')
    if missing:
        out['incomplete'] = ('Hence could not read %s just now, so they are missing from this answer. The ranking is of %s only.'
                             % (shape.MEME_VENUE_NAMES[missing[0]], shape.MEME_VENUE_NAMES[[v for v in asked if v not in missing][0]]))
    return out


class _PerMinute:
    """At most `limit` reads of the app a minute, for every caller of this server together. Spent only when the app is
    really asked (Upstream's `before_read`), so an answer still held costs nothing."""

    def __init__(self, limit, clock=time.monotonic):
        self._limit, self._clock, self._spent, self._lock = limit, clock, [], threading.Lock()

    def spend(self):
        now = self._clock()
        with self._lock:
            self._spent = [t for t in self._spent if now - t < 60]
            if len(self._spent) >= self._limit:
                raise Unavailable('Hence is making as many of these reads as it allows itself; retry in a minute')
            self._spent.append(now)


# A search is a few words the caller chose, so nothing else bounds how many different ones are made, and each is a
# read of Polymarket through the app. Thirty a minute is far more than people ask. Past it the answer is "busy,
# retry", which is true, and never an empty list.
_POLY_SEARCHES = _PerMinute(30)
# The calls on one asset are a read of the app per ticker, and the callers of this server share what the app allows
# for these reads. Sixty different tickers a minute leaves room for the newest-calls read, and one caller cannot
# spend it for everyone.
_CALL_ASSET_READS = _PerMinute(60)


GET_POLYMARKET_ODDS = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['query'],
    'properties': {
        'query': {'type': 'string', 'minLength': 3, 'maxLength': 80,
                  'description': 'Words from the event, e.g. "fed decision", "bitcoin 150k", "world cup winner".'},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': shape.POLY_EVENTS, 'default': 5,
                  'description': 'How many events to return.'},
    },
}


def get_polymarket_odds(args, up):
    _unknown_keys(args, GET_POLYMARKET_ODDS)
    # one spelling of a search, so one read of it: lower case, single spaces, nothing unprintable
    query = ' '.join(''.join(ch if ch.isprintable() else ' ' for ch in _string(args, 'query', 80)).lower().split())
    if len(query) < 3:
        raise ToolError('`query` needs at least 3 characters: words from the event, e.g. "fed decision".')
    limit = _integer(args, 'limit', 1, shape.POLY_EVENTS, 5)
    base = config.public_base()
    try:
        found = up.get_json('/api/poly/gamma/public-search', {'q': query, 'limit_per_type': shape.POLY_EVENTS, 'events_status': 'active'},
                            ttl=60, keep=lambda d: _kept(shape.polymarket_search(d, base)), before_read=_POLY_SEARCHES.spend)
    except (Unavailable, NotFound, Expired) as e:
        raise ToolError('Polymarket could not be searched through Hence just now (%s). Nothing was read; try again shortly.' % _not_read(e))
    events = found['events'][:limit]
    out = {
        'query': query, 'events': events, 'shown': len(events),
        'matched_total': found['matched_total'],
        'source': 'Polymarket, read through Hence. These are not Hence\'s own outcome markets: search_markets with kind "outcome" lists those.',
        'how_to_read': shape.POLY_HOW_TO_READ,
        'disclaimer': 'Nothing here is investment advice.',
    }
    if not events:
        # shape.polymarket_search keeps an answer with no event only in these two cases: every match Polymarket returned
        # is closed, or its own count says nothing matched
        out['note'] = ('Polymarket has markets that match, and every one of them is closed.' if found['closed']
                       else 'Polymarket has no open market that matches these words. Try fewer or different words.')
    if found['not_read']:
        out['incomplete'] = ('%d of the events Polymarket returned could not be read and %s missing from this answer.'
                             % (found['not_read'], 'is' if found['not_read'] == 1 else 'are'))
    return out


GET_PODCAST_CALLS = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {
        'symbol': {'type': 'string', 'maxLength': 12,
                   'description': 'A ticker, e.g. "BTC" or "NVDA", for the calls on that asset and how they split. Leave out for the newest calls on anything.'},
        'tracked_only': {'type': 'boolean', 'default': False,
                         'description': 'Only calls Hence has priced since they were made (the ones with `since_call`).'},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 25, 'default': 10},
    },
}


def get_podcast_calls(args, up):
    _unknown_keys(args, GET_PODCAST_CALLS)
    symbol = _string(args, 'symbol', 12).upper()
    if symbol and not shape.RESEARCH_TICKER_RE.fullmatch(symbol):
        raise ToolError('`symbol` is a ticker, e.g. "BTC" or "NVDA".')
    tracked = _boolean(args, 'tracked_only', False)
    limit = _integer(args, 'limit', 1, 25, 10)
    base = config.public_base()
    try:
        if symbol:
            # `window` is the app's own default, written out so this read is held as a caller-chosen one (see Upstream)
            found = up.get_json('/api/signals/asset/' + symbol, {'window': 30}, ttl=300, keep=lambda d: _kept(shape.trade_calls_asset(d, base)),
                                before_read=_CALL_ASSET_READS.spend)
        else:
            found = up.get_json('/api/signals/recent', {'limit': 100}, ttl=300, keep=lambda d: _kept(shape.trade_calls(d, base)))
    except (Unavailable, NotFound, Expired) as e:
        raise ToolError('Hence\'s record of trade calls could not be read (%s). Nothing was read; try again shortly.' % _not_read(e))
    every = found['calls']
    kept = [c for c in every if c['since_call'] is not None] if tracked else every
    calls = kept[:limit]
    out = {'calls': calls, 'shown': len(calls), 'on_record_here': len(kept)}
    if symbol:
        out = dict({'symbol': symbol, 'tally': found['tally']}, **out)
    out.update(coverage='Calls Hence has extracted from the podcasts and newsletters it follows: a handful of shows, not the whole market. '
                        + ('For one asset this read holds its 20 newest calls.' if symbol else 'This read holds the 100 newest calls across all assets.'),
               how_to_read=shape.CALLS_HOW_TO_READ, disclaimer='Nothing here is investment advice.')
    if not calls:
        out['note'] = (('Hence has no priced call on record for %s.' if tracked else 'Hence has no call on record for %s.') % symbol if symbol
                       else 'None of the newest calls has been priced yet.' if tracked else 'Hence has no call on record.')
    return out


GET_MARKET_NEWS = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {
        'market': {'type': 'string', 'enum': list(shape.NEWS_FEEDS), 'default': 'crypto',
                   'description': '"crypto": the latest crypto headlines, market-wide. "stocks": the latest about eight large US technology '
                                  'companies, not the whole stock market.'},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 40, 'default': 15},
    },
}


def get_market_news(args, up):
    _unknown_keys(args, GET_MARKET_NEWS)
    market = _choice(args, 'market', tuple(shape.NEWS_FEEDS), 'crypto')
    limit = _integer(args, 'limit', 1, 40, 15)
    path, query, covers = shape.NEWS_FEEDS[market]
    tickers = shape.NEWS_STOCKS if market == 'stocks' else ()
    try:
        # the same request the app's own terminal makes, so the two share one read of the news vendor
        found = up.get_json(path, query, ttl=300, keep=lambda d: _kept(shape.headlines(d, tickers)))
    except (Unavailable, NotFound, Expired) as e:
        raise ToolError('Hence could not read the news just now (%s). Nothing was read; try again shortly.' % _not_read(e))
    return {
        'market': market, 'covers': covers,
        'headlines': found[:limit], 'shown': min(limit, len(found)), 'read': len(found),
        'how_to_read': shape.NEWS_HOW_TO_READ,
        'disclaimer': 'Nothing here is investment advice.',
    }


def _outcome_asset(market_id, sections, up):
    """One side of an outcome market, from the app's own public reads for the Predictions page:
    its event (settled ones too, so a market that has closed reads as closed) and the side's
    daily closes. The price line is optional: when that read fails the answer says history is
    unavailable and still carries the market."""
    asked = set(sections) if sections else set(DEFAULT_ASSET_SECTIONS)
    try:
        events = _outcome_events(up, settled_too=True)
    except (NotFound, Expired):
        raise ToolError('Hence has no outcome market "%s". Find one with search_markets, kind "outcome".' % market_id)
    except Unavailable as e:
        raise ToolError('%s. The market was not read; try again shortly.' % e)
    m = shape.OUTCOME_ID_RE.match(market_id)
    outcome, side = int(m.group(1)), int(m.group(2))
    coin = lambda s: '#%d' % (outcome * 10 + s)              # the side's own coin, as the venue names it
    history = False
    if 'history' in asked:
        try:
            data = up.get_json('/api/hip4/history', {'coin': coin(side), 'tf': '1d', 'hours': '720'}, ttl=300)
            history = data.get('points') if isinstance(data, dict) and data.get('ok') is True else None
        except (Unavailable, NotFound, Expired):
            history = None                                   # unread: the answer lists it as unavailable, never as an empty line
    books = None
    if 'quote' in asked and _is_open(events, outcome):
        # each side's own order book. The event list's figure is not used for a price: for a book
        # nobody quotes it is the middle of an empty book, and it was shown as a probability.
        books = {}
        for s in (side, 1 - side):
            try:
                books[s] = shape.book_quote(up.get_json('/api/hip4/quote', {'coin': coin(s)}, ttl=5), coin(s))
            except (Unavailable, NotFound, Expired):
                books[s] = None                              # unread: no price, and the answer says the book was not read
    out = shape.outcome_asset(market_id, events, history, asked, config.public_base(), books)
    if out is None:
        raise ToolError('Hence has no outcome market "%s". Find one with search_markets, kind "outcome".' % market_id)
    return out


def _is_open(events, outcome):
    """Is the event holding this outcome listed as open? Only an open market's book is read."""
    for ev in events:
        if isinstance(ev, dict) and shape.EVENT_RE.match(str(ev.get('id') or '')) and shape.text(ev.get('title')) \
                and any(row[0] == outcome for row in shape.outcome_rows(ev)):
            return ev.get('settled') is False
    return False


DEFAULT_ASSET_SECTIONS = ('quote', 'history', 'profile')       # what the app reads when `sections` is left out
ACCOUNT = {'type': 'object', 'additionalProperties': False, 'properties': {}}


def get_my_account(args, up, account):
    """The connected person's Hence username. `account` reads the app under their connection;
    its failures (not connected, not allowed, busy, unavailable) are raised and handled by the
    protocol layer, which knows how to ask the person to sign in."""
    _unknown_keys(args, ACCOUNT)
    data = account.get('/api/agents/v1/whoami')
    handle = shape.text(data.get('handle'))
    allowed = data.get('scopes')
    return {
        'username': handle,
        'profile_url': shape.text(data.get('profile_url')) if handle else None,
        'connected_agent': shape.text(data.get('agent')),
        # what the app did not say is unknown (null), never "nothing is allowed"
        'allowed': [s for s in allowed if isinstance(s, str)] if isinstance(allowed, list) else None,
        # null here is a fact (the app read the account and it has no username); a failed read never gets this far
        'note': None if handle else 'This Hence account has not claimed a username yet.',
    }


# ── the person's own theses and portfolio ─────────────────────────────────────────────────────
# These read the connected person's account through the app's signed surface (appauth). The app
# decides whose data it is from the connection; nothing here names an account or a wallet.

WHICH = ('created', 'saved', 'following', 'paper', 'archived', 'all')

LIST_MY_THESES = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {
        'which': {'type': 'string', 'enum': list(WHICH), 'default': 'created',
                  'description': 'created: theses the person wrote (default). saved, following, paper (held on paper), archived, '
                                 'or all of the non-archived ones together.'},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 12, 'default': 10},
        'cursor': {'type': 'string', 'maxLength': 600, 'description': 'next_cursor from the previous page of the same list.'},
    },
}


def _account_dict(data, what):
    if not isinstance(data, dict):
        raise appauth.Unavailable('Hence gave an answer that could not be read (%s)' % what)
    return data


def list_my_theses(args, up, account):
    _unknown_keys(args, LIST_MY_THESES)
    which = _choice(args, 'which', WHICH, 'created')
    limit = _integer(args, 'limit', 1, 12, 10)
    cursor = _string(args, 'cursor', 600)
    query = {'filter': which, 'limit': limit}
    if cursor:
        snapshot, offset, made_with = _cursor_unpack(cursor, keys=('which',))
        if made_with.get('which') != which:
            raise ToolError('That `cursor` belongs to a different list. Ask again without it.')
        query.update(snapshot=snapshot, offset=offset)
    data = _account_dict(account.get('/api/agents/v1/theses', query), 'theses')
    rows = data.get('theses')
    if not isinstance(rows, list):
        raise appauth.Unavailable('Hence gave an answer that could not be read (theses)')
    base = config.public_base()
    pairs = [(shape.my_thesis_card(r, base), r) for r in rows if isinstance(r, dict)]

    def history(row, thesis_id, version):
        # A public thesis (the service calls it 'local') is read as anyone reads it, which costs the person's
        # connection nothing. Anything else is theirs alone and is read under their connection.
        if row.get('visibility') == 'local':
            return _public_history(up, thesis_id, version)
        return shape.best_history(_account_dict(account.get('/api/agents/v1/theses/%s/best-view' % thesis_id, {'version': version}), 'best view'))

    unread = _row_histories(pairs, history)
    out = {'theses': [card for card, _ in pairs], 'which': which,
           'total': shape.num(data.get('total')), 'next_cursor': None, 'history_note': _history_note(unread), 'note': shape.DISCLAIMER}
    snapshot, nxt = data.get('snapshot'), data.get('next_offset')
    if isinstance(snapshot, str) and snapshot and isinstance(nxt, int) and not isinstance(nxt, bool):
        out['next_cursor'] = _cursor_pack(snapshot, nxt, {'which': which})
    unread = shape.num(data.get('unread'))
    if unread:
        # the page is short because rows could not be read, not because the list ended
        out['unread_count'] = unread
        out['unread_note'] = '%d theses on this page could not be read and are missing from it. The list is not complete.' % unread
    return out


GET_MY_THESIS = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['thesis_id'],
    'properties': {
        'thesis_id': {'type': 'string', 'description': 'The thesis id, from list_my_theses.'},
        'period_days': {'type': 'integer', 'enum': [30, 90, 180, 365], 'default': 90},
        'basket': {'type': 'string', 'enum': list(shape.HISTORY_BASKETS),
                   'description': 'Which basket the price history is for. Left out: the main basket.'},
        'include_performance': {'type': 'boolean', 'default': True},
        'include_paper': {'type': 'boolean', 'default': False},
    },
}


def get_my_thesis(args, up, account):
    _unknown_keys(args, GET_MY_THESIS)
    thesis_id = _string(args, 'thesis_id', 64).lower()
    if not shape.UUID_RE.match(thesis_id):
        raise ToolError('`thesis_id` is not a thesis id. Use one from list_my_theses.')
    days = _choice(args, 'period_days', (30, 90, 180, 365), 90)
    basket = _choice(args, 'basket', shape.HISTORY_BASKETS, None)
    want_perf = _boolean(args, 'include_performance', True)
    path = '/api/agents/v1/theses/' + thesis_id
    detail = _account_dict(account.get(path), 'thesis')
    if not isinstance(detail.get('body'), dict):
        raise appauth.Unavailable('Hence gave an answer that could not be read (thesis)')
    base = config.public_base()
    out = shape.thesis_detail(detail, base, with_paper=_boolean(args, 'include_paper', False))
    out.update(shape.ownership(detail))
    out['versions'] = [{'version': shape.num(v.get('version')), 'recorded_at': shape.text(v.get('created_at')),
                        'change': shape.text(v.get('change_reason'), 300)}
                       for v in (detail.get('versions') if isinstance(detail.get('versions'), list) else [])[:20] if isinstance(v, dict)]
    out['note'] = shape.DISCLAIMER
    out['how_to_trade'] = 'Open the url in Hence to review and buy this basket. ' + _no_trades_here()
    if want_perf:
        # A second read. If it fails, or Hence says there is no history yet, the thesis is still
        # worth returning; the result says the figures are missing rather than leaving them out.
        try:
            asked = dict({'days': days}, **({'basket': basket} if basket else {}))
            try:
                # `curve`: the line itself, which the card draws. Without it a person's OWN thesis showed three
                # figures and no chart (2026-11-30), while a public one read as a visitor showed both.
                raw = account.get(path + '/performance', dict(asked, curve=1))
            except appauth.Refused as e:
                if e.status != 400:
                    raise
                # A Hence app from before `curve` existed refuses the word, not the read: ask as before, and
                # the figures are still read. No line is drawn then, and none is made up.
                raw = account.get(path + '/performance', asked)
            raw = _account_dict(raw, 'price history')
            perf = shape.performance(raw, days, basket)
            if perf is None:
                raise appauth.Unavailable('Hence gave an answer that could not be read')
            out['performance'] = perf
            line = shape.curve(raw)
            if line:
                out[shape.CARD_ONLY] = {'curve': line}
        except (appauth.Unavailable, appauth.Refused, appauth.Busy) as e:
            out['performance'] = None
            out['performance_unavailable'] = 'The price history could not be read (%s). Do not state a return for this thesis.' % (
                e if isinstance(e, appauth.Refused) else 'try again shortly')
    return out


GET_MY_PORTFOLIO = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {
        'history_days': {'type': 'integer', 'minimum': 1, 'maximum': 365, 'default': 30,
                         'description': 'The window for the per-market trading results.'},
        'include_spot': {'type': 'boolean', 'default': False,
                         'description': 'Also read Robinhood Chain tokens and wallet stablecoins. Slower and costlier (read on-chain for every wallet): '
                                        'ask only when the person wants their spot balances.'},
    },
}


def get_my_portfolio(args, up, account):
    """The person's open perpetual positions, recorded trading results and last recorded account
    value, as the Hence app answers them. Nothing is recomputed here: an unread section stays
    null and named, and `not_included` travels with every answer."""
    _unknown_keys(args, GET_MY_PORTFOLIO)
    days = _integer(args, 'history_days', 1, 365, 30)
    query = {'days': days}
    if _boolean(args, 'include_spot', False):
        query['include'] = 'spot'
    data = _account_dict(account.get('/api/agents/v1/portfolio', query), 'portfolio')
    out = shape.portfolio(data)
    if out is None:
        raise appauth.Unavailable('Hence gave an answer that could not be read (portfolio)')
    return out


# ── a thesis the agent writes itself ──────────────────────────────────────────────────────────
# The agent does the thinking, with its own model and sources, and hands Hence a thesis in the
# format below. Hence checks it against its own listings and, if the person agrees, puts it in
# their library as a private draft. The person opens it in Hence and saves it themselves: that
# save, not anything here, is what makes it a thesis. Hence's research pipeline is not involved
# and nothing here is labelled as Hence research.

THESIS_FORMAT = 'hence-thesis/1'
THESIS = {
    'type': 'object',
    'description': 'A thesis in the %s format. Read get_thesis_guide before writing one.' % THESIS_FORMAT,
    'required': ['format', 'title', 'summary', 'mechanism', 'why_now', 'counter_case', 'invalidation', 'horizon_days', 'holdings'],
    'properties': {
        'format': {'type': 'string', 'enum': [THESIS_FORMAT]},
        'title': {'type': 'string', 'maxLength': 180},
        'summary': {'type': 'string', 'maxLength': 1000},
        'mechanism': {'type': 'string', 'maxLength': 4000},
        'why_now': {'type': 'string', 'maxLength': 2000},
        'counter_case': {'type': 'string', 'maxLength': 2000},
        'invalidation': {'type': 'string', 'maxLength': 2000},
        'horizon_days': {'type': 'integer', 'minimum': 1, 'maximum': 10950},
        'topic': {'type': 'string', 'maxLength': 80},
        'cash_weight_pct': {'type': 'number', 'minimum': 0, 'exclusiveMaximum': 100},
        'holdings': {'type': 'array', 'minItems': 1, 'maxItems': 20, 'items': {
            'type': 'object', 'required': ['market_id', 'side', 'weight_pct', 'role', 'reason'], 'properties': {
                'market_id': {'type': 'string', 'description': 'Exactly as search_markets returned it.'},
                'side': {'type': 'string', 'enum': ['long', 'short']},
                'weight_pct': {'type': 'number', 'exclusiveMinimum': 0, 'maximum': 100},
                'role': {'type': 'string', 'enum': ['core', 'second_order', 'hedge']},
                'reason': {'type': 'string', 'maxLength': 1000}}}},
        'sources': {'type': 'array', 'maxItems': 30, 'items': {
            'type': 'object', 'required': ['title', 'url'], 'properties': {
                'title': {'type': 'string'}, 'url': {'type': 'string'}, 'publisher': {'type': 'string'},
                'published_at': {'type': 'string', 'description': 'YYYY-MM-DD'}}}},
        'checkpoints': {'type': 'array', 'maxItems': 5, 'items': {
            'type': 'object', 'required': ['by', 'observable', 'direction'], 'properties': {
                'by': {'type': 'string', 'description': 'YYYY-MM-DD, after today and within 12 months'},
                'observable': {'type': 'string', 'maxLength': 300},
                'direction': {'type': 'string', 'enum': ['supports', 'contradicts']}}}},
    },
}
GUIDE = {'type': 'object', 'additionalProperties': False, 'properties': {}}
CHECK_THESIS = {'type': 'object', 'additionalProperties': False, 'required': ['thesis'], 'properties': {'thesis': THESIS}}
SAVE_THESIS = {'type': 'object', 'additionalProperties': False, 'required': ['thesis'], 'properties': {
    'thesis': {'type': 'object', 'description': 'The same object check_thesis accepted, unchanged.'}}}

_GUIDE = None


def _guide_text():
    """data/write-a-thesis.md, read once. The same file ships in the skill (tests pin that the
    two copies are identical), so an agent reads one method whichever way it arrives."""
    global _GUIDE
    if _GUIDE is None:
        with open(os.path.join(config.data_dir(), 'write-a-thesis.md'), encoding='utf-8') as f:
            _GUIDE = f.read()
    return _GUIDE


def get_thesis_guide(args, up):
    _unknown_keys(args, GUIDE)
    try:
        guide = _guide_text()
    except OSError:
        raise ToolError('The guide could not be read on this server. Nothing else is affected.')
    return {'format': THESIS_FORMAT, 'guide': guide,
            'steps': ['search_markets for every holding and copy its market_id', 'check_thesis until it has no problems',
                      'show the person the thesis and ask', 'save_thesis_draft', 'give the person the url'],
            'note': 'A thesis you write is yours, not Hence research. Hence checks it and stores it as a private draft; '
                    'the person reviews it in Hence and saves it there. Nothing here places a trade.'}


def _thesis_arg(args, schema):
    _unknown_keys(args, schema)
    thesis = args.get('thesis')
    if not isinstance(thesis, dict):
        raise ToolError('`thesis` must be an object in the %s format. Read get_thesis_guide first.' % THESIS_FORMAT)
    return thesis


def check_thesis(args, up, account):
    """Hence's verdict on a thesis the agent wrote. Saves nothing."""
    out = shape.thesis_check(account.post('/api/agents/v1/theses/check', _thesis_arg(args, CHECK_THESIS)))
    if out is None:
        raise appauth.Unavailable('Hence gave an answer that could not be read (thesis check)')
    return out


def save_thesis_draft(args, up, account):
    """Put the thesis in the person's Hence library as a private draft. It is checked again
    first; a thesis with problems is not saved."""
    out = shape.thesis_check(account.post('/api/agents/v1/theses/drafts', _thesis_arg(args, SAVE_THESIS)))
    if out is None:
        raise appauth.Unavailable('Hence gave an answer that could not be read (thesis draft)')
    return out


# ── Hence's own research, started for the person ────────────────────────────────────────────
# The 20 to 40 minute build the app runs when a person types an idea. It is the person's run,
# counted against their daily limit, and the one tool here that spends Hence's money: it is
# offered only when its own switch is on (config.research_active).

START_RESEARCH = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['belief'],
    'properties': {
        'belief': {'type': 'string', 'minLength': 2, 'maxLength': 6000,
                   'description': 'The idea to research, in the person\'s own words where possible.'},
        'guidance': {'type': 'string', 'maxLength': 2000,
                     'description': 'How the person wants it built: constraints, what to emphasise, what to avoid.'},
        'must_include': {'type': 'array', 'maxItems': 12, 'items': {'type': 'string'},
                         'description': 'market_ids (from search_markets) that must be in the basket.'},
        'exclude': {'type': 'array', 'maxItems': 12, 'items': {'type': 'string'},
                    'description': 'market_ids (from search_markets) that must not be in the basket.'},
        'basket': {'type': 'string', 'enum': ['perps', 'spot'], 'description': 'Where to build it. Leave out and Hence picks.'},
    },
}
GET_RESEARCH = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {'run_id': {'type': 'string', 'description': 'From start_thesis_research. Leave out to list what is in progress and what recently finished.'}},
}


def start_thesis_research(args, up, account):
    _unknown_keys(args, START_RESEARCH)
    out = shape.research_start(account.post('/api/agents/v1/research', args))
    if out is None:
        raise appauth.Unavailable('Hence gave an answer that could not be read (research). Ask again: the same request reaches the same run')
    return out


def get_thesis_research(args, up, account):
    _unknown_keys(args, GET_RESEARCH)
    run_id = _string(args, 'run_id', 64).lower()
    if not run_id:
        out = shape.research_list(account.get('/api/agents/v1/research'))
    elif not shape.UUID_RE.match(run_id):
        raise ToolError('`run_id` is not a research run id. Use the one start_thesis_research returned.')
    else:
        out = shape.research_run(account.get('/api/agents/v1/research/' + run_id))
    if out is None:
        raise appauth.Unavailable('Hence gave an answer that could not be read (research)')
    return out


# ── a trade prepared for the person to review and sign in Hence ─────────────────────────────
# "Propose, I approve". The agent says what the trade is; Hence stores it as words; the person
# opens it in Hence, their own order ticket is filled in, and they review and sign it with
# their own wallet. No tool here places an order, and none could: this server holds no wallet,
# no key and no route to a venue. Offered only when its own switch is on (config.trades_active).

PROPOSE_TRADE = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['market_id', 'side', 'size_usd'],
    'properties': {
        'market_id': {'type': 'string', 'maxLength': 80,
                      'description': 'Exactly as search_markets returned it. A perpetual (perp:BTC, perp:xyz:NVDA); a Robinhood Chain token to buy '
                                     '(spot:4663:0x…); a stock or token on Solana to buy (spot:solana:<mint>, the mint exactly as written: it is '
                                     'case-sensitive); or one side of an outcome market to buy (hip4:1212:0). Elysium tokens and Polymarket '
                                     'cannot be proposed yet.'},
        'side': {'type': 'string', 'enum': ['long', 'short'],
                 'description': 'A perpetual is long or short. A spot token or an outcome contract is only "long" (a purchase): to take the other '
                                'side of an outcome market, propose its other side (the row\'s other_side).'},
        'size_usd': {'type': 'number', 'minimum': 10, 'maximum': 100000,
                     'description': 'For a perpetual, the position\'s value in US dollars: the size of the position, not the margin (at 3x leverage a '
                                    '300 position needs about 100 of margin). For a spot token or an outcome contract, the US dollars to spend.'},
        'leverage': {'type': 'integer', 'minimum': 1, 'maximum': 50,
                     'description': 'Perpetuals only. Leave out to keep the person\'s own setting for the market. The ticket lowers it to the market\'s maximum.'},
        'order_type': {'type': 'string', 'enum': ['market', 'limit'], 'description': 'Perpetuals only. Leave out for a market order.'},
        'limit_price': {'type': 'number', 'exclusiveMinimum': 0, 'description': 'Perpetuals only. Required for a limit order; leave out for a market order.'},
        'note': {'type': 'string', 'maxLength': 280, 'description': 'Why, in one or two sentences. The person sees it in Hence, marked as your words.'},
        'valid_for_hours': {'type': 'integer', 'minimum': 1, 'maximum': 72, 'description': 'How long the person has to act on it. Leave out for 24.'},
    },
}
PROPOSE_BASKET = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['thesis_id', 'amount_usd'],
    'properties': {
        'thesis_id': {'type': 'string', 'description': 'A thesis the person can open: one of theirs (list_my_theses) or a public one (search_theses).'},
        'amount_usd': {'type': 'number', 'minimum': 10, 'maximum': 100000,
                       'description': 'The money put into the basket, in US dollars and whole cents. With leverage the positions are worth more than this.'},
        'basket': {'type': 'string', 'enum': ['perps', 'spot'], 'description': 'Which of the thesis\'s baskets. Leave out and the thesis opens on its own.'},
        'leverage': {'type': 'integer', 'minimum': 1, 'maximum': 20, 'description': 'Perpetual baskets only. Leave out for none. The ticket lowers it to what the basket\'s markets allow.'},
        'note': {'type': 'string', 'maxLength': 280, 'description': 'Why, in one or two sentences. The person sees it in Hence, marked as your words.'},
        'valid_for_hours': {'type': 'integer', 'minimum': 1, 'maximum': 72, 'description': 'How long the person has to act on it. Leave out for 24.'},
    },
}
GET_PROPOSALS = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {'proposal_id': {'type': 'string', 'description': 'From propose_trade. Leave out to list the trades you prepared for this person.'}},
}


def propose_trade(args, up, account):
    _unknown_keys(args, PROPOSE_TRADE)
    out = shape.trade_propose(account.post('/api/agents/v1/trades/proposals', args))
    if out is None:
        raise appauth.Unavailable('Hence gave an answer that could not be read (proposed trade). Ask again: the same request reaches the same proposal')
    hint = _case_hint(args.get('market_id'))
    if not out['ok'] and hint and any(p['field'] in ('market_id', '') for p in out['problems']):
        out['hint'] = hint
    return out


_RHC_ID = re.compile(r'^spot:4663:0x[0-9a-fA-F]{40}$')


def _case_hint(market_id):
    """What to say when a spot id was refused and letter case is the likely reason. An
    upper-case Robinhood Chain address and a lower-cased Solana mint got the generic "not a
    market" answer, and an agent cannot tell from that that only the case was wrong."""
    if not isinstance(market_id, str):
        return None
    if _RHC_ID.match(market_id) and market_id != market_id.lower():
        return 'Robinhood Chain addresses are written in lower-case hex here: use the market_id exactly as search_markets gave it.'
    if market_id.startswith('spot:solana:'):
        return 'A Solana mint is case-sensitive: copy the market_id exactly as search_markets gave it, letter case included.'
    return None


def propose_basket(args, up, account):
    _unknown_keys(args, PROPOSE_BASKET)
    if not shape.UUID_RE.match(_string(args, 'thesis_id', 64)):
        raise ToolError('`thesis_id` is not a thesis id. Use the one a thesis tool returned.')
    out = shape.trade_propose(account.post('/api/agents/v1/trades/proposals', dict(args, thesis_id=args['thesis_id'].lower())))
    if out is None or (out.get('proposal') or {}).get('kind') not in (None, 'basket'):
        raise appauth.Unavailable('Hence gave an answer that could not be read (proposed basket). Ask again: the same request reaches the same proposal')
    return out


def get_trade_proposals(args, up, account):
    _unknown_keys(args, GET_PROPOSALS)
    proposal_id = _string(args, 'proposal_id', 64)
    if not proposal_id:
        out = shape.trade_list(account.get('/api/agents/v1/trades/proposals'))
    elif not shape.PROPOSAL_RE.match(proposal_id):
        raise ToolError('`proposal_id` is not a proposal id. Use the one propose_trade returned.')
    else:
        out = shape.trade_proposal(account.get('/api/agents/v1/trades/proposals/' + proposal_id))
    if out is None:
        raise appauth.Unavailable('Hence gave an answer that could not be read (proposed trade)')
    return out


# ── orders the agent places itself (agent trading) ───────────────────────────────────────────
# Real money, at once. The person turns agent trading on for this connection in Hence: they pick
# limits and approve a trading key with their own wallet there. From then on Hence places the
# orders this agent asks for, within those limits, and refuses the rest. Everything about the
# money is decided by the app (whether this connection may trade, the limits, the market, the
# fee); this server checks only that the words have the right shape, sends them to one path, and
# passes on what the venue did, field by field (shape.agent_order). It holds no key. Offered only
# while its own switch is on (config.trading_active).

TRADING_STATUS = {'type': 'object', 'additionalProperties': False, 'properties': {}}
PLACE_TRADE = {
    'type': 'object',
    'additionalProperties': False,
    # side and size_usd are required unless `close`: said below and checked by the handler, not with a
    # combinator, because some hosts refuse a tool whose schema has anyOf or if/then at the top level
    'required': ['market_id', 'client_order_id'],
    'properties': {
        'market_id': {'type': 'string', 'maxLength': 80,
                      'description': 'A Hyperliquid perpetual exactly as search_markets returned it (perp:BTC, perp:xyz:NVDA). Nothing else can '
                                     'be placed here.'},
        'side': {'type': 'string', 'enum': ['long', 'short'], 'description': 'Required unless `close` is true.'},
        'size_usd': {'type': 'number', 'exclusiveMinimum': 0,
                     'description': 'The position\'s value in US dollars, not the margin (at 3x leverage a 300 position needs about 100 of margin). '
                                    'Required unless `close` is true; with `close`, how much of the position to close (left out: all of it).'},
        'close': {'type': 'boolean', 'description': 'True reduces the person\'s existing position in this market instead of opening one.'},
        'leverage': {'type': 'integer', 'minimum': 1, 'maximum': 50,
                     'description': 'Opening only. Hence refuses more than the person\'s limit allows.'},
        'note': {'type': 'string', 'maxLength': 280, 'description': 'Why, in one or two sentences. The person sees it in Hence, marked as your words.'},
        'client_order_id': {'type': 'string', 'pattern': '^[A-Za-z0-9._-]{1,64}$',
                            'description': 'Your own id for this order, new for each order: letters, digits, ".", "_" or "-". Asking again with '
                                           'the same id reaches the same order and never places a second one, so reuse it on a retry.'},
    },
}


def _order_request(args):
    """The order as the app is sent it, or a ToolError. Only the shape is checked here: whether
    this person may place it, and how much, is the app's to decide."""
    _unknown_keys(args, PLACE_TRADE)
    market_id = _string(args, 'market_id', 80)
    if not shape.PERP_ID_RE.match(market_id):
        raise ToolError('`market_id` must be a Hyperliquid perpetual exactly as search_markets returned it (perp:BTC, perp:xyz:NVDA). '
                        'Only perpetuals can be placed here; for anything else, use propose_trade.')
    cid = args.get('client_order_id')
    # Required here although the app takes an order without one: without it, an answer lost on the way back
    # (a timeout after Hence placed the order) leaves an agent that asks again placing a second order.
    if not isinstance(cid, str) or not shape.CLIENT_ORDER_ID_RE.match(cid):
        raise ToolError('`client_order_id` is required: 1 to 64 letters, digits, ".", "_" or "-". Make one up for this order and reuse it '
                        'if you ask again: the same id reaches the same order, never a second one.')
    close = _boolean(args, 'close', False)
    side = _choice(args, 'side', ('long', 'short'), None)
    size = args.get('size_usd')
    if size is not None and shape._positive(size) is None:
        raise ToolError('`size_usd` must be a number of US dollars above 0.')
    leverage = _integer(args, 'leverage', 1, 50, None)
    note = _string(args, 'note', 280)
    if not close and side is None:
        raise ToolError('`side` is required (long or short), unless `close` is true.')
    if not close and size is None:
        raise ToolError('`size_usd` is required unless `close` is true: the position\'s value in US dollars, not the margin.')
    if close and leverage is not None:
        raise ToolError('`leverage` is for opening a position. Leave it out with `close`.')
    body = {'market_id': market_id, 'client_order_id': cid}
    for key, value in (('side', side), ('size_usd', size), ('leverage', leverage), ('note', note)):
        if value not in (None, ''):
            body[key] = value
    if close:
        body['close'] = True
    return body


# The app's word for each refusal of a whole order, and what the agent does next. Only the codes
# of the contract get a next step; any other refusal is passed on in Hence's own words.
_REFUSED_NEXT = {
    'not_set_up': 'No order was placed. Tell the person; until agent trading is on, prepare trades with propose_trade for them to sign in Hence.',
    'paused': 'No order was placed. Tell the person why it is paused; until it is on again, prepare trades with propose_trade.',
    'expired': 'No order was placed. Tell the person; they can turn agent trading on again in Hence. Until then, use propose_trade.',
    'earlier_order_unknown': 'No new order was placed. Hence is still finding out what happened to an earlier order: call get_trading_status '
                             'in a minute, tell the person what it says, and do not send this order again until that order is known.',
}


def place_trade(args, up, account):
    body = _order_request(args)
    try:
        data = account.post(appauth.ORDER_PATH, body)
    except appauth.Refused as e:
        if e.status == 409 and e.code in _REFUSED_NEXT:
            link = shape.setup_url(e.setup_url, config.public_base())
            hand = (' Give the person this link: it opens this agent\'s trading setup in Hence, where they choose the limits and approve '
                    'with their wallet: %s' % link) if link else ''
            raise appauth.Refused(e.status, e.code, '%s %s%s' % (e, _REFUSED_NEXT[e.code], hand))
        raise
    out = shape.order_placed(data, config.public_base())
    if out is None:
        raise appauth.Unavailable('Hence gave an answer that could not be read (order)')
    out['client_order_id'] = body['client_order_id']      # what was sent: the id to ask again with
    return out


def get_trading_status(args, up, account):
    _unknown_keys(args, TRADING_STATUS)
    out = shape.trading_status(account.get('/api/agents/v1/trading'), config.public_base())
    if out is None:
        raise appauth.Unavailable('Hence gave an answer that could not be read (agent trading)')
    return out


# ── an agent's own wallet ────────────────────────────────────────────────────────────────────
# A Hyperliquid account the agent trades instead of its person's, holding only what was sent to
# it. The wallet is owned at Privy by a key the AGENT keeps and by nothing else (the person is
# not an owner); neither this server nor Hence holds that key. Every tool here names the wallet by that key's public half,
# and the two that change anything answer with requests for the key to sign. This server carries
# the request one way and the signature the other, and reads neither: what a request says is
# checked by the one who signs it. Answered only while config.wallets_active(), and never listed
# (see WALLET_TOOLS).

_PUBLIC_KEY = {'type': 'string', 'maxLength': 200, 'pattern': '^[A-Za-z0-9+/]{1,198}={0,2}$',
               'description': 'The wallet\'s key, public half: base64 of the DER SubjectPublicKeyInfo of a P-256 key. `hence wallet` sends it.'}
GET_WALLET = {'type': 'object', 'additionalProperties': False, 'required': ['public_key'], 'properties': {'public_key': _PUBLIC_KEY}}
CREATE_WALLET = GET_WALLET
WALLET_TRADING = {
    'type': 'object', 'additionalProperties': False, 'required': ['public_key'],
    'properties': {
        'public_key': _PUBLIC_KEY,
        'on': {'type': 'boolean', 'description': 'False turns the wallet\'s trading off (Hence destroys its trading key). Default true.'},
        'limits': {'type': 'object', 'additionalProperties': False,
                   'description': 'Required to turn trading on. Hence refuses values outside its own bounds and says which.',
                   'properties': {
                       'max_order_usd': {'type': 'number', 'description': 'The largest order, as a position value in US dollars.'},
                       'daily_usd': {'type': 'number', 'description': 'The total opened in a rolling 24 hours.'},
                       'max_leverage': {'type': 'integer', 'description': 'The highest leverage.'},
                       'max_slippage_pct': {'type': 'number', 'description': 'The most an order may pay past the market price, in percent.'},
                       'days': {'type': 'integer', 'description': 'How many days trading stays on.'}}},
    },
}
WALLET_SEND = {
    'type': 'object', 'additionalProperties': False, 'required': ['public_key', 'amount_usd'],
    'properties': {
        'public_key': _PUBLIC_KEY,
        'amount_usd': {'type': 'number', 'exclusiveMinimum': 0, 'description': 'US dollars to send back to the person, to the cent.'},
        'to': {'type': 'string', 'maxLength': 42, 'pattern': '^0x([0-9a-fA-F]{4}-[0-9a-fA-F]{4}|[0-9a-fA-F]{40})$',
               'description': 'Which of the PERSON\'S wallets on Hence: its short tag as get_my_account shows it (0x12ab-cd34), or the address. '
                              'Left out when they have one. Money from this wallet goes nowhere else.'},
    },
}
WALLET_SIGN = {
    'type': 'object', 'additionalProperties': False, 'required': ['public_key', 'action_id', 'signature'],
    'properties': {
        'public_key': _PUBLIC_KEY,
        'action_id': {'type': 'string', 'pattern': '^wa_[A-Za-z0-9_-]{1,64}$', 'description': 'The request, as it was handed out.'},
        'signature': {'type': 'string', 'maxLength': 200, 'pattern': '^[A-Za-z0-9+/]{1,198}={0,2}$',
                      'description': 'The key\'s signature over that request: base64 of a DER ECDSA P-256 signature over its canonical form.'},
    },
}
_KEY_RE = re.compile(r'^[A-Za-z0-9+/]{1,198}={0,2}$')
_SEND_TO_RE = re.compile(r'^0x([0-9a-fA-F]{4}-[0-9a-fA-F]{4}|[0-9a-fA-F]{40})$')
_LIMIT_KEYS = ('max_order_usd', 'daily_usd', 'max_leverage', 'max_slippage_pct', 'days')


def _wallet_key(args, schema):
    _unknown_keys(args, schema)
    key = args.get('public_key')
    if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
        raise ToolError('`public_key` is required: the wallet\'s P-256 public key as base64 of its DER SubjectPublicKeyInfo. '
                        'The `hence` command line makes and sends it (`hence wallet`).')
    return key


def _wallet_answer(data, read, what):
    """The app's answer, read by `read`. The one refusal every wallet call can get as a plain answer is a
    public key the app could not read: that is said in the app's own words."""
    if isinstance(data, dict) and data.get('ok') is False and isinstance(data.get('problems'), list) and read is not shape.wallet_requests \
            and read is not shape.wallet_result:
        said = [shape.text(p.get('problem'), 400) for p in data['problems'] if isinstance(p, dict) and shape.text(p.get('problem'))]
        if said:
            raise ToolError(' '.join(said))
    out = read(data)
    if out is None:
        raise appauth.Unavailable('Hence gave an answer that could not be read (%s)' % what)
    return out


def get_agent_wallet(args, up, account):
    return _wallet_answer(account.wallet('read', {'public_key': _wallet_key(args, GET_WALLET)}), shape.agent_wallet, 'agent wallet')


def create_agent_wallet(args, up, account):
    return _wallet_answer(account.wallet('create', {'public_key': _wallet_key(args, CREATE_WALLET)}), shape.agent_wallet, 'agent wallet')


def set_agent_wallet_trading(args, up, account):
    key = _wallet_key(args, WALLET_TRADING)
    if not _boolean(args, 'on', True):
        if args.get('limits') is not None:
            raise ToolError('`limits` goes with turning trading on. Leave it out with `on` false.')
        return _wallet_answer(account.wallet('trading-off', {'public_key': key}), shape.wallet_trading_off, 'agent wallet')
    limits = args.get('limits')
    if not isinstance(limits, dict) or any(k not in _LIMIT_KEYS for k in limits):
        raise ToolError('`limits` is required to turn trading on: an object with %s.' % ', '.join(_LIMIT_KEYS))
    return _wallet_answer(account.wallet('trading', {'public_key': key, 'limits': limits}), shape.wallet_requests, 'agent wallet')


def send_from_agent_wallet(args, up, account):
    key = _wallet_key(args, WALLET_SEND)
    amount = args.get('amount_usd')
    if shape._positive(amount) is None:
        raise ToolError('`amount_usd` must be a number of US dollars above 0.')
    body = {'public_key': key, 'amount': amount}
    to = args.get('to')
    if to is not None:
        if not isinstance(to, str) or not _SEND_TO_RE.fullmatch(to):
            raise ToolError('`to` is one of the person\'s wallets on Hence: its short tag (0x12ab-cd34) or its address.')
        body['to'] = to.lower()
    return _wallet_answer(account.wallet('send', body), shape.wallet_requests, 'agent wallet')


def sign_agent_wallet_request(args, up, account):
    key = _wallet_key(args, WALLET_SIGN)
    action_id, signature = args.get('action_id'), args.get('signature')
    if not isinstance(action_id, str) or not shape.WALLET_ACTION_RE.fullmatch(action_id):
        raise ToolError('`action_id` is the request\'s id, as it was handed out (wa_...).')
    if not isinstance(signature, str) or not _KEY_RE.fullmatch(signature):
        raise ToolError('`signature` is the key\'s signature over the request: base64 of a DER ECDSA signature.')
    return _wallet_answer(account.wallet('submit', {'public_key': key, 'action_id': action_id, 'signature': signature}), shape.wallet_result,
                          'agent wallet')


# ── a wallet Hence runs for the agent ────────────────────────────────────────────────────────
# The second kind of agent wallet (config.wallets_run_by_hence). The agent holds no key: Hence's
# server signs for the wallet, inside rules its wallet provider enforces, so every call here goes
# to the same paths as above WITHOUT a public_key (the app's word for "the wallet Hence runs for
# this connection") and nothing comes back to be signed. That is what lets these be listed for a
# chat. A body without public_key is built here, field by field, so no argument can add one.

OWN_WALLET = {'type': 'object', 'additionalProperties': False, 'properties': {}}
OWN_WALLET_TRADING = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        'on': {'type': 'boolean', 'description': 'False turns the wallet\'s trading off. Default true.'},
        'limits': dict(WALLET_TRADING['properties']['limits'], description='Required to turn trading on: limits the person agreed to. Hence '
                                                                           'refuses values outside its own bounds and says which.'),
    },
}
OWN_WALLET_SEND = {
    'type': 'object', 'additionalProperties': False,
    # amount_usd or all: said below and checked by the handler, not with a combinator (some hosts refuse anyOf)
    'properties': {
        'amount_usd': {'type': 'number', 'exclusiveMinimum': 0, 'description': 'US dollars to send to the person, to the cent. Or use `all`.'},
        'all': {'type': 'boolean', 'description': 'True sends everything the wallet can send right now (`can_send_usd`), instead of `amount_usd`.'},
        'to': {'type': 'string', 'maxLength': 11, 'pattern': '^0x[0-9a-fA-F]{4}-[0-9a-fA-F]{4}$',
               'description': 'Which of the person\'s wallets on Hence, by its short tag in `home` (0x12ab-cd34). Left out when they have one.'},
    },
}
# What a keyless answer means when this Hence does not run wallets for agents: the app's switch is off and
# it answered as it does to a request with no key. Said as a fact, and the command line reads it as one.
NOT_RUN_HERE = 'This Hence does not run wallets for agents yet. Nothing was done.'
_TAG_RE = re.compile(r'^0x[0-9a-fA-F]{4}-[0-9a-fA-F]{4}$')


def _own_wallet_call(account, op, body, read):
    """One keyless wallet operation, read by `read`. `body` never holds public_key: that field would pick the
    other kind of wallet."""
    if 'public_key' in body:
        raise ValueError('a keyless wallet call carries no public_key')
    data = account.wallet(op, body)                # a refusal is the app's own sentence, passed on as it is
    out = read(data)
    if out is None:
        raise appauth.Unavailable('Hence gave an answer that could not be read (own wallet)')
    return out


def _wallet_as_it_stands(data):
    # no `kind: hence`: this app does not run wallets for agents (what it answered is its answer to a missing key)
    if isinstance(data, dict) and data.get('kind') != 'hence':
        raise ToolError(NOT_RUN_HERE)
    return shape.own_wallet(data)


def get_own_wallet(args, up, account):
    _unknown_keys(args, OWN_WALLET)
    return _own_wallet_call(account, 'read', {}, _wallet_as_it_stands)


def create_own_wallet(args, up, account):
    _unknown_keys(args, OWN_WALLET)
    return _own_wallet_call(account, 'create', {}, _wallet_as_it_stands)


def set_own_wallet_trading(args, up, account):
    _unknown_keys(args, OWN_WALLET_TRADING)
    if not _boolean(args, 'on', True):
        if args.get('limits') is not None:
            raise ToolError('`limits` goes with turning trading on. Leave it out with `on` false.')
        return _own_wallet_call(account, 'trading-off', {}, shape.wallet_trading_off)
    limits = args.get('limits')
    if not isinstance(limits, dict) or any(k not in _LIMIT_KEYS for k in limits):
        raise ToolError('`limits` is required to turn trading on: an object with %s, as the person agreed them.' % ', '.join(_LIMIT_KEYS))
    return _own_wallet_call(account, 'trading', {'limits': limits}, shape.own_wallet_steps)


def send_from_own_wallet(args, up, account):
    _unknown_keys(args, OWN_WALLET_SEND)
    everything, amount = _boolean(args, 'all', False), args.get('amount_usd')
    if everything == (amount is not None):
        raise ToolError('Say how much: `amount_usd` (US dollars above 0) or `all` true, not both.')
    if amount is not None and shape._positive(amount) is None:
        raise ToolError('`amount_usd` must be a number of US dollars above 0.')
    body = {'amount': 'all' if everything else amount}
    to = args.get('to')
    if to is not None:
        if not isinstance(to, str) or not _TAG_RE.fullmatch(to):
            raise ToolError('`to` is one of the person\'s wallets on Hence, by its short tag in `home` (0x12ab-cd34).')
        body['to'] = to.lower()
    return _own_wallet_call(account, 'send', body, lambda d: shape.own_wallet_steps(d, sending=True))


def _tool(name, title, description, schema, handler, scope=None, writes=False, unread=None, destructive=False, idempotent=True):
    tool = {
        'name': name, 'title': title, 'description': description, 'inputSchema': schema,
        # writes: this tool changes something for the person (hosts ask before running it).
        # Saving the same thesis twice updates one draft, so it is idempotent; nothing is deleted.
        # destructive: what it does cannot be undone (a filled order); a host that asks before such a call asks here.
        # idempotent: asking twice does what asking once does. Not so for a send, which has no id to reach the same one by.
        'annotations': {'title': title, 'readOnlyHint': not writes, 'destructiveHint': destructive,
                        'idempotentHint': idempotent, 'openWorldHint': True},
        'handler': handler,
    }
    if scope:
        tool['scope'] = scope       # the permission the person must have given; its handler takes an account
    if unread:
        # what was not read or done when Hence did not answer. Every signed-in failure once said "Your account
        # was not read", even when it was the thesis service that failed and the account was never the read.
        tool['unread'] = unread
    return tool


# Order is part of the contract: clients cache the list, and a stable order keeps their prompt cache warm.
TOOLS = [
    _tool('search_theses', 'Search Hence theses',
          'Search the public investment theses on Hence. A thesis is a stated belief about the world turned into a '
          'researched basket of holdings (perps, spot tokens, outcome markets) with reasons, sources and checkpoints. '
          'Returns cards with a link and each thesis\'s `best_history` (see `history_note`); call get_thesis for the full basket.',
          SEARCH_THESES, search_theses),
    _tool('get_thesis', 'Read a Hence thesis',
          'Read one public thesis in full: the claim, why now, what would prove it wrong, every holding with its '
          'weight and reason, the other baskets it can be bought as, its sources and checkpoints, and a hypothetical '
          'price history for the chosen window. If `performance` is null, do not state a return.',
          GET_THESIS, get_thesis),
    _tool('get_featured_theses', 'Today\'s featured theses',
          'Today\'s selection from Hence Discover: public theses with a complete one-month price history and cited '
          'sources. Use it when the person wants ideas rather than a specific subject.',
          FEATURED, get_featured_theses),
    _tool('search_markets', 'Search Hence markets',
          'Find what can be traded on Hence and where: perpetuals on Hyperliquid and its builder venues (crypto, '
          'stocks, indices, pre-IPO valuations, rates) with live price, 24h change, funding and open interest, and '
          'spot tokens on Robinhood Chain with price, 24h change, volume and liquidity from Hence\'s latest snapshot when this server passes them on '
          '(it can be hours old: say so). A null figure means it was not read, not that it is zero. For one asset '
          'in full, pass its ticker with `limit` 1.',
          SEARCH_MARKETS, search_markets),
    _tool('get_asset', 'Research one asset',
          'What Hence knows about one asset: its live price on each venue Hence trades it on, 90 days of daily prices, '
          'and for a listed company its profile, analyst ratings and price targets, insider trades, earnings, headlines '
          'and fundamentals, plus Hence\'s own daily analysis when there is one. Works for a market from search_markets '
          'and for a US-listed company Hence does not trade (research only). A null section named in `unavailable` was '
          'not read: say so. Prices are the venue\'s or a reference quote that may be delayed, as each says.',
          GET_ASSET, get_asset),
    _tool('get_price_history', 'Price history for one market',
          'One Hence perpetual\'s own candles, with the open, high, low, close and volume of each, at 1h, 4h or 1d. Use it for '
          'levels, ranges, volatility and anything get_asset\'s 90 daily closes cannot show. The candles are the venue\'s, for the '
          'market named in the answer. The answer says when the newest candle is still trading, when it is old, and when the '
          'candles do not span the window asked for. Nothing is filled in: a failed read is an error, never an empty history.',
          GET_PRICE_HISTORY, get_price_history),
    _tool('get_market_movers', 'What is moving on Hence',
          'Hence\'s perpetuals ranked one way: the largest 24h rises or falls, the most volume or open interest, or the most '
          'expensive funding for longs or for shorts. Crypto on Hyperliquid, and stocks, indices, commodities, currencies and '
          'pre-IPO valuations on its builder venues. Markets under a volume floor are left out and counted. Read `incomplete` '
          'when it is there: a venue that did not answer is missing from the ranking.',
          GET_MARKET_MOVERS, get_market_movers),
    _tool('get_memecoins', 'Memecoins: what is moving and who is buying',
          'The memecoins Hence lists, ranked one way: Hyperliquid\'s memecoin perpetuals and the memecoins on Robinhood Chain. Rises '
          'and falls, volume, and the flow figures a memecoin trade turns on: buying less selling, holders gained in a day, growth '
          'in open interest. Robinhood Chain figures come from a snapshot that can be hours old: say so. Read `incomplete` when it '
          'is there: a venue that was not read is missing from the ranking.',
          GET_MEMECOINS, get_memecoins),
    _tool('get_polymarket_odds', 'Polymarket odds on an event',
          'Search Polymarket for an event and read what its open markets price: each outcome\'s price from 0 to 1, the best bid and '
          'ask, volume and liquidity. Use it for what a prediction market says about an election, a rate decision, a price level '
          'or any other event. A market marked `thin` has no price worth stating. A failed search is an error, never "no market".',
          GET_POLYMARKET_ODDS, get_polymarket_odds),
    _tool('get_podcast_calls', 'Trade calls from podcasts and newsletters',
          'What named investors and traders have said to buy or sell, on the podcasts and newsletters Hence follows: who said it, '
          'where and when, the asset, the direction, a short paraphrase and quote, and how the asset has moved since. Pass a '
          'ticker for the calls on one asset and how they split between long and short. These are other people\'s views as a '
          'model read them, not Hence\'s and not advice: attribute them.',
          GET_PODCAST_CALLS, get_podcast_calls),
    _tool('get_market_news', 'Market news headlines',
          'The latest headlines: crypto market-wide, or eight large US technology companies. Title, publisher, time and link, '
          'and for stocks which of the eight a headline is about; never the article. For one company\'s own headlines use '
          'get_asset. Headlines are their publishers\' words, not verified facts.',
          GET_MARKET_NEWS, get_market_news),
    _tool('get_thesis_guide', 'How to write a Hence thesis',
          'Read this before writing a thesis yourself: the method (claim, mechanism, exposures, weights, sources, '
          'checkpoints) and the %s format. Use it when the person has a view of their own or wants a basket shaped '
          'to their constraints, instead of asking Hence to research one.' % THESIS_FORMAT,
          GUIDE, get_thesis_guide),
]

BY_NAME = {t['name']: t for t in TOOLS}

# Tools that read a connected person's own account. They exist only while sign-in is switched
# on and configured (config.accounts_active); each names the permission it needs.
ACCOUNT_TOOLS = [
    _tool('get_my_account', 'Your Hence account',
          'The Hence username of the person using this agent. Needs their Hence account to be connected: '
          'if it is not, the client will ask them to sign in to Hence and allow it.',
          ACCOUNT, get_my_account, scope='account:read', unread='Your account was not read.'),
    _tool('list_my_theses', 'Your theses',
          'The theses of the person using this agent: the ones they wrote (private ones included), saved, follow, hold '
          'on paper, or archived. Returns cards with a link and each one\'s `best_history` (see `history_note`); call get_my_thesis for one in full. If `unread_count` is '
          'present the list is not complete: say so. Needs their Hence account connected.',
          LIST_MY_THESES, list_my_theses, scope='theses:read', unread='Your theses were not read.'),
    _tool('get_my_thesis', 'Read one of your theses',
          'One thesis of the person using this agent in full, including a private one: the claim, every holding with '
          'its weight and reason, sources, checkpoints, versions, and a hypothetical price history. If `performance` '
          'is null, do not state a return. Needs their Hence account connected.',
          GET_MY_THESIS, get_my_thesis, scope='theses:read', unread='The thesis was not read.'),
    _tool('get_my_portfolio', 'Your positions and results',
          'What the person using this agent holds and has done on Hence: open perpetual positions read live from the '
          'venue, their Hyperliquid account value and available cash, outcome-market positions, realized trading '
          'results from recorded fills, and the last account value Hence recorded (with its date). With `include_spot`, '
          'also Robinhood Chain tokens and wallet stablecoins. It is NOT one total: `not_included` lists what is '
          'missing, and the parts must not be added together. If `positions.complete` is false, a wallet has entries '
          'in `unread`, or a section is in `unavailable`, say what could not be read; a null is unknown, never zero. '
          'If `no_wallet` is true, no wallet is linked to the account: say that, not that something failed. '
          'Needs their Hence account connected.',
          GET_MY_PORTFOLIO, get_my_portfolio, scope='portfolio:read', unread='Your portfolio was not read.'),
    _tool('check_thesis', 'Check a thesis you wrote',
          'Have Hence check a thesis you wrote in the %s format (see get_thesis_guide). Saves nothing. Returns every '
          'problem at once, each naming the field to change, warnings the person should hear, and the thesis as Hence '
          'would store it, with each holding named from Hence\'s own listings. Fix the problems and check again.' % THESIS_FORMAT,
          CHECK_THESIS, check_thesis, scope='theses:write', unread='The thesis was not checked.'),
    _tool('save_thesis_draft', 'Save a thesis as a draft',
          'Put a thesis you wrote into the person\'s Hence library as a private draft. Only after check_thesis has no '
          'problems AND the person has seen the thesis and agreed. It does not create, publish or trade anything: the '
          'person opens the returned url in Hence, reviews the draft and saves it there. It is labelled as written by '
          'you, not by Hence. Saving the same thesis again updates the same draft.',
          SAVE_THESIS, save_thesis_draft, scope='theses:write', writes=True,
          unread='Hence did not confirm the draft was saved. Saving the same thesis again updates the same draft.'),
    _tool('get_thesis_research', 'Follow Hence research',
          'The state of a research run Hence is doing for the person: queued, running (with what it is doing now), or '
          'finished, with the thesis and its url once there is one. Without a run_id, lists what is in progress and what '
          'recently finished. A run takes 20 to 40 minutes: check back, do not wait in a loop. Hence also notifies the '
          'person in the app when it finishes.',
          GET_RESEARCH, get_thesis_research, scope='theses:read', unread='The research was not read.'),
]

# Offered only while config.research_active(): the one tool that spends Hence's money.
RESEARCH_TOOLS = [
    _tool('start_thesis_research', 'Ask Hence to research an idea',
          'Ask Hence to research an idea and build a thesis for the person, the way the app does when they type one. It '
          'takes 20 to 40 minutes and counts toward the person\'s daily research limit, so ask them first. Steer it with '
          '`guidance`, `must_include`, `exclude` and `basket`. Returns a run_id: follow it with get_thesis_research. The '
          'finished thesis is Hence\'s research, saved to their account and shared like any thesis they create. To write '
          'the thesis yourself instead, at no cost to their limit, see get_thesis_guide.',
          START_RESEARCH, start_thesis_research, scope='theses:research', writes=True,
          unread='Hence did not confirm that research started. Asking again with the same request reaches the same run.'),
]


# Offered only while config.trades_active(). Neither places an order: the first stores a trade
# for the person to review and sign in Hence, the second reads back what they did with it.
TRADE_TOOLS = [
    _tool('propose_trade', 'Prepare a trade for the person',
          'Prepare ONE trade for the person to review and sign in Hence: a perpetual order, or a purchase of a spot token '
          'or of one side of an outcome market. It does NOT place the trade and you '
          'cannot place one: Hence stores it, the person opens the returned url, their own order ticket is filled in '
          'with your numbers, and they review and sign it with their own wallet (they can change anything first). Only '
          'when the person has asked for this trade or agreed to it in this conversation. Find the market with '
          'search_markets first. `size_usd` is the position\'s value, not the margin. Never say the trade was made: '
          'say it is waiting for them in Hence, give the url, and pass on every warning. Hence adds its fee to the '
          'order they sign; `hence_fee` says the most it can be. Hence allows 30 new proposals per account per day and 10 '
          'waiting at once; asking again for a proposal that already exists does not count.',
          PROPOSE_TRADE, propose_trade, scope='trades:propose', writes=True,
          unread='Hence did not confirm a proposal. Asking again with the same request reaches the same proposal.'),
    _tool('propose_basket', 'Prepare buying a thesis for the person',
          'Prepare buying the basket of ONE thesis for the person to review and sign in Hence: the thesis, how much money '
          'to put in, and optionally which basket (perps or spot) and a leverage. It does NOT buy anything and you cannot: '
          'the person opens the returned url, the thesis page\'s own ticket is filled in with the amount, and they review '
          'the basket and sign it with their own wallet. The holdings are the thesis\'s own; you cannot change them here. '
          'Only when the person asked for this or agreed to it in this conversation. `amount_usd` is the money put in, '
          'not the positions\' value. Never say it was bought: say it is waiting for them in Hence and give the url.',
          PROPOSE_BASKET, propose_basket, scope='trades:propose', writes=True,
          unread='Hence did not confirm a proposal. Asking again with the same request reaches the same proposal.'),
    _tool('get_trade_proposals', 'What happened to a prepared trade',
          'Where a trade you prepared stands: waiting, opened by the person, placed (with whether the venue\'s own '
          'record confirms the fill), dismissed, expired or withdrawn. Without a proposal_id, lists the trades you '
          'prepared for this person. Only `placed` means an order exists, and the order is what the person placed, '
          'which may differ from what you proposed. A basket is never reported as placed: Hence does not record that. '
          'For their positions, use get_my_portfolio.',
          GET_PROPOSALS, get_trade_proposals, scope='trades:propose', unread='The prepared trades were not read.'),
]


# Offered only while config.trading_active(): the agent places orders itself, with the person's
# money, within the limits they set in Hence. Its own permission (trades:place), apart from
# preparing trades, so a person who allowed an agent to prepare trades has not let it place one.
TRADING_TOOLS = [
    _tool('get_trading_status', 'What you may trade on your own',
          'What you may do on your own right now, and what you already did: whether the person has turned on agent trading for this '
          'connection in Hence (`status`), the markets it covers, the limits they set (per order, per day, leverage, slippage, until '
          'when), how much of today\'s limit is used and left, and your recent orders with what filled. If `status` is not "active", '
          'place_trade will be refused: tell the person what `how_to` says, and use propose_trade instead. A null figure was not read: '
          'it is not zero. You cannot add or move money: when the account needs some, give the person `fund_url`, which opens Add funds '
          'in Hence.',
          TRADING_STATUS, get_trading_status, scope='trades:place', unread='Agent trading was not read.'),
    _tool('place_trade', 'Place a trade for the person',
          'Places a REAL order with the person\'s money, immediately: a Hyperliquid perpetual, placed by Hence with no review step and '
          'no signature from the person. Use it only when the person asked for this trade in this conversation, or a standing instruction '
          'they gave in this conversation covers it, AND agent trading is active (call get_trading_status first if unsure). Otherwise do '
          'not: prepare it with propose_trade for them to review and sign in Hence. Find the market with search_markets first. Hence '
          'checks the order against the limits the person set and refuses what is outside them (`problems`). Always pass a '
          'client_order_id, and reuse it if you ask again: the same id reaches the same order, never a second one. `size_usd` is the '
          'position\'s value, not the margin; `close` reduces the existing position instead of opening one. Report the result exactly as '
          'returned: the status, filled_size and avg_price. If the status is not "filled" or "partly_filled", say plainly that it did not '
          'fill, or for "unknown" that Hence does not know yet. Pass on every warning. If it was rejected because the account does not '
          'hold enough money (`order.needs_funds`), give the person `fund_url` and wait for them: only they can add money.',
          PLACE_TRADE, place_trade, scope='trades:place', writes=True, destructive=True,
          unread='Hence did not confirm the order. Ask again with the same client_order_id: it reaches the same order, never a second one.'),
]

# Answered only while config.wallets_active(), and NOT in tools/list. Each needs the public half
# of a key the agent keeps in a file, and the two that change anything need that key's signature:
# the `hence` command line does both, an assistant in a chat can do neither, and a wallet made with
# a key nobody kept would hold money nobody could reach: that key is the wallet's only owner.
# So a chat is never offered them; the command line calls them by name. They take the
# permission agent trading takes (trades:place): the wallet is traded through that same path.
WALLET_TOOLS = [
    _tool('get_agent_wallet', 'This agent\'s own wallet',
          'The wallet this agent trades instead of its person\'s account, if it has one: its address, what it holds, what can be sent '
          'back, its positions, whether trading is on and within what limits, and the last requests made for it. For the `hence` '
          'command line (`hence wallet`). A null figure was not read: it is not zero.',
          GET_WALLET, get_agent_wallet, scope='trades:place', unread='The wallet was not read.'),
    _tool('create_agent_wallet', 'Make this agent a wallet of its own',
          'Makes a Hyperliquid account for this agent alone, owned by the key whose public half is sent and by nothing else: if '
          'that key is lost, nobody can move what the wallet holds, and the person is told so before they send money. It holds '
          'nothing until the person sends money to it. Asked again with the same key it is the same wallet. For the `hence` command '
          'line (`hence wallet create`), which keeps the key.',
          CREATE_WALLET, create_agent_wallet, scope='trades:place', writes=True,
          unread='Hence did not confirm the wallet. Ask again with the same key: it reaches the same wallet, never a second one.'),
    _tool('set_agent_wallet_trading', 'Turn the wallet\'s trading on or off',
          'On: Hence makes a trading key for the wallet and answers with the requests the wallet\'s key must sign (approve that key, and '
          'Hence\'s fee). Nothing is on until they are signed and sent with sign_agent_wallet_request. Off: Hence destroys the trading '
          'key at once. For the `hence` command line (`hence wallet trade`).',
          WALLET_TRADING, set_agent_wallet_trading, scope='trades:place', writes=True,
          unread='Hence did not confirm that. Read the wallet before asking again.'),
    _tool('send_from_agent_wallet', 'Send money from the wallet back to the person',
          'Prepares sending US dollars from the wallet to one of the PERSON\'S own wallets on Hence, and nowhere else: answers with the '
          'request the wallet\'s key must sign. Nothing moves until it is signed and sent with sign_agent_wallet_request. For the '
          '`hence` command line (`hence wallet send`).',
          WALLET_SEND, send_from_agent_wallet, scope='trades:place', writes=True,
          unread='Hence did not confirm that. Nothing was sent; read the wallet before asking again.'),
    _tool('sign_agent_wallet_request', 'Send the wallet key\'s signature over a request',
          'Sends one request the wallet\'s key has signed: Hence checks the signature, has the wallet sign, and sends the result to '
          'Hyperliquid. A send cannot be undone. For the `hence` command line.',
          WALLET_SIGN, sign_agent_wallet_request, scope='trades:place', writes=True, destructive=True,
          unread='Hence did not confirm that. Read the wallet (`hence wallet`) to see whether it happened before sending it again.'),
]

# Listed only while config.wallets_run_by_hence(): the wallet Hence runs for this agent. Unlike the
# tools above, nothing here needs a key or a signature from the agent, so a chat can use them. The
# same permission as agent trading (trades:place). Two of them move or can move money: turning
# trading on lets Hence place this agent's orders from the wallet, and a send cannot be undone.
_OWN = ('Hence runs this wallet for this agent and you hold no key for it. It holds only what the person sent to it; money leaves it only '
        'towards the person\'s own wallets on Hence, and the person can bring it home from Hence at any time.')
OWN_WALLET_TOOLS = [
    _tool('get_own_wallet', 'The wallet Hence runs for this agent',
          'The wallet Hence runs for this agent, if it has one: a Hyperliquid account you trade instead of the person\'s own account. ' + _OWN +
          ' Returns its address, what it holds and can send back (`can_send_usd`), its positions, its account mode, whether trading is on and '
          'within what limits, the person\'s wallets money can go back to (`home`, by short tag), and the last steps Hence took for it. A null '
          'figure was not read: it is not zero. A step marked "unknown" may or may not have happened: never say it was done.',
          OWN_WALLET, get_own_wallet, scope='trades:place', unread='The wallet was not read.'),
    _tool('create_own_wallet', 'Make the wallet Hence runs for this agent',
          'Makes a wallet Hence runs for this agent: a Hyperliquid account only you trade, holding nothing until the person sends money to it. '
          + _OWN + ' Make one only when the person asked for a separate wallet for you. Asked again, it is the same wallet, never a second one.',
          OWN_WALLET, create_own_wallet, scope='trades:place', writes=True,
          unread='Hence did not confirm the wallet. Asking again reaches the same wallet, never a second one.'),
    _tool('set_own_wallet_trading', 'Turn trading on or off for the wallet Hence runs',
          'Turns trading on for the wallet Hence runs for this agent, within `limits`, or off (`on` false). On: Hence\'s server approves its '
          'trading key and its fee for the wallet and sets the account up itself; there is nothing for you to sign. From then on place_trade '
          'places your orders from this wallet, and Hence refuses any order outside the limits. Turn it on only with limits the person agreed '
          'to in this conversation. Report every step as returned: "done" happened, "refused" did not, and "unknown" is not known to have '
          'happened, never done. The person can stop it in Hence at any time.',
          OWN_WALLET_TRADING, set_own_wallet_trading, scope='trades:place', writes=True,
          unread='Hence did not confirm that. Not known whether trading was turned on or off: read the wallet before asking again.'),
    _tool('send_from_own_wallet', 'Send money from the wallet Hence runs back to the person',
          'Sends US dollars from the wallet Hence runs for this agent to one of the PERSON\'S own wallets on Hence, and nowhere else: Hence '
          'refuses any other destination. It happens at once and cannot be undone, so only when the person asked for it in this '
          'conversation. Give `amount_usd`, or `all` for everything that can be sent; `to` picks one of their wallets by its tag in `home`. '
          'Say what happened exactly as returned: a step marked "unknown" is not known to have happened, never sent and never failed. The '
          'person can also bring the money home themselves, from Hence, at any time.',
          OWN_WALLET_SEND, send_from_own_wallet, scope='trades:place', writes=True, destructive=True, idempotent=False,
          unread='Hence did not confirm that. Not known whether it was sent: read the wallet before asking again.'),
]

# Said in propose_trade's description only while place_trade is offered: a description that names
# a tool the server does not offer sends a model to call it and be told it does not exist.
PLACE_DIRECTLY = ' If the person has turned on agent trading in Hence and wants a perpetual order done now, place_trade places it directly.'


def _trade_tools():
    if not config.trading_active():
        return TRADE_TOOLS
    return [dict(t, description=t['description'] + PLACE_DIRECTLY) if t['name'] == 'propose_trade' else t for t in TRADE_TOOLS]


def listed():
    """The tools this server offers right now, in a stable order."""
    return (TOOLS + (ACCOUNT_TOOLS if config.accounts_active() else []) + (RESEARCH_TOOLS if config.research_active() else [])
            + (_trade_tools() if config.trades_active() else []) + (TRADING_TOOLS if config.trading_active() else [])
            + (OWN_WALLET_TOOLS if config.wallets_run_by_hence() else []))


def find(name):
    """A tool that can be called right now: the ones listed, and with config.wallets_active the wallet tools,
    which are answered and never listed (WALLET_TOOLS says why)."""
    return next((t for t in listed() + (WALLET_TOOLS if config.wallets_active() else []) if t['name'] == name), None)


def public_definition(tool):
    """What tools/list sends: everything but the handler and the server-side permission, plus
    the card that can draw its answer in a chat, when it has one (cards.py)."""
    from . import cards
    out = {k: v for k, v in tool.items() if k not in ('handler', 'scope', 'unread')}
    # Who may call it (OpenAI's per-tool securitySchemes; SEP-1488 proposes the same field for MCP):
    # a public tool runs signed out, an account tool needs a connection with its one permission.
    # ChatGPT shows its "connect" step only for a tool declared this way. Other clients ignore it.
    # Under sign-in first (config.sign_in_first) no tool runs signed out: a tool that reads public
    # data needs a connection too, with no permission of its own.
    public = [{'type': 'oauth2', 'scopes': []}] if config.sign_in_first() else [{'type': 'noauth'}]
    schemes = [{'type': 'oauth2', 'scopes': [tool['scope']]}] if tool.get('scope') else public
    out['securitySchemes'] = schemes
    out['_meta'] = dict(cards.tool_meta(tool['name']) or {}, securitySchemes=schemes)
    return out
