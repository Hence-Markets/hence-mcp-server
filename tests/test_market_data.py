"""Market data for an agent that does its own thinking: get_price_history and get_market_movers,
`hence history` and `hence movers`.

What these pin:
  * a price history is asked for in one form from a fixed table of intervals and windows, and
    anything else is refused before the app is read;
  * the candles leave by allowlist, and one row that does not read as a candle refuses the
    whole answer; the range and the change are worked out from the rows that are passed on;
  * "not found" is told apart by the app's own answer: a market Hence does not list, and a
    Hence that does not serve the read, are two different sentences;
  * an answer to a different question than the one asked is refused;
  * a ranking never ranks a figure that was not read as if it were zero, says what it left
    out, and says when a venue was missing from what it ranked;
  * a market list that could not be read is an error, never "nothing is moving".
"""
import io
import json
import unittest

from gateway import shape, tools
from gateway.upstream import Expired, NotFound, Unavailable, Upstream
from hence_cli import main, render

from .support import StubUpstream, fixture, standard_routes

HISTORY = '/api/research/history'
SCREENER = '/api/screener/hl'
BASE = 'https://app.hence.markets'


def candles(n=30, interval='1d'):
    if interval == '1d':
        return [['2026-11-%02d' % (i + 1), 100.0 + i, 102.0 + i, 99.0 + i, 101.0 + i, 1234.5] for i in range(n)]
    return [['2026-12-%02dT%02d:00Z' % (1 + i // 24, i % 24), 100.0 + i, 102.0 + i, 99.0 + i, 101.0 + i, 1234.5] for i in range(n)]


def answer(**over):
    rows = over.pop('candles', None) or candles()
    a = {'asset': {'id': 'NVDA', 'symbol': 'NVDA', 'market_id': 'perp:xyz:NVDA', 'venue': 'trade.xyz perp (equity/commodity/index/FX)',
                   'internal_note': 'must not leave'},
         'interval': '1d', 'days_asked': 90, 'from': rows[0][0], 'to': rows[-1][0], 'count': len(rows),
         'columns': ['time', 'open', 'high', 'low', 'close', 'volume'], 'candles': rows,
         'change_pct': 999.0, 'high': 1.0, 'low': 1.0,                          # wrong on purpose: the summary is worked out from the rows
         'last_candle': 'still forming', 'covers_days_asked': True,
         'source': 'venue candles', 'times': 'UTC, the start of each candle', 'volume_unit': 'units of the asset, not dollars',
         'debug': {'venue_reads': 1}}
    a.update(over)
    return a


def echo(q):
    """The app answering the question it was asked."""
    return answer(interval=q['interval'], days_asked=int(q['days']), candles=candles(30, q['interval']))


def history(routes=None, **args):
    up = StubUpstream(dict({HISTORY: echo}, **(routes or {})))
    return tools.get_price_history(dict({'id': 'NVDA'}, **args), up), up


class PriceHistory(unittest.TestCase):
    def test_one_read_in_one_form(self):
        _, up = history(interval='1h')
        self.assertEqual(up.calls[0][1], {'id': 'NVDA', 'interval': '1h', 'days': '7'})
        _, up = history(id='perp:BTC', interval='4h', days=90)
        self.assertEqual(up.calls[0][1], {'id': 'perp:BTC', 'interval': '4h', 'days': '90'})
        got, up = history()
        self.assertEqual(up.calls, [(HISTORY, {'id': 'NVDA', 'interval': '1d', 'days': '90'})])     # every part sent, defaults included
        self.assertEqual(got['asset'], {'id': 'NVDA', 'symbol': 'NVDA', 'market_id': 'perp:xyz:NVDA',
                                        'venue': 'trade.xyz perp (equity/commodity/index/FX)', 'url': BASE + '/m/xyz/xyz%3ANVDA'})
        self.assertEqual((got['interval'], got['days_asked'], got['count'], got['from'], got['to']), ('1d', 90, 30, '2026-11-01', '2026-11-30'))
        self.assertEqual(got['candles'][0], ['2026-11-01', 100.0, 102.0, 99.0, 101.0, 1234.5])
        self.assertEqual((got['last_candle'], got['covers_days_asked']), ('still forming', True))
        for hidden in ('debug', 'times'):
            self.assertNotIn(hidden, got)
        self.assertNotIn('must not leave', json.dumps(got))
        for said in ('still trading', 'NOT the current price', 'do not span the window asked for', 'nothing was filled in', 'null volume was not given'):
            self.assertIn(said, got['how_to_read'], said)

    def test_the_summary_is_worked_out_from_the_rows_passed_on(self):
        got, _ = history()
        self.assertEqual(got['change_pct'], round((130.0 - 100.0) / 100.0 * 100, 2))                 # first open to last price
        self.assertEqual((got['high'], got['low']), (131.0, 99.0))

    def test_a_bad_request_reads_nothing(self):
        for args in ({'id': ''}, {'id': 'spot:4663:0xabc'}, {'id': 'hip4:1212:0'}, {'id': 'NVDA&days=9999'}, {'id': 7}, {'interval': '1m'},
                     {'interval': '1h', 'days': 365}, {'interval': '1h', 'days': 90}, {'days': 8}, {'days': True}, {'days': '90'}, {'days': 90.0},
                     {'from': '2020-01-01'}, {'limit': 5000}):
            up = StubUpstream({})
            with self.assertRaises(tools.ToolError, msg=args):
                tools.get_price_history(dict({'id': 'NVDA'}, **args), up)
            self.assertEqual(up.calls, [], args)

    def test_the_schema_offers_only_what_the_app_serves(self):
        props = tools.GET_PRICE_HISTORY['properties']
        self.assertEqual(props['interval']['enum'], ['1h', '4h', '1d'])
        self.assertEqual(props['days']['enum'], [7, 30, 90, 365])
        for interval, windows in shape.CANDLE_WINDOWS.items():
            self.assertIn(shape.CANDLE_DEFAULT_DAYS[interval], windows)
            for days in windows:
                self.assertLessEqual(days * 24 // {'1h': 1, '4h': 4, '1d': 24}[interval], shape.CANDLE_MAX)

    def test_one_row_that_is_not_a_candle_refuses_the_whole_answer(self):
        good = candles()
        broken = [
            answer(columns=['time', 'close']), answer(candles=[r[:5] for r in good]), answer(candles=[good[1], good[0]] + good[2:]),
            answer(candles=[good[0], good[0]] + good[2:]),                                           # the same time twice
            answer(candles=[[good[0][0], -1.0, 102.0, 99.0, 101.0, 1.0]] + good[1:]),
            answer(candles=[[good[0][0], 100.0, 98.0, 99.0, 101.0, 1.0]] + good[1:]),                # a high under its low
            answer(candles=[[good[0][0], 100.0, 102.0, 99.0, '101', 1.0]] + good[1:]),
            answer(candles=[[good[0][0], 100.0, 102.0, 99.0, 101.0, -5.0]] + good[1:]),
            answer(candles=[['2026-11-01T00:00Z'] + good[0][1:]] + good[1:]),                        # an hourly time in a daily answer
            answer(candles=[['<script>'] + good[0][1:]] + good[1:]),
            dict(answer(), candles=[]), answer(candles=candles(28) * 30), answer(interval='1m'), answer(days_asked=91), answer(days_asked=True),
            answer(interval='4h'), answer(days_asked=30), answer(days_asked=90.0), answer(days_asked='90'),      # an answer to another question
            answer(asset={'symbol': 'NVDA', 'market_id': 'spot:4663:0xabc'}), answer(asset=None), {'error': 'nope'}, [], None,
        ]
        for data in broken:
            with self.assertRaises(tools.ToolError) as e:
                history({HISTORY: data})
            self.assertIn('could not be read', str(e.exception))

    def test_what_the_app_did_not_say_is_unknown(self):
        got, _ = history({HISTORY: answer(last_candle='maybe', covers_days_asked='yes')})
        self.assertEqual((got['last_candle'], got['covers_days_asked']), (None, None))               # never assumed closed, or complete
        got, _ = history({HISTORY: answer(covers_days_asked=False, candles=candles(19), last_candle='not recent')})
        self.assertEqual((got['covers_days_asked'], got['count'], got['days_asked'], got['last_candle']), (False, 19, 90, 'not recent'))
        rows = candles()
        rows[3][5] = None
        got, _ = history({HISTORY: answer(candles=rows)})
        self.assertIsNone(got['candles'][3][5])                                                      # a volume not given stays null, never 0

    def test_hourly_candles(self):
        got, _ = history({HISTORY: answer(interval='1h', days_asked=7, candles=candles(48, '1h'))}, interval='1h')
        self.assertEqual((got['from'], got['to'], got['count']), ('2026-12-01T00:00Z', '2026-12-02T23:00Z', 48))

    def test_not_found_is_told_apart_by_what_the_app_said(self):
        # the app judged it on the markets it had just read; nothing here second-guesses it from another list
        with self.assertRaises(tools.ToolError) as e:                                                # a market Hence does not list
            _, up = history({HISTORY: NotFound(HISTORY, {'error': 'Hence does not list that perpetual.', 'listed': False})}, id='BTC.US')
        self.assertIn('lists no perpetual for "BTC.US"', str(e.exception))
        self.assertIn('search_markets', str(e.exception))
        for said in (None, {}, {'listed': 'false'}, {'listed': None}, {'error': 'not found'}):         # a bare 404: the read is not served
            with self.assertRaises(tools.ToolError) as e:
                history({HISTORY: NotFound(HISTORY, said)}, id='perp:BTC')
            self.assertIn('does not serve price history', str(e.exception), said)

    def test_the_app_s_own_not_found_answer_reaches_the_tool(self):
        def app(status, body):
            return Upstream(base='http://app.test', fetch=lambda url, timeout: (status, body))
        with self.assertRaises(NotFound) as e:
            app(404, b'{"error": "Hence does not list that perpetual.", "listed": false}').get_json(HISTORY, {'id': 'perp:xyz:ZZZZ'})
        self.assertEqual(e.exception.said, {'error': 'Hence does not list that perpetual.', 'listed': False})
        for body in (b'<html>Not Found</html>', b'', b'[1]', b'"listed"', b'\xff\xfe'):
            with self.assertRaises(NotFound) as e:
                app(404, body).get_json(HISTORY, {'id': 'x'})
            self.assertIsNone(e.exception.said, body)
        self.assertIsNone(NotFound('x').said)                                                        # every other caller raises and reads it as before

    def test_a_failed_read_is_an_error_never_an_empty_history(self):
        with self.assertRaises(tools.ToolError) as e:
            history({HISTORY: Unavailable('Hence answered 503', 503)})
        self.assertIn('was not read', str(e.exception))
        with self.assertRaises(tools.ToolError) as e:
            history({HISTORY: Unavailable('Hence answered 400', 400)})
        self.assertIn('does not serve 1d candles over 90 days', str(e.exception))
        with self.assertRaises(tools.ToolError) as e:
            history({HISTORY: Expired(HISTORY)})
        self.assertIn('was not read', str(e.exception))

    def test_it_is_a_public_read(self):
        tool = next(t for t in tools.TOOLS if t['name'] == 'get_price_history')
        self.assertNotIn('scope', tool)
        self.assertIs(tool['annotations']['readOnlyHint'], True)
        for said in ('open, high, low, close and volume', '1h, 4h or 1d', 'still trading', 'never an empty history'):
            self.assertIn(said, tool['description'], said)


def movers(rows=None, incomplete=None, **args):
    data = fixture('screener_hl')
    if rows is not None:
        data['rows'] = rows
    if incomplete is not None:
        data['incomplete'] = incomplete
    return tools.get_market_movers(args, StubUpstream({SCREENER: data}))


def ids(out):
    return [m['market_id'] for m in out['markets']]


class Movers(unittest.TestCase):
    # the fixture: BTC -6.42%, ETH -5.52%, xyz:NVDA +2.01%, io:NVDA +2.02%, io:OAI +0.02% (the least volume, $1.8M)
    def test_each_ranking(self):
        self.assertEqual(ids(movers()), ['perp:io:NVDA', 'perp:xyz:NVDA', 'perp:io:OAI'])           # gainers: only what rose
        self.assertEqual(ids(movers(rank='losers')), ['perp:BTC', 'perp:ETH'])                      # only what fell
        self.assertEqual(ids(movers(rank='volume')), ['perp:BTC', 'perp:xyz:NVDA', 'perp:ETH', 'perp:io:NVDA', 'perp:io:OAI'])
        self.assertEqual(ids(movers(rank='open_interest'))[:2], ['perp:BTC', 'perp:ETH'])
        self.assertEqual(ids(movers(rank='funding_high')), ['perp:io:OAI', 'perp:io:NVDA', 'perp:xyz:NVDA', 'perp:BTC'])
        self.assertEqual(ids(movers(rank='funding_low')), ['perp:ETH'])                             # only where shorts pay
        out = movers(rank='losers', limit=1)
        self.assertEqual((ids(out), out['ranked']), (['perp:BTC'], 2))                              # how many were ranked, not how many are shown
        self.assertEqual(out['ranked_by'], '24h change, largest fall first')
        self.assertEqual(out['markets'][0]['url'], BASE + '/m/hl/BTC')
        self.assertEqual(sorted(out['markets'][0]), ['asset_class', 'change_24h_pct', 'funding_apr_pct', 'kind', 'market_id', 'name', 'open_interest_usd',
                                                     'price', 'symbol', 'url', 'venue', 'volume_24h_usd'])

    def test_venue(self):
        self.assertEqual(ids(movers(rank='volume', venue='hyperliquid')), ['perp:BTC', 'perp:ETH'])
        self.assertEqual(ids(movers(rank='volume', venue='builder_venues')), ['perp:xyz:NVDA', 'perp:io:NVDA', 'perp:io:OAI'])

    def test_what_is_left_out_is_counted_never_ranked_as_zero(self):
        out = movers(rank='volume', min_volume_usd=50000000)
        self.assertEqual((ids(out), out['left_out']), (['perp:BTC', 'perp:xyz:NVDA', 'perp:ETH'], {'below_min_volume': 2, 'no_figure': 0}))
        rows = fixture('screener_hl')['rows']
        del rows['ETH']['chg']                               # no price a day earlier: no change to rank
        rows['BTC']['vol'] = 0                               # the app writes a volume it did not read as 0
        rows['io:OAI']['secret'] = 'must not leave'
        rows['junk'] = 'not a row'
        rows['XRP'] = {'chg': -50.0, 'vol': 9e9}             # no price: not a market
        rows['hyna:DOGE'] = {'px': 1.0, 'chg': -90.0, 'fundingApr': 900.0, 'oi': 9e9, 'vol': 9e9}   # a venue Hence does not trade on
        out = movers(rows=rows, rank='losers', min_volume_usd=0)
        self.assertEqual((ids(out), out['ranked'], out['left_out']), ([], 0, {'below_min_volume': 0, 'no_figure': 2}))
        # true of the markets that were compared, and it says which were not: BTC's volume and ETH's change were not read
        self.assertEqual(out['note'], 'No market that met the volume floor fell over the last 24 hours. '
                                      '2 more had no figure to rank by and are not covered by that.')
        self.assertNotIn('must not leave', json.dumps(movers(rows=rows, rank='funding_high')))
        self.assertNotIn('hyna', json.dumps(movers(rows=rows, rank='funding_high')))
        rows['ETH']['oi'] = 0
        self.assertNotIn('perp:ETH', ids(movers(rows=rows, rank='open_interest')))                  # a 0 open interest was not read

    def test_a_market_list_that_was_not_read_is_never_nothing_is_moving(self):
        unreadable = {'rows': {'BTC': {'chg': 1.0, 'vol': 5e9}, 'ETH': 'row', 'hyna:DOGE': {'px': 1.0, 'chg': 9.0, 'vol': 9e9}}}   # rows, and not one a market
        for broken in (Unavailable('Hence answered 502', 502), NotFound(SCREENER), {'rows': {}}, {'rows': []}, {'error': 'no data'}, [], unreadable):
            with self.assertRaises(tools.ToolError, msg=broken) as e:
                tools.get_market_movers({}, StubUpstream({SCREENER: broken}))
            self.assertIn('Nothing was ranked', str(e.exception))

    def test_a_missing_venue_is_said(self):
        self.assertNotIn('incomplete', movers())
        self.assertNotIn('incomplete', movers(incomplete=False))
        out = movers(incomplete=True)
        self.assertIn('did not answer', out['incomplete'])
        self.assertIn('ranking is of the venues that answered', out['incomplete'])
        # the search says it too: a market on the venue that was down must not read as "not listed"
        routes = dict(standard_routes(), **{SCREENER: dict(fixture('screener_hl'), incomplete=True)})
        found = tools.search_markets({'query': 'zzzz', 'kind': 'perp'}, StubUpstream(routes))
        self.assertIn('may still be listed', found['incomplete'])
        self.assertNotIn('incomplete', tools.search_markets({'query': 'btc', 'kind': 'perp'}, StubUpstream(standard_routes())))

    def test_arguments(self):
        for args in ({'rank': 'best'}, {'venue': 'nasdaq'}, {'limit': 0}, {'limit': 26}, {'min_volume_usd': -1}, {'min_volume_usd': 1.5}, {'world': 'crypto'}):
            up = StubUpstream({})
            with self.assertRaises(tools.ToolError, msg=args):
                tools.get_market_movers(args, up)
            self.assertEqual(up.calls, [])
        out = movers()
        self.assertEqual((out['rank'], out['venue'], out['min_volume_usd']), ('gainers', 'all', 1000000))
        self.assertIn('Spot tokens and outcome markets are not ranked here', out['coverage'])
        tool = next(t for t in tools.TOOLS if t['name'] == 'get_market_movers')
        self.assertNotIn('scope', tool)
        self.assertIs(tool['annotations']['readOnlyHint'], True)


class Commands(unittest.TestCase):
    def cli(self, value, *argv):
        def sender(url, method, headers, body, timeout):
            params = json.loads(body)['params']
            self.sent = {'name': params['name'], 'arguments': params['arguments']}
            return 200, json.dumps({'jsonrpc': '2.0', 'id': 1, 'result': {'content': [{'type': 'text', 'text': json.dumps(value)}],
                                                                           'structuredContent': value, 'isError': False}}).encode(), {}
        out, err = io.StringIO(), io.StringIO()
        code = main.run(list(argv), out=out, err=err, sender=sender)
        return code, out.getvalue(), err.getvalue()

    def test_history(self):
        rows = candles(19)
        rows[2][5] = None
        value = shape.price_history(answer(candles=rows, covers_days_asked=False), BASE, '1d', 90)
        code, out, err = self.cli(value, 'history', 'NVDA', '--interval', '1d', '--days', '90')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.sent, {'name': 'get_price_history', 'arguments': {'id': 'NVDA', 'interval': '1d', 'days': 90}})
        for said in ('NVDA  1d candles from perp:xyz:NVDA', '2026-11-01 to 2026-11-19: +19.00%', 'low 99.00, high 120.00; 19 candles',
                     'still trading, so its close is the latest price', 'do not span the 90 days asked for: they run from 2026-11-01 to 2026-11-19',
                     '2026-11-03  102.00  104.00  101.00  103.00  n/a', '2026-11-04  103.00  105.00  102.00  104.00  1,234.50',
                     'trade in Hence: ' + BASE + '/m/xyz/xyz%3ANVDA', 'units of the asset, not dollars'):
            self.assertIn(said, out, said)
        self.cli(value, 'history', 'perp:BTC')
        self.assertEqual(self.sent['arguments'], {'id': 'perp:BTC'})                                # left out is not sent: the server's defaults
        unknown = shape.price_history(answer(last_candle=None, covers_days_asked=None), BASE, '1d', 90)
        _, out, _ = self.cli(unknown, 'history', 'NVDA')
        for said in ('not known whether it has closed', 'Not known whether these candles cover the 90 days asked for'):
            self.assertIn(said, out, said)
        old = shape.price_history(answer(last_candle='not recent', covers_days_asked=False), BASE, '1d', 90)
        self.assertIn('not recent, so its close is NOT the current price', self.cli(old, 'history', 'NVDA')[1])

    def test_movers(self):
        value = movers(rank='losers', incomplete=True)
        code, out, err = self.cli(value, 'movers', 'losers', '--venue', 'hyperliquid', '--min-volume', '0', '--limit', '5')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.sent, {'name': 'get_market_movers', 'arguments': {'rank': 'losers', 'venue': 'hyperliquid', 'min_volume_usd': 0, 'limit': 5}})
        for said in ('Ranked by 24h change, largest fall first', 'INCOMPLETE: One or more perp venues did not answer', 'perp:BTC', '-6.42%',
                     '2 markets ranked; left out: 0 under $1.00M of 24h volume, 0 with no figure to rank by', 'Spot tokens and outcome markets are not ranked here'):
            self.assertIn(said, out, said)
        self.cli(value, 'movers')
        self.assertEqual(self.sent['arguments'], {})
        rows = {'BTC': {'px': 1.0, 'chg': 1.0, 'fundingApr': 1.0, 'oi': 1.0, 'vol': 5e6}}
        _, out, _ = self.cli(movers(rows=rows, rank='losers'), 'movers', 'losers')
        self.assertIn('No market that met the volume floor fell over the last 24 hours.', out)
        for name in ('get_price_history', 'get_market_movers'):
            self.assertIn(name, render.VIEWS)


if __name__ == '__main__':
    unittest.main()
