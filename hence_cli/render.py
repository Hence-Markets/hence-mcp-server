"""Tool answers as text a person can read in a terminal.

Two rules. A figure that was not read (null) is shown as "n/a", never as 0 or a blank that
could be taken for one. And nothing the server said is dropped: any top-level field a view
does not lay out itself is printed underneath it, so a note such as "one venue could not be
read" or "results are hypothetical" always reaches the person.
"""
import json

NA = 'n/a'


def pct(v, signed=True):
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return NA
    return ('%+.2f%%' if signed else '%.2f%%') % v


def money(v):
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return NA
    for limit, suffix in ((1e9, 'B'), (1e6, 'M'), (1e3, 'K')):
        if abs(v) >= limit:
            return '$%.2f%s' % (v / limit, suffix)
    return '$%.2f' % v


def price(v):
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return NA
    return ('%.2f' % v) if abs(v) >= 1 else ('%.6g' % v)


def count(v):
    """A whole number of things (trades, wins). The app stores some of them as floats."""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return NA
    return '%d' % v if float(v).is_integer() else '%g' % v


def text(v):
    return v if isinstance(v, str) and v else NA


def table(rows, headers):
    if not rows:
        return ''
    widths = [max(len(str(c)) for c in col) for col in zip(headers, *rows)]
    line = lambda cells: '  '.join(str(c).ljust(w) for c, w in zip(cells, widths)).rstrip()
    return '\n'.join([line(headers), line(['-' * w for w in widths])] + [line(r) for r in rows])


def _holding(h):
    if not isinstance(h, dict):
        return ''
    weight = h.get('weight_pct')
    return ' '.join(x for x in (text(h.get('symbol')), text(h.get('side')), ('%g%%' % weight) if isinstance(weight, (int, float)) else NA) if x)


def footer(value, shown):
    """Every top-level field the view did not lay out, so nothing is silently dropped."""
    out = []
    for key, v in value.items():
        if key in shown or v is None or v == [] or v == {}:
            continue
        label = key.replace('_', ' ')
        out.append('%s: %s' % (label, v if isinstance(v, (str, int, float)) and not isinstance(v, bool) else json.dumps(v, ensure_ascii=False)))
    return '\n'.join(out)


def _thesis_line(t, with_return=False):
    lines = ['%s  (%s, %s)' % (text(t.get('title')), text(t.get('author')), text(t.get('topic')))]
    if with_return:
        span = '%s to %s' % (t.get('return_1m_from'), t.get('return_1m_to')) if t.get('return_1m_from') and t.get('return_1m_to') else 'period not read'
        lines.append('  1 month: %s (%s)   basket: %s' % (pct(t.get('return_1m_pct')), span, text(t.get('basket'))))
    if isinstance(t.get('summary'), str) and t['summary']:
        lines.append('  ' + t['summary'])
    holdings = [_holding(h) for h in t.get('top_holdings') or []]
    count = t.get('holdings_count')
    if holdings:
        lines.append('  holds: %s%s' % (', '.join(h for h in holdings if h), (' (of %d)' % count) if isinstance(count, int) and count > len(holdings) else ''))
    lines.append('  ' + text(t.get('url')))
    return '\n'.join(lines)


def theses(value, with_return=False):
    rows = value.get('theses')
    if not isinstance(rows, list):
        return json.dumps(value, indent=2, ensure_ascii=False)
    body = '\n\n'.join(_thesis_line(t, with_return) for t in rows if isinstance(t, dict)) or 'No theses matched.'
    extra = footer(value, {'theses', 'next_cursor'})
    return body + ('\n\n' + extra if extra else '')


def thesis(value, also_shown=()):
    out = ['%s  (%s, %s)' % (text(value.get('title')), text(value.get('author')), text(value.get('topic')))]
    for label, key in (('Summary', 'summary'), ('Why now', 'why_now'), ('Counter-case', 'counter_case'), ('Wrong if', 'invalidation')):
        if isinstance(value.get(key), str) and value[key]:
            out.append('\n%s: %s' % (label, value[key]))
    holdings = value.get('holdings')
    if isinstance(holdings, list) and holdings:
        rows = [[text(h.get('symbol')), text(h.get('side')), ('%g%%' % h['weight_pct']) if isinstance(h.get('weight_pct'), (int, float)) else NA,
                 text(h.get('venue')), text(h.get('role'))] for h in holdings if isinstance(h, dict)]
        out.append('\n' + table(rows, ['holding', 'side', 'weight', 'venue', 'role']))
    perf = value.get('performance')
    if isinstance(perf, dict):
        out.append('\nPrice history, %s days (%s to %s): %s   %s: %s   worst drop: %s' % (
            perf.get('period_days', NA), text(perf.get('from')), text(perf.get('to')), pct(perf.get('return_pct')),
            text(perf.get('benchmark')), pct(perf.get('benchmark_return_pct')), pct(perf.get('max_drawdown_pct'))))
        if perf.get('complete') is not True:
            left = perf.get('holdings_left_out')
            out.append('  incomplete: %s holdings have no price history and are left out' % (left if isinstance(left, int) else 'some'))
        latest = perf.get('latest')
        if isinstance(latest, dict):
            out.append('  latest: %s as of %s%s' % (pct(latest.get('return_pct')), text(latest.get('at')), '' if latest.get('live') else ' (not live)'))
    elif 'performance' in value:
        out.append('\nPrice history: %s' % NA)
    checks = value.get('checkpoints')
    if isinstance(checks, list) and checks:
        out.append('\nCheckpoints:')
        out += ['  by %s: %s (%s)' % (text(c.get('by')), text(c.get('observable')), text(c.get('direction'))) for c in checks if isinstance(c, dict)]
    out.append('\n' + text(value.get('url')))
    shown = {'title', 'author', 'topic', 'summary', 'why_now', 'counter_case', 'invalidation', 'holdings', 'performance', 'checkpoints', 'url',
             'thesis_id', 'mechanism', 'sources', 'upkeep', 'other_baskets', 'paper_holdings', 'version_recorded_at', 'created_at', 'related'}
    extra = footer(value, shown | set(also_shown))
    return '\n'.join(out) + ('\n' + extra if extra else '')


def markets(value):
    rows = value.get('markets')
    if not isinstance(rows, list):
        return json.dumps(value, indent=2, ensure_ascii=False)
    listed = [m for m in rows if isinstance(m, dict)]
    cells = [[text(m.get('symbol')), text(m.get('kind')), text(m.get('venue')), price(m.get('price')), pct(m.get('change_24h_pct')),
              pct(m.get('funding_apr_pct')), money(m.get('open_interest_usd')), money(m.get('volume_24h_usd')), text(m.get('url'))]
             for m in listed if m.get('kind') != 'outcome']
    parts = []
    if cells:
        parts.append(table(cells, ['symbol', 'kind', 'venue', 'price', '24h', 'funding/yr', 'open interest', 'volume 24h', 'open in Hence']))
    # an outcome market is one row per side: its id is what `hence trade propose` takes, and its price is a probability
    sides = [[text(m.get('market_id')), text(m.get('name')), _chance(m.get('price')), text(m.get('closes_at')), text(m.get('url'))]
             for m in listed if m.get('kind') == 'outcome']
    if sides:
        parts.append(table(sides, ['market id', 'outcome market · side', 'price', 'closes', 'open in Hence']))
    body = '\n\n'.join(parts) or 'No markets matched.'
    extra = footer(value, {'markets'})
    return body + ('\n\n' + extra if extra else '')


def price_history(value):
    """`get_price_history`: one market's candles. The summary first, then every candle the
    server sent, oldest first; a null volume prints as n/a, never 0."""
    rows = value.get('candles')
    a = value.get('asset') if isinstance(value.get('asset'), dict) else {}
    if not isinstance(rows, list):
        return json.dumps(value, indent=2, ensure_ascii=False)
    forming = value.get('last_candle')
    out = ['%s  %s candles from %s  (%s)' % (text(a.get('symbol')), text(value.get('interval')), text(a.get('market_id')), text(a.get('venue'))),
           '  %s to %s: %s  (low %s, high %s; %s candles)' % (text(value.get('from')), text(value.get('to')), pct(value.get('change_pct')),
                                                              price(value.get('low')), price(value.get('high')), count(value.get('count'))),
           '  newest candle: %s' % ('still trading, so its close is the latest price' if forming == 'still forming'
                                    else 'closed' if forming == 'closed'
                                    else 'not recent, so its close is NOT the current price' if forming == 'not recent'
                                    else 'not known whether it has closed')]
    if value.get('covers_days_asked') is False:
        out.append('  These candles do not span the %s days asked for: they run from %s to %s.'
                   % (count(value.get('days_asked')), text(value.get('from')), text(value.get('to'))))
    elif value.get('covers_days_asked') is not True:
        out.append('  Not known whether these candles cover the %s days asked for.' % count(value.get('days_asked')))
    volume = lambda v: '{:,.2f}'.format(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else NA
    cells = [[text(r[0]), price(r[1]), price(r[2]), price(r[3]), price(r[4]), volume(r[5])] for r in rows if isinstance(r, list) and len(r) == 6]
    out.append('')
    out.append(table(cells, ['time (UTC)', 'open', 'high', 'low', 'close', 'volume']))
    if isinstance(a.get('url'), str):
        out.append('')
        out.append('trade in Hence: ' + a['url'])
    extra = footer(value, {'asset', 'interval', 'days_asked', 'from', 'to', 'count', 'columns', 'candles', 'change_pct', 'high', 'low',
                           'last_candle', 'covers_days_asked', 'how_to_read'})
    return '\n'.join(out) + ('\n\n' + extra if extra else '')


def movers(value):
    """`get_market_movers`: the ranking, then what was left out of it and why."""
    rows = value.get('markets')
    if not isinstance(rows, list):
        return json.dumps(value, indent=2, ensure_ascii=False)
    cells = [[text(m.get('market_id')), text(m.get('name')), price(m.get('price')), pct(m.get('change_24h_pct')), pct(m.get('funding_apr_pct')),
              money(m.get('open_interest_usd')), money(m.get('volume_24h_usd'))] for m in rows if isinstance(m, dict)]
    out = ['Ranked by %s' % text(value.get('ranked_by'))]
    if isinstance(value.get('incomplete'), str):
        out.append('INCOMPLETE: ' + value['incomplete'])
    out.append('')
    out.append(table(cells, ['market', 'name', 'price', '24h', 'funding/yr', 'open interest', 'volume 24h']) or text(value.get('note')))
    left = value.get('left_out') if isinstance(value.get('left_out'), dict) else {}
    out.append('')
    out.append('%s markets ranked; left out: %s under %s of 24h volume, %s with no figure to rank by'
               % (count(value.get('ranked')), count(left.get('below_min_volume')), money(value.get('min_volume_usd')), count(left.get('no_figure'))))
    extra = footer(value, {'markets', 'ranked_by', 'incomplete', 'left_out', 'ranked', 'min_volume_usd', 'rank', 'how_to_read'} | ({'note'} if not cells else set()))
    return '\n'.join(out) + ('\n\n' + extra if extra else '')


def _flow(v):
    """A signed dollar figure: +$1.20M bought on balance, -$340.00K sold."""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return NA
    return ('+' if v > 0 else '-' if v < 0 else '') + money(abs(v))


def _signed_count(v):
    return NA if not isinstance(v, (int, float)) or isinstance(v, bool) else '%+d' % v


def memecoins(value):
    """`get_memecoins`: the ranking, a line per token with the address it is traded by, then what was left out."""
    rows = value.get('markets')
    if not isinstance(rows, list):
        return json.dumps(value, indent=2, ensure_ascii=False)
    listed = [m for m in rows if isinstance(m, dict)]
    cells = [[text(m.get('symbol')), 'perp' if m.get('kind') == 'perp' else 'spot', price(m.get('price')), pct(m.get('change_24h_pct')),
              money(m.get('volume_24h_usd')), _flow(m.get('net_buying_24h_usd')), _signed_count(m.get('holders_change_24h')),
              pct(m.get('open_interest_change_24h_pct'), signed=True) if m.get('kind') == 'perp' else NA, text(m.get('market_id'))] for m in listed]
    out = ['Ranked by %s' % text(value.get('ranked_by'))]
    if isinstance(value.get('incomplete'), str):
        out.append('INCOMPLETE: ' + value['incomplete'])
    out.append('')
    out.append(table(cells, ['symbol', 'kind', 'price', '24h', 'volume 24h', 'net buying', 'holders 24h', 'open interest 24h', 'market id']) or text(value.get('note')))
    left = value.get('left_out') if isinstance(value.get('left_out'), dict) else {}
    out.append('')
    out.append('%s memecoins ranked; left out: %s under %s of 24h volume, %s with no figure to rank by'
               % (count(value.get('ranked')), count(left.get('below_min_volume')), money(value.get('min_volume_usd')), count(left.get('no_figure'))))
    extra = footer(value, {'markets', 'ranked_by', 'incomplete', 'left_out', 'ranked', 'min_volume_usd', 'rank', 'how_to_read', 'read'} | ({'note'} if not cells else set()))
    return '\n'.join(out) + ('\n\n' + extra if extra else '')


def _odds(v):
    """A Polymarket price, 0 to 1, as a percentage to one place: its prices run to a tenth of a cent."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
        return NA
    return '%.1f%%' % (v * 100)


def odds(value):
    """`get_polymarket_odds`: each event, then its open markets with every outcome's price."""
    events = value.get('events')
    if not isinstance(events, list):
        return json.dumps(value, indent=2, ensure_ascii=False)
    out = ['INCOMPLETE: ' + value['incomplete'], ''] if isinstance(value.get('incomplete'), str) else []
    shown = 0
    for e in events:
        if not isinstance(e, dict):
            continue
        shown += 1
        out.append('%s   (ends %s, 24h volume %s, %s open markets)' % (text(e.get('title')), text(e.get('ends')), money(e.get('volume_24h_usd')), count(e.get('markets_open'))))
        cells = []
        for m in e.get('markets') if isinstance(e.get('markets'), list) else []:
            if not isinstance(m, dict):
                continue
            sides = m.get('outcomes') if isinstance(m.get('outcomes'), list) else []
            prices = ' / '.join('%s %s' % (text(o.get('name')), _odds(o.get('price'))) for o in sides if isinstance(o, dict))
            cells.append([text(m.get('label') or m.get('question'))[:70], prices, _odds(m.get('best_bid')), _odds(m.get('best_ask')),
                          money(m.get('volume_24h_usd')), 'THIN' if m.get('thin') is True else ''])
        out.append(table(cells, ['market', 'price of each outcome', 'bid', 'ask', 'volume 24h', '']))
        if e.get('markets_not_shown'):
            out.append('and %s more open markets' % count(e.get('markets_not_shown')))
        if e.get('markets_not_read'):
            out.append('%s of its markets could not be read and are not shown' % count(e.get('markets_not_read')))
        out.append('')
    if not shown:
        out += [text(value.get('note')), '']
    extra = footer(value, {'events', 'how_to_read', 'incomplete'} | ({'note'} if not shown else set()))
    return '\n'.join(out).rstrip() + ('\n\n' + extra if extra else '')


def calls(value):
    """`get_podcast_calls`: how the calls on the asset split, when one was asked for, then each call in two lines."""
    rows = value.get('calls')
    if not isinstance(rows, list):
        return json.dumps(value, indent=2, ensure_ascii=False)
    out = []
    tally = value.get('tally')
    if isinstance(tally, dict):
        out.append('%s over %s: %s calls, %s long and %s short, %s named speakers (%s)'
                   % (text(value.get('symbol')), text(tally.get('over')), count(tally.get('calls')), count(tally.get('longs')), count(tally.get('shorts')),
                      count(tally.get('named_speakers')), text(tally.get('reading'))))
        out.append('')
    for c in rows:
        if not isinstance(c, dict):
            continue
        since = c.get('since_call') if isinstance(c.get('since_call'), dict) else None
        moved = 'not tracked'
        if since:
            against, priced = since.get('vs_btc_pct'), since.get('priced_on')
            moved = ('%s since' % pct(since.get('return_pct')) + (' (%s against Bitcoin)' % pct(against) if isinstance(against, (int, float)) else '')
                     + (', priced %s' % priced if isinstance(priced, str) and priced else ''))
        strength = ' %s/5' % c['conviction'] if isinstance(c.get('conviction'), int) else ''
        out.append('%s  %s  %s %s%s  %s' % (text(c.get('date')), c.get('speaker') if isinstance(c.get('speaker'), str) and c['speaker'] else 'speaker not identified', text(c.get('direction')),
                                            text(c.get('symbol') or c.get('asset')), strength, moved))
        out.append('    %s: %s' % (text(c.get('source')), text(c.get('thesis'))))
    if not rows:
        out.append(text(value.get('note')))
    extra = footer(value, {'calls', 'tally', 'symbol', 'how_to_read'} | ({'note'} if not rows else set()))
    return '\n'.join(out).rstrip() + ('\n\n' + extra if extra else '')


def news(value):
    """`get_market_news`: a line per headline, newest first."""
    rows = value.get('headlines')
    if not isinstance(rows, list):
        return json.dumps(value, indent=2, ensure_ascii=False)
    cells = [[text(h.get('published')), text(h.get('publisher')),
              ' '.join(a for a in h['about'] if isinstance(a, str)) if isinstance(h.get('about'), list) else '',
              text(h.get('title'))] for h in rows if isinstance(h, dict)]
    with_about = any(c[2] for c in cells)
    body = table([c if with_about else c[:2] + c[3:] for c in cells],
                 ['published', 'publisher', 'about', 'headline'] if with_about else ['published', 'publisher', 'headline'])
    extra = footer(value, {'headlines', 'how_to_read'})
    return text(value.get('covers')) + '\n\n' + body + ('\n\n' + extra if extra else '')


def _chance(v):
    """An outcome side's price, 0 to 1, as cents and a percentage. Not a number = %s: never 0.""" % NA
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v < 1:
        return NA
    return '%.2f (%d%%)' % (v, round(v * 100))


def account(value):
    """`get_my_account`. A username of null is a fact the server read (the account has not
    claimed one); the server says so in `note`, which is printed as it came."""
    name = value.get('username')
    out = ['Signed in as @%s' % name if isinstance(name, str) and name else 'Signed in to a Hence account']
    if isinstance(value.get('profile_url'), str) and value['profile_url']:
        out.append(value['profile_url'])
    if isinstance(value.get('connected_agent'), str) and value['connected_agent']:
        out.append('Connected as: ' + value['connected_agent'])
    allowed = value.get('allowed')
    if isinstance(allowed, list) and allowed:
        out.append('This connection may: ' + ', '.join(str(s) for s in allowed))
    extra = footer(value, {'username', 'profile_url', 'connected_agent', 'allowed'})
    return '\n'.join(out) + ('\n' + extra if extra else '')


def my_theses(value):
    rows = value.get('theses')
    if not isinstance(rows, list):
        return json.dumps(value, indent=2, ensure_ascii=False)
    lines = []
    for t in rows:
        if not isinstance(t, dict):
            continue
        marks = [text(t.get('visibility')), text(t.get('status'))] + (['research in progress'] if t.get('research_in_progress') else []) \
            + ([] if t.get('yours') else ['not yours'])
        lines.append('%s  [%s]\n  %s' % (text(t.get('title')), ', '.join(marks), text(t.get('url'))))
    body = '\n\n'.join(lines) or 'No theses in this list.'
    if value.get('next_cursor'):
        body += '\n\nMore: add --cursor %s' % value['next_cursor']
    extra = footer(value, {'theses', 'next_cursor'})
    return body + ('\n\n' + extra if extra else '')


def my_thesis(value):
    head = '[%s, %s%s]' % (text(value.get('visibility')), text(value.get('status')), '' if value.get('yours') else ', not yours')
    return head + '\n' + thesis(value, also_shown=('yours', 'visibility', 'status', 'saved', 'archived', 'research_in_progress', 'versions'))


def portfolio(value):
    out = []
    no_wallet = value.get('no_wallet') is True
    if no_wallet:
        # a fact the app read, not a failure: never printed as "could not be read"
        out.append('No wallet is linked to this Hence account, so there are no positions or balances to read.')
    held = value.get('open_positions')
    state = value.get('positions') if isinstance(value.get('positions'), dict) else {}
    if held is None and no_wallet:
        out.append('Open perpetual positions: none (no wallet linked)')
    elif held is None:
        out.append('Open perpetual positions: %s (they could not be read)' % NA)
    elif not held:
        out.append('Open perpetual positions: none')
    else:
        rows = [[text(p.get('coin')), text(p.get('side')), ('%g' % p['size']) if isinstance(p.get('size'), (int, float)) else NA,
                 price(p.get('entry_price')), money(p.get('value_usd')), money(p.get('unrealized_pnl_usd')),
                 ('%gx' % p['leverage']) if isinstance(p.get('leverage'), (int, float)) else NA, text(p.get('venue')), text(p.get('wallet'))]
                for p in held if isinstance(p, dict)]
        out.append('Open perpetual positions\n' + table(rows, ['market', 'side', 'size', 'entry', 'value', 'unrealized', 'leverage', 'venue', 'wallet']))
    if held is not None and state.get('complete') is not True and not no_wallet:
        missing = ['%s on %s' % (text(u.get('wallet')), text(u.get('venue'))) for u in state.get('could_not_read') or [] if isinstance(u, dict)]
        out.append('  not complete: ' + ('could not read ' + ', '.join(missing) if missing else 'some wallets were not read'))
    account_ = value.get('account') if isinstance(value.get('account'), dict) else None
    if account_:
        rows = [[text(w.get('wallet')), text(w.get('mode')), _exact(w.get('value_usd')), _exact(w.get('cash_available_usd')),
                 ('could not read ' + ', '.join(str(u) for u in w['unread'])) if w.get('unread') else '']
                for w in account_.get('wallets') or [] if isinstance(w, dict)]
        if rows:
            out.append('\nHyperliquid account\n' + table(rows, ['wallet', 'mode', 'value', 'cash available', '']))
            out.append('  total value: %s   total cash available: %s%s' % (
                _exact(account_.get('total_value_usd')), _exact(account_.get('total_cash_available_usd')),
                '' if account_.get('complete') is True else '   (not complete: a total is stated only when every wallet was read)'))
    held_outcomes = value.get('outcome_positions') if isinstance(value.get('outcome_positions'), dict) else None
    if held_outcomes:
        listed = held_outcomes.get('positions')
        if listed is None and no_wallet:
            out.append('\nOutcome positions: none (no wallet linked)')
        elif listed is None:
            out.append('\nOutcome positions: %s (they could not be read)' % NA)
        elif listed:
            rows = [[text(o.get('market')), text(o.get('side')), count(o.get('contracts')), price(o.get('price')), _exact(o.get('value_usd')), text(o.get('wallet'))]
                    for o in listed if isinstance(o, dict)]
            out.append('\nOutcome positions\n' + table(rows, ['market', 'side', 'contracts', 'price', 'value', 'wallet']))
    spot_ = value.get('spot') if isinstance(value.get('spot'), dict) else None
    if spot_:
        for w in spot_.get('wallets') or []:
            if not isinstance(w, dict):
                continue
            out.append('\nSpot, wallet %s' % text(w.get('wallet')))
            for key, label in (('tokens', 'tokens'), ('stablecoins', 'stablecoins'), ('other_assets', 'other coins (not counted as cash)')):
                if key == 'other_assets' and key not in w:
                    continue
                rows_ = w.get(key)
                if rows_ is None:
                    out.append('  %s: %s (could not be read)' % (label, NA))
                elif not rows_:
                    out.append('  %s: none' % label)
                else:
                    out.append(table([[text(r.get('symbol')), text(r.get('chain')), ('%g' % r['amount']) if isinstance(r.get('amount'), (int, float)) else NA,
                                       _exact(r.get('value_usd'))] for r in rows_ if isinstance(r, dict)], [label, 'chain', 'amount', 'value']))
        out.append('  tokens value: %s   stablecoins value: %s%s' % (_exact(spot_.get('tokens_value_usd')), _exact(spot_.get('stablecoins_value_usd')),
                                                                   '' if spot_.get('complete') is True else '   (not complete)'))
    results = value.get('trading_results')
    if not isinstance(results, dict):
        out.append('\nTrading results: %s (they could not be read)' % NA)
    elif results.get('has_history') is not True:
        out.append('\nTrading results: nothing recorded yet')
    else:
        windows = results.get('windows') if isinstance(results.get('windows'), dict) else {}
        rows = [[('%s days' % w) if w != 'all' else 'all time', money(v.get('realized')), money(v.get('fees')), money(v.get('volume')),
                 count(v.get('trades')), count(v.get('wins')), count(v.get('losses'))]
                for w, v in windows.items() if isinstance(v, dict)]
        out.append('\nRealized trading results (recorded fills)\n' + table(rows, ['window', 'realized', 'fees', 'volume', 'trades', 'wins', 'losses']))
    recorded = value.get('last_recorded_value')
    if isinstance(recorded, dict):
        out.append('\nLast account value Hence recorded: %s (recorded at %s, not the value now)' % (money(recorded.get('usd')), recorded.get('recorded_at_ms', NA)))
    missing = [n for n in value.get('not_included') or [] if isinstance(n, str)]
    if missing:
        out.append('\nNot included (this is not the whole portfolio):\n' + '\n'.join('  - ' + n for n in missing))
    extra = footer(value, {'open_positions', 'positions', 'account', 'outcome_positions', 'spot', 'trading_results', 'last_recorded_value', 'not_included',
                           'trading_results_days', 'as_of_ms', 'no_wallet'})
    return '\n'.join(out) + ('\n\n' + extra if extra else '')


def check(value):
    """`check_thesis` and `save_thesis_draft`: Hence's verdict on a thesis the agent wrote."""
    out = []
    problems = [p for p in value.get('problems') or [] if isinstance(p, dict)]
    if problems:
        out.append('%d problem%s. Nothing was saved.' % (len(problems), '' if len(problems) == 1 else 's'))
        out += ['  %s%s' % ((p.get('field') + ': ') if p.get('field') else '', text(p.get('problem'))) for p in problems]
    preview = value.get('thesis') if isinstance(value.get('thesis'), dict) else None
    if preview and not problems:
        out.append('%s  (%s, %s days, %s)' % (text(preview.get('title')), text(preview.get('topic')), preview.get('horizon_days', NA), text(preview.get('basket'))))
        rows = [[text(h.get('symbol')), text(h.get('name')), text(h.get('side')),
                 ('%g%%' % h['weight_pct']) if isinstance(h.get('weight_pct'), (int, float)) else NA, text(h.get('venue')), text(h.get('role'))]
                for h in preview.get('holdings') or [] if isinstance(h, dict)]
        out.append(table(rows, ['holding', 'name', 'side', 'weight', 'venue', 'role']))
        cash = preview.get('cash_weight_pct')
        out.append('cash: %s' % (('%g%%' % cash) if isinstance(cash, (int, float)) else NA))
    warnings = [w for w in value.get('warnings') or [] if isinstance(w, str)]
    if warnings:
        out.append('\nWorth knowing:')
        out += ['  - ' + w for w in warnings]
    if value.get('saved') is True:
        out.append('\n%s as a private draft: %s' % ('Updated' if value.get('already_saved') else 'Saved', text(value.get('url'))))
    extra = footer(value, {'ok', 'saved', 'problems', 'warnings', 'thesis', 'saved_as', 'draft_id', 'url', 'already_saved'})
    return '\n'.join(out) + ('\n\n' + extra if extra else '')


def research(value):
    """`start_thesis_research` and `get_thesis_research`."""
    if isinstance(value.get('in_progress'), list):
        out = []
        rows = [[text(r.get('idea')), text(r.get('stage') or r.get('status')), text(r.get('run_id')), text(r.get('url'))] for r in value['in_progress']]
        out.append('In progress\n' + table(rows, ['idea', 'stage', 'run', 'open in Hence']) if rows else 'Nothing in progress.')
        done = [[text(r.get('idea')), text(r.get('result')), text(r.get('at')), text(r.get('url'))] for r in value.get('recently_finished') or []]
        if done:
            out.append('\nRecently finished\n' + table(done, ['idea', 'result', 'when', 'open in Hence']))
        return '\n'.join(out)
    problems = [p for p in value.get('problems') or [] if isinstance(p, dict)]
    if problems:
        return '\n'.join(['%d problem%s. Nothing was started.' % (len(problems), '' if len(problems) == 1 else 's')]
                         + ['  %s%s' % ((p.get('field') + ': ') if p.get('field') else '', text(p.get('problem'))) for p in problems])
    run = value.get('run') if isinstance(value.get('run'), dict) else value
    out = ['%s  [%s]' % (text(run.get('idea')), text(run.get('status')))]
    if run.get('now'):
        out.append('  now: ' + run['now'])
    if run.get('outcome'):
        out.append('  ' + run['outcome'])
    if run.get('note'):
        out.append('  ' + run['note'])
    out.append('  thesis: %s' % (run['url'] if run.get('url') else ('none' if run.get('finished') else 'not ready yet')))
    out.append('  run: %s' % text(run.get('run_id')))
    out.append('  progress: %s' % text(run.get('progress_url')))
    nxt = value.get('next') or run.get('next')
    if isinstance(nxt, str):
        out.append('\n' + nxt)
    return '\n'.join(out)


def _exact(v):
    """A trade's size to the cent: never abbreviated, a person is about to sign for it."""
    return ('$' + format(v, ',.2f')) if isinstance(v, (int, float)) and not isinstance(v, bool) else NA


def _proposal(p):
    basket = p.get('kind') == 'basket'
    if basket:
        head = 'Buy basket: %s  %s%s%s  [%s]' % (
            text(p.get('thesis')), _exact(p.get('amount_usd')),
            (' at %sx' % p['leverage']) if isinstance(p.get('leverage'), int) and p['leverage'] > 1 else '',
            ('  %s' % p['basket']) if p.get('basket') else '', text(p.get('status')))
    elif p.get('venue') in ('spot', 'outcome'):
        # a purchase: no direction, no leverage, no order type
        head = 'Buy %s  %s  [%s]' % (text(p.get('market') or p.get('market_id')), _exact(p.get('size_usd')), text(p.get('status')))
        if p.get('market_closes_at'):
            head += '\n  market closes: %s' % text(p.get('market_closes_at'))
    else:
        head = '%s %s  %s%s  %s  [%s]' % (
            'Short' if p.get('side') == 'short' else 'Long', text(p.get('market') or p.get('market_id')), _exact(p.get('size_usd')),
            (' at %sx' % p['leverage']) if isinstance(p.get('leverage'), int) else '',
            ('limit ' + price(p.get('limit_price'))) if p.get('order_type') == 'limit' else 'market order', text(p.get('status')))
    out = [head]
    if p.get('note'):
        out.append('  note: ' + p['note'])
    order = p.get('order') if isinstance(p.get('order'), dict) else None
    if order:
        # a token purchase is confirmed on the chain, an order by the venue; "pending" is sent with no result
        # yet, printed as that and never as bought
        where = 'on the chain' if p.get('venue') == 'spot' else 'by the venue'
        if order.get('state') == 'pending':
            out.append('  order: sent, %s, not confirmed yet' % _exact(order.get('size_usd')))
        else:
            out.append('  order: %s, %s, %s' % (text(order.get('state')), _exact(order.get('size_usd')),
                                               ('confirmed ' if order.get('confirmed_by_venue') is True else 'not yet confirmed ') + where))
    else:
        out.append('  Not bought.' if basket else '  Not placed.')
    if p.get('status') in ('waiting', 'opened'):
        out.append('  review and sign in Hence: %s' % text(p.get('url')))
        out.append('  proposal: %s   expires: %s' % (text(p.get('proposal_id')), text(p.get('expires_at'))))
    else:
        # it can no longer be opened: the link is only where it is shown, not something to act on
        out.append('  proposal: %s   in Hence: %s' % (text(p.get('proposal_id')), text(p.get('url'))))
    if p.get('what_now'):
        out.append('  ' + p['what_now'])
    return '\n'.join(out)


def trade(value):
    """`propose_trade` and `get_trade_proposals`. A trade is shown as placed only when the
    answer carries an order; everything else says "Not placed"."""
    if isinstance(value.get('proposals'), list):
        rows = [p for p in value['proposals'] if isinstance(p, dict)]
        return '\n\n'.join(_proposal(p) for p in rows) if rows else 'No trades have been prepared from this terminal.'
    problems = [p for p in value.get('problems') or [] if isinstance(p, dict)]
    if problems:
        return '\n'.join(['%d problem%s. Nothing was prepared.' % (len(problems), '' if len(problems) == 1 else 's')]
                         + ['  %s%s' % ((p.get('field') + ': ') if p.get('field') else '', text(p.get('problem'))) for p in problems])
    p = value.get('proposal') if isinstance(value.get('proposal'), dict) else value
    out = [_proposal(p)]
    warnings = [w for w in value.get('warnings') or [] if isinstance(w, str)]
    if warnings:
        out.append('\nWorth knowing:')
        out += ['  - ' + w for w in warnings]
    fee = value.get('hence_fee') if isinstance(value.get('hence_fee'), dict) else None
    if fee and isinstance(fee.get('note'), str):
        out.append('\n' + fee['note'])
    return '\n'.join(out)


def _units(v):
    """A size in the market's own units, with every digit the server gave."""
    return ('%.12g' % v) if isinstance(v, (int, float)) and not isinstance(v, bool) else NA


def _order(o):
    """One order an agent placed: what was asked, and what the venue did as Hence recorded it. A
    fill is printed only for a status that is one; every other status says plainly what it is."""
    market = text(o.get('market') or o.get('market_id'))
    what = ('Close %s' % market) if o.get('close') is True else '%s %s' % ('Short' if o.get('side') == 'short' else 'Long', market)
    asked = _exact(o.get('size_usd')) if isinstance(o.get('size_usd'), (int, float)) else ('all of it' if o.get('close') is True else NA)
    out = ['%s  %s%s  [%s]' % (what, asked, (' at %sx' % o['leverage']) if isinstance(o.get('leverage'), int) else '', text(o.get('status')))]
    status = o.get('status')
    if status in ('filled', 'partly_filled'):
        out.append('  filled %s %s at %s, worth %s' % (_units(o.get('filled_size')), market, price(o.get('avg_price')), _exact(o.get('filled_usd'))))
        if status == 'partly_filled':
            out.append('  the rest of the size asked for did not fill')
    elif status == 'unknown':
        out.append('  Not known yet whether it went through: Hence is checking. See `hence trade limits` in a minute.')
    else:
        out.append('  Did not fill.')
    for key in ('problem', 'fee', 'note'):
        if isinstance(o.get(key), str) and o[key]:
            out.append('  %s: %s' % (key, o[key]))
    venue = o.get('venue_order_id')
    out.append('  order: %s   venue order: %s   at: %s' % (text(o.get('order_id')), venue if isinstance(venue, int) and not isinstance(venue, bool) else NA,
                                                         text(o.get('placed_at'))))
    if isinstance(o.get('what_now'), str) and o['what_now']:
        out.append('  ' + o['what_now'])
    if isinstance(o.get('market_url'), str) and o['market_url']:
        out.append('  market in Hence: ' + o['market_url'])
    return '\n'.join(out)


def placed(value):
    """`place_trade`: the order as Hence answered it, or why no order was placed."""
    out = []
    order = value.get('order') if isinstance(value.get('order'), dict) else None
    if order:
        lines = _order(order).split('\n')
        if value.get('already_placed') is True:
            lines.insert(1, '  (asked again with the same id: this is the same order, not a second one)')
        out += lines
    problems = [p for p in value.get('problems') or [] if isinstance(p, dict)]
    if problems:
        out.append('%d problem%s.%s' % (len(problems), '' if len(problems) == 1 else 's', '' if order else ' No order was placed.'))
        out += ['  %s%s' % ((p.get('field') + ': ') if p.get('field') else '', text(p.get('problem'))) for p in problems]
    warnings = [w for w in value.get('warnings') or [] if isinstance(w, str)]
    if warnings:
        out.append('\nWorth knowing:')
        out += ['  - ' + w for w in warnings]
    if isinstance(value.get('client_order_id'), str):
        out.append('client order id: %s' % value['client_order_id'])
    if order and order.get('needs_funds') is True:
        # the venue refused it for lack of money: say where money is added, and that the retry needs a new id
        link = value.get('fund_url')
        out.append('The account does not hold enough money for this order. %s Then place it again with a new --id.'
                   % (('Add money in Hence: %s' % link) if isinstance(link, str) and link else 'Add money in Hence (Wallet, Add funds).'))
    # `next` is said to an agent; everything else the server sent is printed
    extra = footer(value, {'ok', 'placed', 'already_placed', 'problems', 'warnings', 'order', 'next', 'client_order_id', 'fund_url'})
    return '\n'.join(out) + ('\n\n' + extra if extra else '')


def trading(value):
    """`get_trading_status`: whether this connection may place orders on its own, within what."""
    wallet = value.get('wallet')
    out = ['Agent trading: %s  (%s%s)' % (text(value.get('status')), text(value.get('markets')),
                                         (', wallet %s' % wallet) if isinstance(wallet, str) and wallet else '')]
    limits = value.get('limits') if isinstance(value.get('limits'), dict) else None
    if limits:
        lev = limits.get('max_leverage')
        out.append('  limits: %s per order, %s per day, leverage up to %s, slippage up to %s, until %s' % (
            _exact(limits.get('max_order_usd')), _exact(limits.get('daily_usd')), ('%sx' % lev) if isinstance(lev, int) and not isinstance(lev, bool) else NA,
            pct(limits.get('max_slippage_pct'), signed=False), text(limits.get('expires_at'))))
        out.append('  today: %s used, %s left' % (_exact(value.get('used_today_usd')), _exact(value.get('left_today_usd'))))
    if isinstance(value.get('problem'), str) and value['problem']:
        out.append('  problem: ' + value['problem'])
    if isinstance(value.get('how_to'), str) and value['how_to']:
        out.append('  ' + value['how_to'])
    if isinstance(value.get('setup_url'), str) and value['setup_url']:
        out.append('  ' + ('Change the limits or stop it: ' if value.get('status') == 'active' else 'Set it up: ') + value['setup_url'])
    if isinstance(value.get('fund_url'), str) and value['fund_url']:
        out.append('  Add money (only the person can): ' + value['fund_url'])
    recent = [o for o in value.get('recent') or [] if isinstance(o, dict)]
    out.append(('\nRecent orders\n' + '\n\n'.join(_order(o) for o in recent)) if recent else '\nNo orders placed by this agent yet.')
    extra = footer(value, {'status', 'wallet', 'markets', 'limits', 'used_today_usd', 'left_today_usd', 'problem', 'how_to', 'setup_url', 'fund_url',
                           'how_to_fund', 'recent', 'next'})
    return '\n'.join(out) + ('\n\n' + extra if extra else '')


def asset(value):
    """`get_asset`: what Hence knows about one asset. A section that was not read is said, by name."""
    a = value.get('asset') if isinstance(value.get('asset'), dict) else {}
    out = ['%s  (%s)%s' % (text(a.get('symbol')), text(a.get('class')), '' if a.get('tradeable_on_hence') is not False else '  research only: not traded on Hence')]
    prof = value.get('profile') if isinstance(value.get('profile'), dict) else None
    if prof:
        out.append('  %s' % ' · '.join(x for x in (prof.get('name'), prof.get('sector'), prof.get('industry'), prof.get('exchange')) if isinstance(x, str) and x))
    quote = value.get('quote') if isinstance(value.get('quote'), dict) else None
    if quote:
        rows = [[text(v.get('market_id')), price(v.get('price')), pct(v.get('change_24h_pct')), pct(v.get('funding_apr_pct')), money(v.get('open_interest_usd'))]
                for v in quote.get('venues') or [] if isinstance(v, dict)]
        if rows:
            out.append(table(rows, ['market', 'price', '24h', 'funding/yr', 'open interest']))
        for v in quote.get('venues') or []:
            # one side of an outcome market: the book as read, so a null price shows why it is null
            if isinstance(v, dict) and ('bid' in v or 'ask' in v):
                out.append('  best bid %s, best ask %s; other side %s' % (_chance(v.get('bid')), _chance(v.get('ask')), _chance(v.get('other_side_price'))))
        if isinstance(quote.get('note'), str):
            out.append('  ' + quote['note'])
        ref = quote.get('reference') if isinstance(quote.get('reference'), dict) else None
        if ref:
            out.append('  reference quote (may be delayed): %s  %s  52-week %s to %s' % (price(ref.get('price')), pct(ref.get('change_pct')),
                                                                                       price(ref.get('year_low')), price(ref.get('year_high'))))
    hist = value.get('history') if isinstance(value.get('history'), dict) else None
    if hist:
        out.append('  %s to %s: %s  (low %s, high %s; %s%s)' % (text(hist.get('from')), text(hist.get('to')), pct(hist.get('change_pct')),
                                                              price(hist.get('low')), price(hist.get('high')), text(hist.get('source')),
                                                              ('; from ' + hist['market_id']) if isinstance(hist.get('market_id'), str) else ''))
    an = value.get('analysts') if isinstance(value.get('analysts'), dict) else None
    if an:
        target, ratings = an.get('price_target') or {}, an.get('ratings') or {}
        out.append('  analysts: %s; target %s (low %s, high %s)' % (text(ratings.get('consensus')), price(target.get('consensus')), price(target.get('low')), price(target.get('high'))))
        for g in (an.get('recent_changes') or [])[:5]:
            if isinstance(g, dict):
                out.append('    %s  %s: %s -> %s' % (text(g.get('date')), text(g.get('firm')), text(g.get('from')), text(g.get('to'))))
    earn = value.get('earnings') if isinstance(value.get('earnings'), dict) else None
    if earn:
        out.append('  earnings: next %s' % text(earn.get('next_date')))
        for e in (earn.get('reported') or [])[:4]:
            if isinstance(e, dict):
                out.append('    %s  EPS %s (estimate %s)' % (text(e.get('date')), price(e.get('eps')), price(e.get('eps_estimate'))))
    ins = value.get('insiders') if isinstance(value.get('insiders'), dict) else None
    if ins:
        rows = [[text(t.get('traded') or t.get('filed')), text(t.get('who')), text(t.get('direction')), count(t.get('shares')), _exact(t.get('value_usd'))]
                for t in (ins.get('transactions') or [])[:8] if isinstance(t, dict)]
        out.append('  insiders:\n' + table(rows, ['date', 'who', 'did', 'shares', 'value']) if rows else '  insiders: none reported')
    fund = value.get('fundamentals') if isinstance(value.get('fundamentals'), dict) else None
    if fund:
        out.append('  P/E %s · gross margin %s · net margin %s · EV/sales %s' % (
            price(fund.get('pe')), pct(fund['gross_margin'] * 100, signed=False) if isinstance(fund.get('gross_margin'), (int, float)) else NA,
            pct(fund['net_margin'] * 100, signed=False) if isinstance(fund.get('net_margin'), (int, float)) else NA, price(fund.get('ev_to_sales'))))
    news = value.get('news') if isinstance(value.get('news'), dict) else None
    if news:
        out.append('  headlines (written by their publishers):')
        out += ['    %s  %s  (%s)' % (text(n.get('published'))[:10], text(n.get('title')), text(n.get('publisher'))) for n in (news.get('headlines') or [])[:8] if isinstance(n, dict)]
    rep = value.get('analysis') if isinstance(value.get('analysis'), dict) else None
    if rep:
        out.append('  Hence analysis (%s): %s' % (text(rep.get('date')), text(rep.get('verdict'))))
    for key, label in (('unavailable', 'could not be read'), ('not_applicable', 'does not apply to this asset')):
        names = [s for s in value.get(key) or [] if isinstance(s, str)]
        if names:
            out.append('  %s: %s' % (label, ', '.join(names)))
    markets_ = [m.get('url') for m in a.get('markets') or [] if isinstance(m, dict) and m.get('url')]
    if markets_:
        out.append('  trade in Hence: %s' % markets_[0])
    return '\n'.join(out)


def guide(value):
    return value.get('guide') if isinstance(value.get('guide'), str) else json.dumps(value, indent=2, ensure_ascii=False)


def _wallet_request(a):
    """One request made for the wallet, and where it stands."""
    line = '  [%s] %s' % (text(a.get('status')) if a.get('status') else 'to sign', text(a.get('what')))
    if isinstance(a.get('problem'), str) and a['problem']:
        line += '\n    ' + a['problem']
    return line


def wallet(value):
    """`get_agent_wallet` / `create_agent_wallet`: this agent's own wallet. A figure that was not read is n/a."""
    if value.get('status') != 'ready':
        return 'Agent wallet: %s\n  %s' % ('none' if value.get('status') == 'none' else 'not made yet', text(value.get('how_to')))
    out = ['Agent wallet %s' % text(value.get('address')),
           '  holds %s, of which %s can be sent back' % (_exact(value.get('balance_usd')), _exact(value.get('can_send_usd')))]
    if 'spot_usd' in value and value.get('spot_usd') != 0:
        # money on Hyperliquid's spot side: not in the figure above, and never left unsaid (unread is n/a)
        out.append('  and %s on the spot side, which is not traded or sent from here%s' % (
            _exact(value.get('spot_usd')), ' (not read)' if value.get('spot_usd') is None else ''))
    if isinstance(value.get('spot_note'), str) and value['spot_note']:
        out.append('  ' + value['spot_note'])          # dollars there, or other tokens there: the app's own sentence
    state = value.get('trading')
    out.append('  trading: %s%s' % ({'off': 'off', 'elsewhere': "off here (this agent trades the person's own account)"}.get(state, text(state)),
                                    '  (STOPPED by the person in Hence: only they can allow it again)' if value.get('stopped_by_person') is True else ''))
    limits = value.get('limits') if isinstance(value.get('limits'), dict) else None
    if limits:
        lev = limits.get('max_leverage')
        out.append('  limits: %s per order, %s per day, leverage up to %s, slippage up to %s, until %s' % (
            _exact(limits.get('max_order_usd')), _exact(limits.get('daily_usd')), ('%sx' % lev) if isinstance(lev, int) and not isinstance(lev, bool) else NA,
            pct(limits.get('max_slippage_pct'), signed=False), text(limits.get('expires_at'))))
    positions = value.get('positions')
    if positions is None:
        out.append('\nPositions: %s (not read)' % NA)
    elif positions:
        rows = [[text(p.get('market_id')), text(p.get('side')), _units(p.get('size')), price(p.get('entry_price')), _exact(p.get('value_usd')),
                 _exact(p.get('unrealized_pnl_usd'))] for p in positions if isinstance(p, dict)]
        out.append('\nPositions\n' + table(rows, ['market', 'side', 'size', 'entry', 'value', 'unrealized']))
        more = value.get('more_positions')
        if isinstance(more, int) and not isinstance(more, bool) and more > 0:
            out.append('  and %d more that are not shown here' % more)
    else:
        out.append('\nNo open positions.')
    recent = [a for a in value.get('requests') or [] if isinstance(a, dict)]
    if recent:
        out.append('\nLast requests\n' + '\n'.join(_wallet_request(a) for a in recent))
    for key, label in (('how_to_fund', 'Adding money'), ('how_to_send', 'Taking money out')):
        if isinstance(value.get(key), str) and value[key]:
            out.append('\n%s: %s' % (label, value[key]))
    extra = footer(value, {'status', 'address', 'balance_usd', 'can_send_usd', 'spot_usd', 'spot_note', 'positions', 'more_positions', 'trading',
                           'stopped_by_person', 'limits', 'how_to_fund', 'how_to_send', 'requests', 'next'})
    return '\n'.join(out) + ('\n\n' + extra if extra else '')


def wallet_requests(value):
    """`set_agent_wallet_trading` / `send_from_agent_wallet`: what the wallet's key is asked to sign, or why nothing was
    asked. (Turning trading off answers `stopped`.)"""
    if isinstance(value.get('stopped'), bool):
        return 'Trading is off for this wallet: Hence destroyed its trading key.' if value['stopped'] else 'Trading was not on for this wallet. Nothing changed.'
    out = []
    problems = [p for p in value.get('problems') or [] if isinstance(p, dict)]
    if problems:
        out.append('%d problem%s. Nothing was asked of the wallet.' % (len(problems), '' if len(problems) == 1 else 's'))
        out += ['  %s%s' % ((p.get('field') + ': ') if p.get('field') else '', text(p.get('problem'))) for p in problems]
    requests = [a for a in value.get('requests') or [] if isinstance(a, dict)]
    if requests:
        out.append('To sign:')
        out += [_wallet_request(a) for a in requests]
    extra = footer(value, {'ok', 'problems', 'requests', 'next'})
    return '\n'.join(out) + ('\n\n' + extra if extra else '')


def wallet_result(value):
    """`sign_agent_wallet_request`: what happened to one signed request. "Done" is printed only for a status that is."""
    problems = [p for p in value.get('problems') or [] if isinstance(p, dict)]
    if problems:
        return '\n'.join(['Nothing was sent.'] + ['  %s%s' % ((p.get('field') + ': ') if p.get('field') else '', text(p.get('problem'))) for p in problems])
    status = value.get('status')
    out = ['%s  [%s]' % (text(value.get('what')), text(status))]
    if status == 'done':
        out.append('  Done.')
    elif status == 'unknown':
        out.append('  Not known whether it happened: the answer was lost. `hence wallet` shows where the wallet stands.')
    else:
        out.append('  It did not happen.')
    for key in ('problem', 'what_now'):
        if isinstance(value.get(key), str) and value[key] and value[key] != 'Done.':
            out.append('  ' + value[key])
    if isinstance(value.get('trading'), str):
        out.append('  trading for this wallet: %s' % value['trading'])
    extra = footer(value, {'action_id', 'kind', 'what', 'status', 'problem', 'what_now', 'trading', 'next'})
    return '\n'.join(out) + ('\n\n' + extra if extra else '')


UNKNOWN_STEP = '    Not known whether it happened: its answer was lost. `hence wallet` shows where the wallet stands.'


def _step(s):
    """One step Hence's server took for a wallet it runs. "unknown" is never printed as done, or as failed."""
    line = '  [%s] %s' % (text(s.get('status')), text(s.get('what')))
    if s.get('status') == 'unknown':
        line += '\n' + UNKNOWN_STEP
    for key in ('problem', 'what_now'):
        if isinstance(s.get(key), str) and s[key]:
            line += '\n    ' + s[key]
    return line


def own_wallet(value):
    """`get_own_wallet` / `create_own_wallet`: the wallet Hence runs for this agent. A figure that was not read is n/a."""
    if value.get('status') != 'ready':
        failed = value.get('problem') if value.get('status') == 'creating' and isinstance(value.get('problem'), str) and value['problem'] else None
        out = ['Agent wallet: none. `hence wallet create` makes one: a Hyperliquid account Hence runs for this agent, holding only what '
               'you send to it.' if value.get('status') == 'none' else
               # made and not confirmed is said as that, in Hence's own words: never as "still being made"
               'Agent wallet: not used. %s' % failed if failed else
               'Agent wallet: Hence is still making it. Run `hence wallet` again in a moment.']
    else:
        out = ['Agent wallet %s  (Hence runs it: this terminal holds no key for it)' % text(value.get('address')),
               '  holds %s, of which %s can be sent back' % (_exact(value.get('balance_usd')), _exact(value.get('can_send_usd'))),
               '  account mode: %s' % (text(value['account_mode']) if isinstance(value.get('account_mode'), str) else NA + ' (not read)')]
        state = value.get('trading')
        out.append('  trading: %s%s' % ({'off': 'off', 'elsewhere': "off here (this agent trades the person's own account)"}.get(state, text(state)),
                                        '  (STOPPED by the person in Hence: only they can allow it again)' if value.get('stopped_by_person') is True else ''))
        limits = value.get('limits') if isinstance(value.get('limits'), dict) else None
        if limits:
            lev = limits.get('max_leverage')
            out.append('  limits: %s per order, %s per day, leverage up to %s, slippage up to %s, until %s' % (
                _exact(limits.get('max_order_usd')), _exact(limits.get('daily_usd')), ('%sx' % lev) if isinstance(lev, int) and not isinstance(lev, bool) else NA,
                pct(limits.get('max_slippage_pct'), signed=False), text(limits.get('expires_at'))))
        positions = value.get('positions')
        if positions is None:
            out.append('\nPositions: %s (not read)' % NA)
        elif positions:
            rows = [[text(p.get('market_id')), text(p.get('side')), _units(p.get('size')), price(p.get('entry_price')), _exact(p.get('value_usd')),
                     _exact(p.get('unrealized_pnl_usd'))] for p in positions if isinstance(p, dict)]
            out.append('\nPositions\n' + table(rows, ['market', 'side', 'size', 'entry', 'value', 'unrealized']))
            more = value.get('more_positions')
            if isinstance(more, int) and not isinstance(more, bool) and more > 0:
                out.append('  and %d more that are not shown here' % more)
        else:
            out.append('\nNo open positions.')
        recent = [s for s in value.get('recent') or [] if isinstance(s, dict)]
        if recent:
            out.append('\nLast steps Hence took\n' + '\n'.join(_step(s) for s in recent))
    home = [t for t in value.get('home') or [] if isinstance(t, str)]
    if home:
        out.append('\nMoney from it goes only to your wallets on Hence: %s' % ', '.join(home))
    for key, label in (('how_to_fund', 'Adding money'), ('how_to_send', 'Taking money out')):
        if isinstance(value.get(key), str) and value[key]:
            out.append('\n%s: %s' % (label, value[key]))
    extra = footer(value, {'kind', 'status', 'address', 'balance_usd', 'can_send_usd', 'account_mode', 'positions', 'more_positions', 'trading',
                           'stopped_by_person', 'limits', 'home', 'how_to', 'how_to_fund', 'how_to_send', 'recent', 'problem', 'next'})
    return '\n'.join(out) + ('\n\n' + extra if extra else '')


def own_wallet_steps(value):
    """`set_own_wallet_trading` / `send_from_own_wallet`: what Hence's server did, step by step, or why it did nothing.
    (Turning trading off answers `stopped`.) Nothing here was signed by this terminal."""
    if isinstance(value.get('stopped'), bool):
        return 'Trading is off for this wallet.' if value['stopped'] else 'Trading was not on for this wallet. Nothing changed.'
    out = []
    problems = [p for p in value.get('problems') or [] if isinstance(p, dict)]
    steps = [s for s in value.get('steps') or [] if isinstance(s, dict)]
    if problems:
        out.append('%d problem%s.%s' % (len(problems), '' if len(problems) == 1 else 's', '' if steps else ' Nothing was done.'))
        out += ['  %s%s' % ((p.get('field') + ': ') if p.get('field') else '', text(p.get('problem'))) for p in problems]
    if steps:
        out.append('What Hence did:')
        out += [_step(s) for s in steps]
    if isinstance(value.get('trading'), str):
        out.append('  trading for this wallet: %s' % value['trading'])
    if isinstance(value.get('note'), str) and value['note']:
        out.append('  ' + value['note'])
    extra = footer(value, {'ok', 'problems', 'steps', 'trading', 'sent_usd', 'note', 'next'})
    return '\n'.join(out) + ('\n\n' + extra if extra else '')


def tools(found):
    rows = [[t.get('name', ''), (t.get('title') or '')] for t in found if isinstance(t, dict)]
    return table(rows, ['tool', 'what it does'])


VIEWS = {'search_theses': theses, 'get_featured_theses': lambda v: theses(v, with_return=True), 'get_thesis': thesis,
         'search_markets': markets, 'get_asset': asset, 'get_price_history': price_history, 'get_market_movers': movers,
         'get_memecoins': memecoins, 'get_polymarket_odds': odds, 'get_podcast_calls': calls, 'get_market_news': news, 'get_my_account': account, 'list_my_theses': my_theses, 'get_my_thesis': my_thesis,
         'get_my_portfolio': portfolio, 'get_thesis_guide': guide, 'check_thesis': check, 'save_thesis_draft': check,
         'start_thesis_research': research, 'get_thesis_research': research, 'propose_trade': trade, 'propose_basket': trade, 'get_trade_proposals': trade,
         'place_trade': placed, 'get_trading_status': trading,
         'get_agent_wallet': wallet, 'create_agent_wallet': wallet, 'set_agent_wallet_trading': wallet_requests,
         'send_from_agent_wallet': wallet_requests, 'sign_agent_wallet_request': wallet_result,
         'get_own_wallet': own_wallet, 'create_own_wallet': own_wallet, 'set_own_wallet_trading': own_wallet_steps,
         'send_from_own_wallet': own_wallet_steps}


def show(tool, value, as_json=False):
    """The text for a tool's answer. Unknown tools (anything the server gained after this
    release) print as JSON: complete, if not pretty."""
    if as_json or tool not in VIEWS:
        return json.dumps(value, indent=2, ensure_ascii=False)
    return VIEWS[tool](value)
