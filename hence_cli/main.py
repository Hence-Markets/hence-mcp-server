"""hence: the command.

    hence theses search <words>      public theses about something
    hence theses featured            today's featured theses
    hence thesis <id or link>        one thesis in full
    hence markets <words>            what can be traded on Hence, and where
    hence asset <market id|ticker>   research on one asset: price, history, analysts, insiders, earnings, news
    hence memecoins [rank]           memecoins ranked: gainers, losers, volume, net_buying, holder_growth and more
    hence odds <words>               what Polymarket prices an event at
    hence calls [ticker]             trade calls from podcasts and newsletters, newest first or for one asset
    hence news [crypto|stocks]       the latest market headlines
    hence login | logout | whoami    connect this terminal to your Hence account
    hence login --link               the same with no browser here: a link to open on any device
    hence my theses                  your own theses, private ones included
    hence my thesis <id or link>     one of them in full
    hence portfolio                  your open positions and trading results
    hence guide                      how to write a Hence thesis yourself
    hence draft new > thesis.json    a blank thesis to fill in
    hence draft check thesis.json    what is wrong with it (nothing is saved)
    hence draft save thesis.json     save it to your Hence library as a private draft
    hence research start "<idea>"    ask Hence to research an idea (20 to 40 minutes; counts toward your daily limit)
    hence research status <run>      how a research run is going
    hence research list              what is in progress and what recently finished
    hence trade propose perp:BTC long 200   prepare a trade to review and sign in Hence (places nothing)
    hence trade propose hip4:1212:0 buy 25  the same for buying a spot token or one side of an outcome market
    hence trade basket <thesis> 500  prepare buying a thesis's basket, to review and sign in Hence (buys nothing)
    hence trade status <proposal>    what happened to it
    hence trade list                 the trades prepared from this terminal
    hence trade limits               whether agent trading is on, within what limits, and what was placed
    hence trade place perp:BTC long 200     place a REAL order now with your money, within your limits (agent trading)
    hence trade close perp:BTC [100]        reduce (or close all of) a position now (agent trading)
    hence wallet                     this agent's own wallet: its address, what it holds, whether it trades
    hence wallet create              make one: a Hyperliquid account only this agent trades, holding only what is sent to it
                                     (one Hence runs, where this Hence offers them; otherwise one this machine holds the key to)
    hence wallet trade --max-order 50 --daily 200   turn its trading on, within limits you choose (--off turns it off)
    hence wallet send 25             send money from it back to your own Hence wallet (shows the address, then asks)
    hence tools                      everything the server offers right now
    hence call <tool> --arg k=v      any tool, including ones newer than this release

Add --json to any of them for the exact structured answer.

Exit codes: 0 done; 1 Hence could not do it (the reason is on stderr, stdout is empty);
2 the command was not understood; 3 this needs `hence login`. `hence trade place` and
`hence trade close` exit 0 only when the order filled, in whole or in part.
"""
import argparse
import json
import os
import re
import secrets
import sys

from . import VERSION, auth, render, wallet
from .client import DEFAULT_SERVER, Client, CliError, SignInNeeded, ToolFailed, check_server
from .store import Store

UUID = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}')
PROPOSAL = re.compile(r'pr_[A-Za-z0-9_-]{22}(?![A-Za-z0-9_-])')
CLIENT_ID = re.compile(r'[A-Za-z0-9._-]{1,64}')


def _parser():
    common = argparse.ArgumentParser(add_help=False)
    # SUPPRESS: these may be typed before or after the command, and a sub-command's unset
    # default must not overwrite a value typed before it
    common.add_argument('--json', action='store_true', default=argparse.SUPPRESS, help='print the exact structured answer')
    common.add_argument('--server', default=argparse.SUPPRESS, help='the Hence MCP server (default: $HENCE_MCP_URL or %s)' % DEFAULT_SERVER)
    p = argparse.ArgumentParser(prog='hence', description='Hence from a terminal: public theses, tradable markets, and your account.',
                                parents=[common])
    p.add_argument('--version', action='version', version='hence ' + VERSION)
    sub = p.add_subparsers(dest='command', metavar='command')

    theses = sub.add_parser('theses', help='search public theses, or list the featured ones', parents=[common])
    tsub = theses.add_subparsers(dest='what', metavar='search|featured')
    search = tsub.add_parser('search', help='public theses about something', parents=[common])
    search.add_argument('query', nargs='*')
    search.add_argument('--basket', choices=['all', 'perps', 'spot'])
    search.add_argument('--sort', choices=['relevant', 'latest', 'return_30d'])
    search.add_argument('--limit', type=int)
    featured = tsub.add_parser('featured', help="today's featured theses", parents=[common])
    featured.add_argument('--topic')
    featured.add_argument('--limit', type=int)

    thesis = sub.add_parser('thesis', help='one thesis in full', parents=[common])
    thesis.add_argument('id', help='a thesis id, or its Hence link')
    thesis.add_argument('--days', type=int, choices=[30, 90, 180, 365], help='price-history period')
    thesis.add_argument('--related', action='store_true', help='include related theses')

    markets = sub.add_parser('markets', help='what can be traded on Hence, and where', parents=[common])
    markets.add_argument('query', nargs='*')
    markets.add_argument('--kind', choices=['all', 'perp', 'spot', 'outcome'])
    markets.add_argument('--limit', type=int)

    asset = sub.add_parser('asset', help='research on one asset: price, history and, for a company, analysts, insiders, earnings, news', parents=[common])
    asset.add_argument('id', help='a market id from `hence markets` (perp:xyz:NVDA) or a ticker (NVDA)')
    asset.add_argument('--sections', help='comma-separated: quote,history,profile,analysts,insiders,earnings,news,fundamentals,analysis')
    asset.add_argument('--all', action='store_true', help='every section')

    history = sub.add_parser('history', help='one market\'s candles: open, high, low, close and volume at 1h, 4h or 1d', parents=[common])
    history.add_argument('id', help='a perpetual\'s market id from `hence markets` (perp:xyz:NVDA) or a ticker (NVDA)')
    history.add_argument('--interval', choices=['1h', '4h', '1d'], help='the length of one candle (left out: 1d)')
    history.add_argument('--days', type=int, choices=[7, 30, 90, 365], help='how far back. 1h: 7 or 30. 4h: 7, 30 or 90. 1d: 30, 90 or 365')

    movers = sub.add_parser('movers', help='Hence\'s perpetuals ranked: biggest rises or falls, most volume or open interest, dearest funding', parents=[common])
    movers.add_argument('rank', nargs='?', choices=['gainers', 'losers', 'volume', 'open_interest', 'funding_high', 'funding_low'])
    movers.add_argument('--venue', choices=['all', 'hyperliquid', 'builder_venues'], help='hyperliquid: crypto. builder_venues: stocks, indices, commodities')
    movers.add_argument('--min-volume', type=int, dest='min_volume', metavar='USD', help='leave out markets with less 24h volume (left out: 1,000,000)')
    movers.add_argument('--limit', type=int)

    memes = sub.add_parser('memecoins', help='memecoins ranked: rises and falls, volume, net buying, holder growth, open-interest growth', parents=[common])
    memes.add_argument('rank', nargs='?', choices=['gainers', 'losers', 'volume', 'net_buying', 'net_selling', 'holder_growth', 'open_interest_growth'])
    memes.add_argument('--venue', choices=['all', 'perps', 'spot'], help='perps: Hyperliquid\'s memecoin perpetuals. spot: memecoins on Robinhood Chain')
    memes.add_argument('--min-volume', type=int, dest='min_volume', metavar='USD', help='leave out markets with less 24h volume (left out: 25,000)')
    memes.add_argument('--limit', type=int)

    odds = sub.add_parser('odds', help='what Polymarket prices an event at: each outcome\'s price, bid and ask, volume', parents=[common])
    odds.add_argument('query', nargs='+', help='words from the event, e.g. fed decision')
    odds.add_argument('--limit', type=int, help='how many events (left out: 5, at most 8)')

    calls = sub.add_parser('calls', help='trade calls from podcasts and newsletters: who said to buy or sell what, and what it did since', parents=[common])
    calls.add_argument('symbol', nargs='?', help='a ticker (BTC, NVDA) for the calls on that asset and how they split; left out: the newest calls on anything')
    calls.add_argument('--tracked', action='store_true', help='only calls Hence has priced since they were made')
    calls.add_argument('--limit', type=int)

    news = sub.add_parser('news', help='the latest headlines: crypto market-wide, or eight large US technology companies', parents=[common])
    news.add_argument('market', nargs='?', choices=['crypto', 'stocks'])
    news.add_argument('--limit', type=int)

    my = sub.add_parser('my', help='your own theses (needs hence login)', parents=[common])
    msub = my.add_subparsers(dest='what', metavar='theses|thesis')
    mine = msub.add_parser('theses', help='your theses, private ones included', parents=[common])
    mine.add_argument('--which', choices=['created', 'saved', 'following', 'paper', 'archived', 'all'])
    mine.add_argument('--limit', type=int)
    mine.add_argument('--cursor')
    one = msub.add_parser('thesis', help='one of your theses in full', parents=[common])
    one.add_argument('id', help='a thesis id, or its Hence link')
    one.add_argument('--days', type=int, choices=[30, 90, 180, 365], help='price-history period')

    portfolio = sub.add_parser('portfolio', help='your open positions and trading results (needs hence login)', parents=[common])
    portfolio.add_argument('--days', type=int, help='window for the per-market results (1 to 365)')
    portfolio.add_argument('--spot', action='store_true', help='also read Robinhood Chain tokens and wallet stablecoins (slower)')

    sub.add_parser('guide', help='how to write a Hence thesis yourself', parents=[common])
    draft = sub.add_parser('draft', help='a thesis you wrote: check it, or save it as a draft (needs hence login)', parents=[common])
    dsub = draft.add_subparsers(dest='what', metavar='new|check|save')
    dsub.add_parser('new', help='print a blank thesis to fill in', parents=[common])
    for name, text in (('check', 'what is wrong with it; nothing is saved'), ('save', 'save it to your Hence library as a private draft')):
        one_draft = dsub.add_parser(name, help=text, parents=[common])
        one_draft.add_argument('file', help='the thesis as JSON, or - to read it from standard input')
        if name == 'save':
            one_draft.add_argument('--yes', action='store_true', help='do not ask before saving')

    login = sub.add_parser('login', help='connect this terminal to your Hence account', parents=[common])
    login.add_argument('--link', action='store_true',
                       help='no browser on this machine: get a link and a short code to open on any device, and wait for the answer')
    login.add_argument('--no-wait', action='store_true',
                       help='with --link: print the link and return; run `hence login --link` again to finish once it is allowed')
    sub.add_parser('logout', help='disconnect this terminal', parents=[common])
    sub.add_parser('whoami', help='the Hence account this terminal is connected to', parents=[common])
    sub.add_parser('tools', help='everything the server offers right now', parents=[common])

    research = sub.add_parser('research', help='Hence research: start it, or follow it (needs hence login)', parents=[common])
    rsub = research.add_subparsers(dest='what', metavar='start|status|list')
    start = rsub.add_parser('start', help='ask Hence to research an idea; counts toward your daily limit', parents=[common])
    start.add_argument('belief', nargs='+', help='the idea, in your own words')
    start.add_argument('--guidance', help='how you want it built: constraints, emphasis, what to avoid')
    start.add_argument('--must-include', action='append', default=[], metavar='MARKET_ID', help='a market that must be in the basket (repeatable)')
    start.add_argument('--exclude', action='append', default=[], metavar='MARKET_ID', help='a market that must not be in the basket (repeatable)')
    start.add_argument('--basket', choices=['perps', 'spot'], help='where to build it; leave out and Hence picks')
    start.add_argument('--wait', action='store_true', help='stay and report when it finishes (checks once a minute)')
    start.add_argument('--yes', action='store_true', help='do not ask before spending one of your daily research runs')
    status = rsub.add_parser('status', help='how a research run is going', parents=[common])
    status.add_argument('run', help='the run id `hence research start` printed')
    status.add_argument('--wait', action='store_true', help='stay and report when it finishes (checks once a minute)')
    rsub.add_parser('list', help='what is in progress and what recently finished', parents=[common])

    trade = sub.add_parser('trade', help='prepare a trade to review and sign in Hence, or with agent trading on, place one (needs hence login)',
                           parents=[common])
    xsub = trade.add_subparsers(dest='what', metavar='propose|basket|status|list|limits|place|close')
    tbasket = xsub.add_parser('basket', help="prepare buying a thesis's basket; you review and sign it in Hence", parents=[common])
    tbasket.add_argument('thesis', help='a thesis id, or its Hence link')
    tbasket.add_argument('amount', type=float, help='the money put in, in US dollars')
    tbasket.add_argument('--basket', choices=['perps', 'spot'], help="which of the thesis's baskets; leave out for its own")
    tbasket.add_argument('--leverage', type=int, help='perpetual baskets only; leave out for none')
    tbasket.add_argument('--note', help='why, in a sentence or two; shown in Hence beside the trade')
    tbasket.add_argument('--valid-hours', type=int, help='how long you have to act on it (default 24, at most 72)')
    tbasket.add_argument('--yes', action='store_true', help='do not ask before sending it to your Hence account')
    propose = xsub.add_parser('propose', help='prepare one order (a perpetual, a spot token or one side of an outcome market); you review and sign it in Hence',
                              parents=[common])
    propose.add_argument('market', help='a market id from `hence markets`: perp:BTC, perp:xyz:NVDA, spot:4663:0x..., spot:solana:<mint>, hip4:1212:0')
    propose.add_argument('side', choices=['long', 'short', 'buy'], help='long or short for a perpetual; buy for a spot token or an outcome contract')
    propose.add_argument('size', type=float, help="a perpetual: the position's value in US dollars (not the margin). A purchase: the dollars to spend")
    propose.add_argument('--leverage', type=int, help="perpetuals only; leave out to keep your own setting for the market")
    propose.add_argument('--limit', type=float, metavar='PRICE', help='perpetuals only: make it a limit order at this price')
    propose.add_argument('--note', help='why, in a sentence or two; shown in Hence beside the trade')
    propose.add_argument('--valid-hours', type=int, help='how long you have to act on it (default 24, at most 72)')
    propose.add_argument('--yes', action='store_true', help='do not ask before sending it to your Hence account')
    tstatus = xsub.add_parser('status', help='what happened to a prepared trade', parents=[common])
    tstatus.add_argument('proposal', help='the proposal id `hence trade propose` printed, or its Hence link')
    xsub.add_parser('list', help='the trades prepared from this terminal', parents=[common])
    xsub.add_parser('limits', help='whether agent trading is on for this terminal, its limits, and the orders it placed', parents=[common])
    retry = 'your own id for this order; the same id again reaches the same order, never a second one. Left out, one is made and printed'
    tplace = xsub.add_parser('place', help='place a REAL order now, with your money, within the limits you set in Hence (agent trading)', parents=[common])
    tplace.add_argument('market', help='a Hyperliquid perpetual from `hence markets`: perp:BTC, perp:xyz:NVDA')
    tplace.add_argument('side', choices=['long', 'short'])
    tplace.add_argument('size', type=float, help="the position's value in US dollars (not the margin)")
    tplace.add_argument('--leverage', type=int, help='a whole number; Hence refuses more than your limit')
    tplace.add_argument('--note', help='why, in a sentence or two; shown in Hence beside the order')
    tplace.add_argument('--id', dest='client_id', metavar='CLIENT_ID', help=retry)
    tplace.add_argument('--yes', action='store_true', help='do not ask before placing it')
    tclose = xsub.add_parser('close', help='reduce or close a perpetual position now, within your limits (agent trading)', parents=[common])
    tclose.add_argument('market', help='the perpetual: perp:BTC, perp:xyz:NVDA')
    tclose.add_argument('size', nargs='?', type=float, help='how much of the position to close, in US dollars; left out, all of it')
    tclose.add_argument('--note', help='why, in a sentence or two; shown in Hence beside the order')
    tclose.add_argument('--id', dest='client_id', metavar='CLIENT_ID', help=retry)
    tclose.add_argument('--yes', action='store_true', help='do not ask before placing it')

    own = sub.add_parser('wallet', help="this agent's own wallet: a Hyperliquid account it trades instead of yours (needs hence login)",
                         parents=[common])
    wsub = own.add_subparsers(dest='what', metavar='create|trade|send')
    wsub.add_parser('create', help='make the wallet: one Hence runs where this Hence offers them, otherwise one owned by a key on this machine',
                    parents=[common])
    wtrade = wsub.add_parser('trade', help="turn the wallet's trading on within limits you choose, or off", parents=[common])
    wtrade.add_argument('--off', action='store_true', help='turn trading off: Hence destroys the trading key')
    wtrade.add_argument('--max-order', type=float, metavar='USD', help="the largest order, as a position's value in US dollars")
    wtrade.add_argument('--daily', type=float, metavar='USD', help='the total opened in a rolling 24 hours')
    wtrade.add_argument('--leverage', type=int, default=3, help='the highest leverage (default 3)')
    wtrade.add_argument('--slippage', type=float, default=1, metavar='PCT', help='the most an order may pay past the market price, in percent (default 1)')
    wtrade.add_argument('--days', type=int, default=7, help='how many days trading stays on (default 7)')
    wtrade.add_argument('--yes', action='store_true', help='do not ask before turning it on')
    wsend = wsub.add_parser('send', help='send money from the wallet back to your own Hence wallet', parents=[common])
    wsend.add_argument('amount', help='US dollars, to the cent; for a wallet Hence runs, also "all"')
    wsend.add_argument('--to', help='where it goes: the address of one of your Hence wallets, in full (needed with --yes), or its short '
                                    'tag (0x12ab-cd34) to pick one when you have several')
    wsend.add_argument('--yes', action='store_true', help='do not ask before sending')

    call = sub.add_parser('call', help='call any tool by name', parents=[common])
    call.add_argument('tool')
    call.add_argument('--arg', action='append', default=[], metavar='KEY=VALUE', help='one argument; the value is read as JSON when it is JSON')
    call.add_argument('--args', dest='json_args', metavar='JSON', help='all arguments as one JSON object')
    return p


def _arguments(ns):
    """(tool name, arguments) for the command typed. Options left out are not sent, so the
    server's own defaults apply."""
    def some(**kw):
        # by identity, not equality: 0 == False in Python, so `--limit 0` was dropped as "not given" and the
        # server's default answered instead of its refusal. A 0 typed is a 0 sent.
        return {k: v for k, v in kw.items() if v is not None and v is not False and v != ''}
    if ns.command == 'theses':
        if ns.what == 'featured':
            return 'get_featured_theses', some(topic=ns.topic, limit=ns.limit)
        if ns.what == 'search':
            return 'search_theses', some(query=' '.join(ns.query), basket=ns.basket, sort=ns.sort, limit=ns.limit)
        raise CliError('Say `hence theses search <words>` or `hence theses featured`.')
    if ns.command == 'thesis':
        found = UUID.search(ns.id)
        if not found:
            raise CliError('"%s" is not a thesis id or a Hence thesis link.' % ns.id)
        return 'get_thesis', some(thesis_id=found.group(0).lower(), period_days=ns.days, include_related=ns.related)
    if ns.command == 'markets':
        return 'search_markets', some(query=' '.join(ns.query), kind=ns.kind, limit=ns.limit)
    if ns.command == 'asset':
        every = ['quote', 'history', 'profile', 'analysts', 'insiders', 'earnings', 'news', 'fundamentals', 'analysis']
        sections = every if ns.all else [s.strip() for s in (ns.sections or '').split(',') if s.strip()]
        return 'get_asset', some(id=ns.id, sections=sections or None)
    if ns.command == 'history':
        return 'get_price_history', some(id=ns.id, interval=ns.interval, days=ns.days)
    if ns.command == 'movers':
        return 'get_market_movers', some(rank=ns.rank, venue=ns.venue, min_volume_usd=ns.min_volume, limit=ns.limit)
    if ns.command == 'memecoins':
        return 'get_memecoins', some(rank=ns.rank, venue=ns.venue, min_volume_usd=ns.min_volume, limit=ns.limit)
    if ns.command == 'odds':
        return 'get_polymarket_odds', some(query=' '.join(ns.query), limit=ns.limit)
    if ns.command == 'calls':
        return 'get_podcast_calls', some(symbol=ns.symbol, tracked_only=ns.tracked, limit=ns.limit)
    if ns.command == 'news':
        return 'get_market_news', some(market=ns.market, limit=ns.limit)
    if ns.command == 'whoami':
        return 'get_my_account', {}
    if ns.command == 'my':
        if ns.what == 'theses':
            return 'list_my_theses', some(which=ns.which, limit=ns.limit, cursor=ns.cursor)
        if ns.what == 'thesis':
            found = UUID.search(ns.id)
            if not found:
                raise CliError('"%s" is not a thesis id or a Hence thesis link.' % ns.id)
            return 'get_my_thesis', some(thesis_id=found.group(0).lower(), period_days=ns.days)
        raise CliError('Say `hence my theses` or `hence my thesis <id>`.')
    if ns.command == 'portfolio':
        return 'get_my_portfolio', some(history_days=ns.days, include_spot=ns.spot)
    if ns.command == 'guide':
        return 'get_thesis_guide', {}
    if ns.command == 'call':
        args = {}
        if ns.json_args:
            try:
                args = json.loads(ns.json_args)
            except ValueError:
                raise CliError('--args is not valid JSON.')
            if not isinstance(args, dict):
                raise CliError('--args must be a JSON object.')
        for pair in ns.arg:
            key, eq, raw = pair.partition('=')
            if not eq or not key:
                raise CliError('--arg takes KEY=VALUE, got "%s".' % pair)
            try:
                args[key] = json.loads(raw)
            except ValueError:
                args[key] = raw
        return ns.tool, args
    raise CliError('Unknown command.')


TEMPLATE = {
    'format': 'hence-thesis/1',
    'title': 'The claim, in one line',
    'summary': 'If X, then Y.',
    'mechanism': 'How the claim becomes a price move, and why the market has not priced it.',
    'why_now': 'The dated events that will show whether it is right.',
    'counter_case': 'The strongest argument against it.',
    'invalidation': 'What would prove it wrong.',
    'horizon_days': 180,
    'topic': 'AI & compute',
    'cash_weight_pct': 20,
    'holdings': [
        {'market_id': 'perp:BTC', 'side': 'long', 'weight_pct': 80, 'role': 'core', 'reason': 'What it is, its role, and why this side.'},
    ],
    'sources': [{'title': 'What you read', 'url': 'https://example.com/the-page', 'publisher': 'Who published it', 'published_at': '2026-01-31'}],
    'checkpoints': [{'by': '2027-01-31', 'observable': 'What to look for', 'direction': 'supports'}],
}


def _read_thesis(path, stdin):
    try:
        if path == '-':
            raw = stdin.read()
        else:
            with open(path, encoding='utf-8') as f:
                raw = f.read()
    except OSError as e:
        raise CliError('"%s" could not be read (%s).' % (path, e.strerror or e.__class__.__name__))
    try:
        thesis = json.loads(raw)
    except ValueError as e:
        raise CliError('"%s" is not valid JSON (%s).' % (path, e))
    if not isinstance(thesis, dict):
        raise CliError('"%s" must hold one JSON object: the thesis.' % path)
    return thesis


def _call_signed_in(server, tool, args, store, sender):
    """Call a tool, signing in only when the server asks. A public tool never sees the
    credential; a tool that needs the account gets it, renewed once if it has expired."""
    kw = {'sender': sender} if sender else {}
    try:
        return Client(server, **kw).call(tool, args)
    except SignInNeeded as first:
        if first.missing_permission:
            raise SignInNeeded('%s Run `hence login` again to allow it.' % first, scope=first.scope, missing_permission=True)
        token = store.access_token(server) or auth.refresh(server, store, **kw)
        if not token:
            raise SignInNeeded('This needs your Hence account. Run `hence login` first.', scope=first.scope)
        try:
            return Client(server, token=token, **kw).call(tool, args)
        except SignInNeeded as second:
            if second.missing_permission:
                raise SignInNeeded('%s Run `hence login` again to allow it.' % second, scope=second.scope, missing_permission=True)
            # the stored token was refused: one renewal, then it is the person's turn
            token = auth.refresh(server, store, **kw)
            if not token:
                store.forget_tokens(server)
                raise SignInNeeded('This terminal is no longer connected to Hence. Run `hence login`.', scope=second.scope)
            return Client(server, token=token, **kw).call(tool, args)


def _dollars(v, what):
    """A typed amount as it is sent: whole dollars as a whole number. A value that is not a
    number of dollars at all (argparse reads "nan" and "inf" as floats) is refused here."""
    if v != v or v in (float('inf'), float('-inf')):
        raise CliError('%s must be a number of US dollars.' % what)
    return int(v) if v == int(v) else v


def _place(ns, server, store, sender, out, err, stdin, confirm):
    """`hence trade place` and `hence trade close`: a REAL order, placed by Hence at once with the
    person's money, within the limits they set there. The person says yes first (or typed --yes).
    The order's own id is printed BEFORE it is sent: if the answer is lost on the way back, the
    same command with that --id reaches the same order instead of placing a second one."""
    cid = ns.client_id or 'cli-' + secrets.token_urlsafe(12)
    if not CLIENT_ID.fullmatch(cid):
        raise CliError('--id is 1 to 64 letters, digits, ".", "_" or "-".')
    request = {'market_id': ns.market, 'client_order_id': cid}
    if ns.what == 'close':
        request['close'] = True
        if ns.size is not None:
            request['size_usd'] = _dollars(ns.size, 'The size')
        said = 'close %s of your %s position' % (render._exact(ns.size) if ns.size is not None else 'all', ns.market)
    else:
        request.update(side=ns.side, size_usd=_dollars(ns.size, 'The size'))
        if ns.leverage is not None:
            request['leverage'] = ns.leverage
        said = '%s %s, %s%s' % (ns.side, ns.market, render._exact(ns.size), (' at %dx' % ns.leverage) if ns.leverage is not None else '')
    if ns.note:
        request['note'] = ns.note
    if not ns.yes:
        print('Place now, for real, with your money: %s' % said, file=err)
        ask = confirm or (lambda: (stdin or sys.stdin).isatty() and input(
            'Hence places this at once on Hyperliquid, within the limits you set there. A filled order cannot be undone. Place it? [y/N] '
        ).strip().lower() in ('y', 'yes'))
        if not ask():
            raise CliError('Not placed. To place without being asked, add --yes.')
    print('Order id %s. If this does not finish, run the same command with --id %s: it reaches the same order, never a second one.' % (cid, cid),
          file=err)
    answer = _call_signed_in(server, 'place_trade', request, store, sender)
    print(render.show('place_trade', answer, as_json=ns.json), file=out)
    order = answer.get('order') if isinstance(answer.get('order'), dict) else {}
    return 0 if order.get('status') in ('filled', 'partly_filled') else 1


TRADING_ON_CHECKS = 3         # after the approvals are sent: how many times the wallet is read for "trading is on"
TRADING_ON_EVERY_S = 2
# The server's sentence when this Hence does not run wallets for agents (gateway/tools.py NOT_RUN_HERE): a fact
# about this Hence, read as one. Any other failure of the keyless read is a failure, never "not offered".
NOT_RUN_HERE = 'This Hence does not run wallets for agents yet.'
OWN_WALLET_SAID = ('Hence runs this wallet: this terminal holds no key for it and signs nothing for it. It holds only what you send to it. '
                   'Money leaves it only towards your own wallets on Hence, and you can bring it home from Hence at any time.')


def _run_by_hence(call):
    """The wallet Hence runs for this agent, as it stands (it may be "none"), or None when this Hence does not run
    wallets for agents: the server has no such tool, or the app answered the keyless read without `kind: hence`.
    A read that failed is raised, never taken for "not offered": that would make a key-file wallet in its place."""
    try:
        return call('get_own_wallet', {})
    except ToolFailed as e:
        if str(e).startswith('Unknown tool') or str(e).startswith(NOT_RUN_HERE):
            return None
        raise


def _own_wallet(ns, call, own, out, err, stdin, confirm, sleep):
    """`hence wallet ...` for a wallet Hence runs for this agent (`own`: the wallet as it stands). There is no key
    here and nothing to sign: Hence's server takes each step itself, and every step is printed as it answered it.
    A step whose answer was lost is printed as not known, never as done."""
    if ns.what == 'create':
        answer = call('create_own_wallet', {})
        print(render.show('create_own_wallet', answer, as_json=ns.json), file=out)
        if answer.get('status') == 'ready':
            print(OWN_WALLET_SAID, file=err)
        return 0 if answer.get('status') == 'ready' else 1
    if ns.what is None:
        print(render.show('get_own_wallet', own, as_json=ns.json), file=out)
        return 0
    if own.get('status') != 'ready':
        failed = own.get('problem') if isinstance(own.get('problem'), str) and own['problem'] else None
        raise CliError('This terminal has no agent wallet. `hence wallet create` makes one.' if own.get('status') == 'none' else
                       '%s Nothing was done.' % failed if failed else
                       'Hence is still making this agent\'s wallet. Run `hence wallet` again in a moment. Nothing was done.')
    if ns.what == 'trade':
        if ns.off:
            print(render.show('set_own_wallet_trading', call('set_own_wallet_trading', {'on': False}), as_json=ns.json), file=out)
            return 0
        if ns.max_order is None or ns.daily is None:
            raise CliError('Say the limits: `hence wallet trade --max-order <dollars> --daily <dollars>` '
                           '(and optionally --leverage, --slippage, --days). `--off` turns trading off.')
        limits = {'max_order_usd': _dollars(ns.max_order, 'The largest order'), 'daily_usd': _dollars(ns.daily, 'The daily total'),
                  'max_leverage': ns.leverage, 'max_slippage_pct': _dollars(ns.slippage, 'The slippage'), 'days': ns.days}
        if not ns.yes:
            print('Turn on trading for this agent\'s own wallet: up to %s an order, %s in 24 hours, %dx leverage, %g%% slippage, for %d day%s.'
                  % (render._exact(ns.max_order), render._exact(ns.daily), ns.leverage, ns.slippage, ns.days, '' if ns.days == 1 else 's'), file=err)
            ask = confirm or (lambda: (stdin or sys.stdin).isatty() and input(
                'Hence will place the orders this agent asks for from that wallet, with real money, within these limits. Turn it on? [y/N] '
            ).strip().lower() in ('y', 'yes'))
            if not ask():
                raise CliError('Not turned on. To turn it on without being asked, add --yes.')
        answer = call('set_own_wallet_trading', {'limits': limits})
        steps = [s for s in answer.get('steps') or [] if isinstance(s, dict)]
        done = answer.get('ok') is True and bool(steps) and all(s.get('status') == 'done' for s in steps)
        on = done and answer.get('trading') == 'active'
        if done and not on:
            # Every step was taken. Hence says trading is on once Hyperliquid LISTS the approvals, which can lag the
            # answer by a moment: the wallet is read a few times before saying it is not on.
            for _ in range(TRADING_ON_CHECKS):
                sleep(TRADING_ON_EVERY_S)
                try:
                    on = call('get_own_wallet', {}).get('trading') == 'active'
                except SignInNeeded:
                    raise
                except CliError:
                    on = False
                if on:
                    answer = dict(answer, trading='active', next='Done: trading is on for this wallet, within the limits given.')
                    break
        print(render.show('set_own_wallet_trading', answer, as_json=ns.json), file=out)
        if not on:
            print('hence: trading is not on for this wallet%s. `hence wallet` shows where it stands.'
                  % (' yet: Hyperliquid has not listed the approvals' if done else ''), file=err)
        return 0 if on else 1
    if ns.what == 'send':
        everything = ns.amount.strip().lower() == 'all'
        amount = None if everything else wallet.dollars(ns.amount)
        home = [t for t in own.get('home') or [] if isinstance(t, str)]
        to = ns.to.strip().lower() if ns.to else None
        if to is not None and wallet.is_address(to):
            to = wallet.tag(to)          # Hence's wallet provider decides where money may go; the tag says which of the person's
        if to is not None and not wallet.is_tag(to):
            raise CliError('--to is one of your wallets on Hence: its short tag as `hence wallet` shows it (0x12ab-cd34).')
        if to is not None and to not in home:
            raise CliError('Money from this wallet goes only to your wallets on Hence (%s), and %s is not one of them. Nothing was sent.'
                           % (', '.join(home) or 'none read', to))
        where = to or (home[0] if len(home) == 1 else None)
        if not ns.yes:
            print('Send %s from this agent\'s wallet to %s.\nHence sends money from this wallet only to your own wallets on Hence.' % (
                ('everything it can send (%s)' % render._exact(own.get('can_send_usd'))) if everything else '$%s' % amount,
                ('your wallet %s on Hence' % where) if where else 'your wallet on Hence'), file=err)
            ask = confirm or (lambda: (stdin or sys.stdin).isatty() and input(
                'A transfer cannot be undone. Send it? [y/N] ').strip().lower() in ('y', 'yes'))
            if not ask():
                raise CliError('Not sent. To send without being asked, add --yes.')
        body = {'all': True} if everything else {'amount_usd': int(amount) if amount == int(amount) else float(amount)}
        if to:
            body['to'] = to
        answer = call('send_from_own_wallet', body)
        print(render.show('send_from_own_wallet', answer, as_json=ns.json), file=out)
        steps = [s for s in answer.get('steps') or [] if isinstance(s, dict)]
        whole = answer.get('ok') is True and bool(steps) and all(s.get('status') == 'done' for s in steps)
        if not whole and steps and all(s.get('status') == 'done' for s in steps):
            # every step listed happened, and Hence still says it is not the whole of what was asked
            print('hence: only part of it was sent. `hence wallet` shows where the wallet stands.', file=err)
        return 0 if whole else 1
    raise CliError('Say `hence wallet`, `hence wallet create`, `hence wallet trade --max-order <dollars> --daily <dollars>`, '
                   '`hence wallet trade --off` or `hence wallet send <dollars>`.')


def _wallet(ns, server, store, sender, out, err, stdin, confirm, clock, keys, sleep):
    """`hence wallet ...`: this agent's own wallet. The key that owns it is made and kept on this machine
    (wallet.Keys); every request Hence builds for it is read here before the key signs it (wallet.read)."""
    import time as _time
    keys = keys or wallet.Keys(os.path.join(os.path.dirname(store.path), wallet.KEY_FILE))
    now_ms = lambda: int((clock or _time.time)() * 1000)
    call = lambda tool, args: _call_signed_in(server, tool, args, store, sender)

    def sign_and_send(public, request, said):
        """One request, already read: signed, sent, and what happened to it. `said`: what it does, for stderr."""
        print(said, file=err)
        return call('sign_agent_wallet_request', {'public_key': public, 'action_id': request['action_id'],
                                                  'signature': wallet.authorize(key, request['request'])})

    # A key-file wallet, once this terminal holds its key, is used exactly as before and Hence is not asked
    # about the other kind. Without a key, Hence is asked whether it runs a wallet for this agent: where it
    # does, that wallet is the one made and used, and no key is made here at all.
    if keys.get(server) is None:
        own = _run_by_hence(call)
        if own is not None:
            return _own_wallet(ns, call, own, out, err, stdin, confirm, sleep or _time.sleep)
    if ns.what == 'create':
        key, made = keys.make(server)
        if made:
            print('A key for this wallet was made and kept in %s.' % keys.path, file=err)
        answer = call('create_agent_wallet', {'public_key': wallet.p256.public_key(key)})
        if keys.get(server) != key:
            # Two `hence wallet create` at the same moment, and the other one's key is the one in the file. The
            # wallet just made answers to a key this terminal did not keep: it is not shown as this agent's wallet.
            raise CliError('The wallet key in %s changed while this wallet was being made (another `hence wallet create` ran at the '
                           'same moment). The wallet just made is NOT the one this terminal holds the key for: do not send money '
                           'to it. `hence wallet` shows the wallet this terminal does hold.' % keys.path)
        print(render.show('get_agent_wallet', answer, as_json=ns.json), file=out)
        if answer.get('status') == 'ready':
            # The key is the wallet's ONLY owner (the person is not one), so this is said every time, with no softening:
            # there is nobody to ask for the money once the file is gone.
            print('This wallet is owned by the key in %s and by nothing else. Keep that file, and a copy of it somewhere safe: '
                  'if it is lost or deleted, nobody can move the money in the wallet, not you and not Hence.' % keys.path, file=err)
        return 0 if answer.get('status') == 'ready' else 1
    key = keys.get(server)
    if key is None:
        if ns.what in ('trade', 'send'):
            raise CliError('This terminal has no agent wallet. `hence wallet create` makes one.')
        print(json.dumps({'status': 'none', 'address': None}) if ns.json else
              'This terminal has no agent wallet. `hence wallet create` makes one: a Hyperliquid account only this agent trades, '
              'holding only what is sent to it.', file=out)
        return 0
    public = wallet.p256.public_key(key)
    if ns.what is None:
        print(render.show('get_agent_wallet', call('get_agent_wallet', {'public_key': public}), as_json=ns.json), file=out)
        return 0
    if ns.what == 'trade':
        if ns.off:
            answer = call('set_agent_wallet_trading', {'public_key': public, 'on': False})
            print(render.show('set_agent_wallet_trading', answer, as_json=ns.json), file=out)
            return 0
        if ns.max_order is None or ns.daily is None:
            raise CliError('Say the limits: `hence wallet trade --max-order <dollars> --daily <dollars>` '
                           '(and optionally --leverage, --slippage, --days). `--off` turns trading off.')
        limits = {'max_order_usd': _dollars(ns.max_order, 'The largest order'), 'daily_usd': _dollars(ns.daily, 'The daily total'),
                  'max_leverage': ns.leverage, 'max_slippage_pct': _dollars(ns.slippage, 'The slippage'), 'days': ns.days}
        if not ns.yes:
            print('Turn on trading for this agent\'s own wallet: up to %s an order, %s in 24 hours, %dx leverage, %g%% slippage, for %d day%s.'
                  % (render._exact(ns.max_order), render._exact(ns.daily), ns.leverage, ns.slippage, ns.days, '' if ns.days == 1 else 's'), file=err)
            ask = confirm or (lambda: (stdin or sys.stdin).isatty() and input(
                'Hence will place the orders this agent asks for from that wallet, with real money, within these limits. Turn it on? [y/N] '
            ).strip().lower() in ('y', 'yes'))
            if not ask():
                raise CliError('Not turned on. To turn it on without being asked, add --yes.')
        answer = call('set_agent_wallet_trading', {'public_key': public, 'limits': limits})
        requests = [r for r in answer.get('requests') or [] if isinstance(r, dict)]
        if answer.get('ok') is not True or not requests:
            print(render.show('set_agent_wallet_trading', answer, as_json=ns.json), file=out)
            return 1
        # every request is read before ANY is signed: an approval is never given beside one this command would refuse
        kinds = [r.get('kind') for r in requests]
        if kinds not in (['approve_key'], ['approve_key', 'approve_fee']):
            raise wallet.NotSigned('Hence asked this wallet\'s key for something other than approving its trading key and its fee. '
                                   'Nothing was signed and nothing was sent.')
        read = [wallet.read(r['kind'], r.get('request'), now_ms()) for r in requests]
        last = None
        for request, said in zip(requests, read):
            # which key and which receiver is Hence's to say; they are printed so the record of what was approved is here
            last = sign_and_send(public, request,
                                 'Approving Hence\'s trading key %s for this wallet (it places orders; it cannot send or withdraw).' % said['agent_address']
                                 if said['kind'] == 'approve_key' else
                                 'Approving Hence\'s fee of up to %s on this wallet\'s orders (paid to %s).' % (said['rate'], said['builder']))
            if last.get('status') != 'done':
                break
        done = isinstance(last, dict) and last.get('status') == 'done'
        on = done and last.get('trading') == 'active'
        if done and not on:
            # Both approvals were taken. Hence turns trading on when Hyperliquid LISTS them, which can lag the answer by
            # a moment: the wallet is read a few times (each read asks the venue again) before saying it is not on.
            for _ in range(TRADING_ON_CHECKS):
                (sleep or _time.sleep)(TRADING_ON_EVERY_S)
                try:
                    on = call('get_agent_wallet', {'public_key': public}).get('trading') == 'active'
                except SignInNeeded:
                    raise
                except CliError:
                    on = False
                if on:
                    last = dict(last, trading='active')
                    break
        print(render.show('sign_agent_wallet_request', last, as_json=ns.json), file=out)
        if not on:
            print('hence: trading is not on for this wallet%s. `hence wallet` shows where it stands.'
                  % (' yet: Hyperliquid has not listed the approvals' if done else ''), file=err)
        return 0 if on else 1
    if ns.what == 'send':
        amount = wallet.dollars(ns.amount)
        to = ns.to.strip().lower() if ns.to else None
        if to is not None and not (wallet.is_address(to) or wallet.is_tag(to)):
            raise CliError('--to is one of your Hence wallets: its address in full (0x and 40 characters), or its short tag (0x12ab-cd34).')
        if ns.yes and not wallet.is_address(to):
            # Hence says which wallet is the person's, and this command cannot check that. With nobody to show the
            # address to, it signs a send only for an address its caller gave in full.
            raise CliError('Nothing was sent. To send without being asked, give the destination in full: `--to <address> --yes`. '
                           '`hence wallet send %s` without --yes shows the address Hence would send to; check it is your person\'s '
                           'before using it.' % ns.amount)
        answer = call('send_from_agent_wallet', dict({'public_key': public, 'amount_usd': int(amount) if amount == int(amount) else float(amount)},
                                                     **({'to': to} if to else {})))
        requests = [r for r in answer.get('requests') or [] if isinstance(r, dict)]
        if answer.get('ok') is not True or len(requests) != 1 or requests[0].get('kind') != 'send':
            if answer.get('ok') is True:
                raise wallet.NotSigned('Hence asked this wallet\'s key for something other than the one transfer asked for. '
                                       'Nothing was signed and nothing was sent.')
            print(render.show('send_from_agent_wallet', answer, as_json=ns.json), file=out)
            return 1
        said = wallet.read('send', requests[0].get('request'), now_ms(), amount=amount, to=to)
        where = said['destination']                # in full, always: eight characters of an address can be matched by another
        if not ns.yes:
            print('Send $%s from this agent\'s wallet to %s.\nHence names that address as your wallet on Hence. This command cannot '
                  'check whose it is: read it before you answer.' % (said['amount'], where), file=err)
            ask = confirm or (lambda: (stdin or sys.stdin).isatty() and input(
                'A transfer cannot be undone. Send it? [y/N] ').strip().lower() in ('y', 'yes'))
            if not ask():
                raise CliError('Not sent. To send without being asked, once that address is known to be your person\'s: '
                               '`hence wallet send %s --to %s --yes`.' % (said['amount'], where))
        result = sign_and_send(public, requests[0], 'Sending $%s to %s.' % (said['amount'], where))
        print(render.show('sign_agent_wallet_request', result, as_json=ns.json), file=out)
        return 0 if result.get('status') == 'done' else 1
    raise CliError('Say `hence wallet`, `hence wallet create`, `hence wallet trade --max-order <dollars> --daily <dollars>`, '
                   '`hence wallet trade --off` or `hence wallet send <dollars>`.')


WAIT_EVERY_S = 60
WAIT_LIMIT_S = 60 * 60          # research takes 20 to 40 minutes; past an hour, stop watching and say so


def _follow(server, run_id, store, sender, err, sleep, clock):
    """Watch a run until Hence says it finished, printing what it is doing when that changes.
    A failed check does not end the watch: the run is still going whether or not we can see it."""
    started, last = clock(), None
    while True:
        try:
            run = _call_signed_in(server, 'get_thesis_research', {'run_id': run_id}, store, sender)
        except SignInNeeded:
            raise
        except CliError as e:
            run = None
            print('hence: could not check just now (%s). Still watching.' % e, file=err)
        if run and run.get('finished') is True:
            return run
        now = (run or {}).get('now') or (run or {}).get('status')
        if now and now != last:
            print('  %s' % now, file=err)
            last = now
        if clock() - started > WAIT_LIMIT_S:
            raise CliError('Still running after an hour. It carries on without this terminal: check later with `hence research status %s`.' % run_id)
        sleep(WAIT_EVERY_S)


def _link_lines(link):
    """A sign-in link, in words for the person who has to open it."""
    minutes = max(1, link['expires_in'] // 60)
    # a new link made because the earlier one stopped waiting: said first, or the person keeps trying the dead code
    fresh = ['The earlier sign-in link is no longer waiting. This is a new one, with a new code.'] if link.get('earlier_ended') else []
    return fresh + ['Open this link on any device and sign in to Hence:', '  ' + link['url'],
            ('Hence will show the code %s. Press Allow only if it matches.' if link['code'] in link['url']
             else 'Enter the code %s when Hence asks for it, and press Allow only if Hence shows the same one.') % link['code'],
            'The link works for %d more minute%s.' % (minutes, '' if minutes == 1 else 's')]


def run(argv, out=None, err=None, store=None, sender=None, open_browser=None, stdin=None, confirm=None, sleep=None, clock=None, keys=None):
    """The command, with its edges injectable for tests. Returns the exit code."""
    out, err = out or sys.stdout, err or sys.stderr
    parser = _parser()
    try:
        ns = parser.parse_args(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 2
    if not ns.command:
        parser.print_help(out)
        return 0
    ns.json, ns.server = getattr(ns, 'json', False), getattr(ns, 'server', None)
    store = store or Store()
    kw = {'sender': sender} if sender else {}
    try:
        server = check_server(ns.server or os.environ.get('HENCE_MCP_URL') or DEFAULT_SERVER)
        if ns.command == 'login':
            connected = 'Connected.%s Disconnect any time with `hence logout`, or in Hence under Settings.'
            if ns.no_wait and not ns.link:
                raise CliError('--no-wait goes with --link.')
            if ns.link:
                import time as _time
                timing = {'clock': clock or _time.time}
                link = auth.start_link(server, store, **kw, **timing)
                scope = None
                # a link made a moment ago has no answer yet; one from an earlier run may: look once before showing it again
                if link['resumed'] or not ns.no_wait:
                    if not ns.no_wait:
                        for line in _link_lines(link) + ['Waiting for your answer here.']:
                            print(line, file=err)
                    scope = auth.finish_link(server, store, sleep=sleep or _time.sleep, wait=not ns.no_wait, **kw, **timing)
                if scope is None:
                    # `new`: this run made the link (false: the one already waiting). `earlier_link_ended`: it replaced one
                    # that stopped waiting, so a code the person was given before is dead. Exit 0 either way: the command did
                    # what it was asked; `status` says whether anything is connected.
                    waiting = {'status': 'waiting', 'url': link['url'], 'code': link['code'], 'expires_in': link['expires_in'],
                               'new': not link['resumed'], 'earlier_link_ended': link['earlier_ended']}
                    print(json.dumps(waiting) if ns.json else '\n'.join(
                        _link_lines(link) + ['When it is allowed, run `hence login --link` to finish. Nothing is connected until then.']), file=out)
                    return 0
                print(json.dumps({'status': 'connected', 'scope': scope}) if ns.json else connected % (' This terminal may: %s.' % scope if scope else ''), file=out)
                return 0
            extra = {'open_browser': open_browser} if open_browser else {}
            scope = auth.login(server, store, say=lambda line: print(line, file=err), **kw, **extra)
            print(connected % (' This terminal may: %s.' % scope if scope else ''), file=out)
            return 0
        if ns.command == 'logout':
            had = bool(store.get(server).get('access_token') or store.get(server).get('refresh_token'))
            confirmed = auth.logout(server, store, **kw)
            if not had:
                print('This terminal was not connected.', file=out)
            elif confirmed:
                print('Disconnected. Hence has closed the connection.', file=out)
            else:
                print('The sign-in was removed from this terminal, but Hence did not confirm. To be sure, disconnect it in Hence under Settings.', file=out)
            return 0
        if ns.command == 'tools':
            found = Client(server, **kw).tools()
            print(json.dumps(found, indent=2, ensure_ascii=False) if ns.json else render.tools(found), file=out)
            return 0
        if ns.command == 'research':
            import time as _time
            sleep, clock = sleep or _time.sleep, clock or _time.time
            if ns.what == 'list':
                print(render.show('get_thesis_research', _call_signed_in(server, 'get_thesis_research', {}, store, sender), as_json=ns.json), file=out)
                return 0
            if ns.what == 'status':
                found = UUID.search(ns.run)
                if not found:
                    raise CliError('"%s" is not a research run id.' % ns.run)
                run_id = found.group(0).lower()
                state = _follow(server, run_id, store, sender, err, sleep, clock) if ns.wait else \
                    _call_signed_in(server, 'get_thesis_research', {'run_id': run_id}, store, sender)
                print(render.show('get_thesis_research', state, as_json=ns.json), file=out)
                return 0
            if ns.what != 'start':
                raise CliError('Say `hence research start "<idea>"`, `hence research status <run>` or `hence research list`.')
            request = {k: v for k, v in (('belief', ' '.join(ns.belief)), ('guidance', ns.guidance), ('must_include', ns.must_include),
                                         ('exclude', ns.exclude), ('basket', ns.basket)) if v}
            if not ns.yes:
                # a run spends one of the person's daily research runs: they say yes first
                print('Hence will research: %s' % request['belief'], file=err)
                ask = confirm or (lambda: (stdin or sys.stdin).isatty() and input(
                    'This takes 20 to 40 minutes and uses one of your daily research runs. Start it? [y/N] ').strip().lower() in ('y', 'yes'))
                if not ask():
                    raise CliError('Not started. To start without being asked, add --yes.')
            started = _call_signed_in(server, 'start_thesis_research', request, store, sender)
            if started.get('started') is not True:
                print(render.show('start_thesis_research', started, as_json=ns.json), file=out)
                return 1
            if not ns.wait:
                print(render.show('start_thesis_research', started, as_json=ns.json), file=out)
                return 0
            print(render.show('start_thesis_research', started), file=err)
            state = _follow(server, started['run']['run_id'], store, sender, err, sleep, clock)
            print(render.show('get_thesis_research', state, as_json=ns.json), file=out)
            return 0 if state.get('thesis_id') else 1
        if ns.command == 'wallet':
            return _wallet(ns, server, store, sender, out, err, stdin, confirm, clock, keys, sleep)
        if ns.command == 'trade':
            if ns.what == 'limits':
                print(render.show('get_trading_status', _call_signed_in(server, 'get_trading_status', {}, store, sender), as_json=ns.json), file=out)
                return 0
            if ns.what in ('place', 'close'):
                return _place(ns, server, store, sender, out, err, stdin, confirm)
            if ns.what == 'list':
                print(render.show('get_trade_proposals', _call_signed_in(server, 'get_trade_proposals', {}, store, sender), as_json=ns.json), file=out)
                return 0
            if ns.what == 'status':
                found = PROPOSAL.search(ns.proposal)
                if not found:
                    raise CliError('"%s" is not a proposal id or a Hence proposal link.' % ns.proposal)
                state = _call_signed_in(server, 'get_trade_proposals', {'proposal_id': found.group(0)}, store, sender)
                print(render.show('get_trade_proposals', state, as_json=ns.json), file=out)
                return 0
            if ns.what == 'basket':
                found = UUID.search(ns.thesis)
                if not found:
                    raise CliError('"%s" is not a thesis id or a Hence thesis link.' % ns.thesis)
                request = {'thesis_id': found.group(0).lower(), 'amount_usd': int(ns.amount) if ns.amount == int(ns.amount) else ns.amount}
                for key, value in (('basket', ns.basket), ('leverage', ns.leverage), ('note', ns.note), ('valid_for_hours', ns.valid_hours)):
                    if value not in (None, ''):
                        request[key] = value
                if not ns.yes:
                    print('Prepare for review in Hence: buy the basket of thesis %s with $%s%s' % (
                        request['thesis_id'], ('%g' % ns.amount), (' at %dx' % ns.leverage) if ns.leverage is not None else ''), file=err)
                    ask = confirm or (lambda: (stdin or sys.stdin).isatty() and input(
                        'This buys nothing: it waits in Hence for you to review and sign. Send it? [y/N] ').strip().lower() in ('y', 'yes'))
                    if not ask():
                        raise CliError('Not sent. To send without being asked, add --yes.')
                answer = _call_signed_in(server, 'propose_basket', request, store, sender)
                print(render.show('propose_basket', answer, as_json=ns.json), file=out)
                return 0 if answer.get('proposed') is True else 1
            if ns.what != 'propose':
                raise CliError('Say `hence trade propose <market> <long|short> <size>`, `hence trade basket <thesis> <amount>`, '
                               '`hence trade status <proposal>`, `hence trade list`, `hence trade limits`, '
                               '`hence trade place <market> <long|short> <size>` or `hence trade close <market> [<size>]`.')
            # "buy" is this terminal's word for a purchase; the server's word for the same thing is "long". What a
            # purchase cannot have (a short, a leverage, a limit) is sent as typed and refused by the server by name.
            purchase = ns.side == 'buy'
            request = {'market_id': ns.market, 'side': 'long' if purchase else ns.side, 'size_usd': int(ns.size) if ns.size == int(ns.size) else ns.size}
            if ns.leverage is not None:
                request['leverage'] = ns.leverage
            if ns.limit is not None:
                request.update(order_type='limit', limit_price=ns.limit)
            if ns.note:
                request['note'] = ns.note
            if ns.valid_hours is not None:
                request['valid_for_hours'] = ns.valid_hours
            if not ns.yes:
                # it lands in the person's Hence account: they say yes first. Nothing is placed either way.
                print('Prepare for review in Hence: %s %s, $%s%s%s' % (
                    ns.side, ns.market, ('%g' % ns.size), (' at %dx' % ns.leverage) if ns.leverage is not None else '',
                    (', limit %g' % ns.limit) if ns.limit is not None else '' if purchase else ', market order'), file=err)
                ask = confirm or (lambda: (stdin or sys.stdin).isatty() and input(
                    'This places nothing: it waits in Hence for you to review and sign. Send it? [y/N] ').strip().lower() in ('y', 'yes'))
                if not ask():
                    raise CliError('Not sent. To send without being asked, add --yes.')
            answer = _call_signed_in(server, 'propose_trade', request, store, sender)
            print(render.show('propose_trade', answer, as_json=ns.json), file=out)
            return 0 if answer.get('proposed') is True else 1
        if ns.command == 'draft':
            if ns.what == 'new':
                print(json.dumps(TEMPLATE, indent=2), file=out)
                return 0
            if ns.what not in ('check', 'save'):
                raise CliError('Say `hence draft new`, `hence draft check <file>` or `hence draft save <file>`.')
            thesis = _read_thesis(ns.file, stdin or sys.stdin)
            verdict = _call_signed_in(server, 'check_thesis', {'thesis': thesis}, store, sender)
            if ns.what == 'check' or verdict.get('ok') is not True:
                print(render.show('check_thesis', verdict, as_json=ns.json), file=out)
                return 0 if verdict.get('ok') is True else 1         # a thesis with problems is a failed check
            if not getattr(ns, 'yes', False):
                # the person sees exactly what will be saved, and says yes, before anything is
                print(render.show('check_thesis', verdict), file=err)
                ask = confirm or (lambda: (stdin or sys.stdin).isatty() and input('Save this as a private draft in your Hence library? [y/N] ').strip().lower() in ('y', 'yes'))
                if not ask():
                    raise CliError('Not saved. To save without being asked, add --yes.')
            saved = _call_signed_in(server, 'save_thesis_draft', {'thesis': thesis}, store, sender)
            print(render.show('save_thesis_draft', saved, as_json=ns.json), file=out)
            return 0 if saved.get('saved') is True else 1
        tool, args = _arguments(ns)
        try:
            value = _call_signed_in(server, tool, args, store, sender)
        except ToolFailed as e:
            if ns.command == 'whoami' and 'Unknown tool' in str(e):
                raise auth.SignInUnavailable('This Hence server is not accepting sign-ins yet. Tools that do not need an account still work.')
            raise
        print(render.show(tool, value, as_json=ns.json), file=out)
        return 0
    except ToolFailed as e:
        if ns.command == 'trade' and getattr(ns, 'what', None) in ('limits', 'place', 'close') and str(e).startswith('Unknown tool'):
            # The server does not offer agent trading at all (its own switch is off). Its raw "Unknown tool:
            # place_trade" told the person nothing they could act on. A tool the server does not have was never
            # run, so "nothing was placed" is a fact here, not a guess.
            e = CliError('This Hence server does not offer agent trading yet.' + ('' if ns.what == 'limits' else ' Nothing was placed.'))
        if ns.command == 'wallet' and str(e).startswith('Unknown tool'):
            # the same for agent wallets: a tool the server does not have was never run
            e = CliError('This Hence server does not offer agent wallets yet. Nothing was done.')
        print('hence: %s' % e, file=err)
        return e.exit_code
    except CliError as e:
        print('hence: %s' % e, file=err)
        return e.exit_code
    except KeyboardInterrupt:
        print('hence: stopped.', file=err)
        return 130


def main():
    sys.exit(run(sys.argv[1:]))


if __name__ == '__main__':
    main()
