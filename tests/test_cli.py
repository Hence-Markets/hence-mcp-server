"""The `hence` command. No network: a stand-in answers every address the command may call.

What these pin:
  * a failure is a sentence on stderr and a non-zero exit, with stdout empty: a script piping
    the command can never read an error as data;
  * a figure that was not read prints as "n/a", never as zero, and nothing the server said is
    dropped;
  * the credential goes only to the server it was issued for, only when that server asks for
    it, and is never printed;
  * sign-in refuses every answer it cannot tie to this sign-in (state, issuer, PKCE, https).
"""
import base64
import hashlib
import io
import json
import os
import re
import stat
import tempfile
import time
import unittest
import unittest.mock
import urllib.parse
import urllib.request

from gateway import tools
from hence_cli import auth, client, main, render
from hence_cli.store import Store

from .support import T1, StubUpstream, standard_routes

SERVER = 'https://mcp.hence.markets/mcp'
ISSUER = 'https://app.hence.markets'
SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'hence_cli')

MARKETS = {'markets': [
    {'symbol': 'NVDA', 'kind': 'perp', 'venue': 'trade.xyz', 'price': 168.96, 'change_24h_pct': 6.5, 'funding_apr_pct': 10.4,
     'open_interest_usd': 366800000.0, 'volume_24h_usd': 1850000000.0, 'url': 'https://app.hence.markets/m/xyz/xyz%3ANVDA'},
    {'symbol': 'NVDA', 'kind': 'spot', 'venue': 'Robinhood Chain', 'price': None, 'change_24h_pct': None, 'funding_apr_pct': None,
     'open_interest_usd': None, 'volume_24h_usd': None, 'url': 'https://app.hence.markets/m/rhc/0xabc'}],
    'matches': 2, 'unavailable': {'spot': 'Hence could not be reached'}}


class _App:
    """What the Hence app answers the server's whoami read."""

    def __init__(self, handle):
        self.handle = handle

    def get(self, path):
        return {'handle': self.handle, 'profile_url': 'https://app.hence.markets/u/%s' % self.handle if self.handle else None,
                'agent': 'Hence CLI', 'scopes': ['account:read']}


def real_account_answer(handle):
    """The account tool's answer, made by the SERVER'S OWN function. The command's views are
    tested against what the server really sends, so the two cannot drift apart unnoticed (a
    view reading a field the server does not send once said "no username" for an account
    that had one)."""
    return tools.get_my_account({}, None, _App(handle))


PREVIEW = {'title': 'Overfunded buildout', 'topic': 'Other', 'horizon_days': 180, 'cash_weight_pct': 20.0, 'basket': 'Perps',
           'holdings': [{'market_id': 'perp:xyz:NVDA', 'symbol': 'xyz:NVDA', 'name': 'NVDA', 'venue': 'Hyperliquid', 'side': 'short', 'weight_pct': 80.0, 'role': 'core'}]}


def real_verdict(app_answer):
    """A check or save answer as the SERVER'S OWN mapper passes it on."""
    from gateway import shape
    return shape.thesis_check(app_answer)


class Hence:
    """Stands in for the MCP server and for Hence's sign-in service. Records every request."""

    def __init__(self):
        self.requests = []
        self.accounts = True                  # the server offers sign-in
        self.good = {'hat_first'}             # access tokens it accepts
        self.refresh = {'hrt_first': ('hat_second', 'hrt_second')}
        self.codes = {}                       # code -> (challenge, redirect_uri)
        self.revoked = []
        self.refresh_status = None            # force the token endpoint's answer for a refresh
        self.tool_error = None
        self.theses = []                      # every thesis sent to be checked or saved
        self.verdict = {'ok': True, 'saved': False, 'problems': [], 'warnings': ['No sources are cited.'], 'thesis': PREVIEW}
        self.save_verdict = dict(self.verdict, saved=True, saved_as='draft', draft_id='d-1', already_saved=False,
                                 url='https://app.hence.markets/#/thesis/create?draft=d-1')
        self.meta_resource = SERVER
        self.meta_issuer = ISSUER
        self.token_endpoint = ISSUER + '/api/oauth/token'
        # sign-in by link: off unless a test turns it on, as on a server that does not offer it
        self.links = False
        self.link_answer = {'device_code': 'hdc_device', 'user_code': 'BCDF-GHJK', 'verification_uri': ISSUER + '/oauth/link',
                            'verification_uri_complete': ISSUER + '/oauth/link?code=BCDF-GHJK', 'expires_in': 900, 'interval': 5}
        self.link_status = 200                # what asking for a link answers with
        self.link_polls = []                  # what the token endpoint answers each time the link is asked about, in order
        self.link_asked = []                  # every device code the token endpoint was asked about

    def __call__(self, url, method, headers, body, timeout):
        self.requests.append((method, url, dict(headers), body))
        u = urllib.parse.urlsplit(url)
        if url == SERVER:
            return self._mcp(headers, json.loads(body))
        if u.path.startswith('/.well-known/oauth-protected-resource'):
            if not self.accounts:
                return 404, b'', {}
            return self._json(200, {'resource': self.meta_resource, 'authorization_servers': [ISSUER], 'scopes_supported': ['account:read']})
        if u.path == '/.well-known/oauth-authorization-server':
            doc = {'issuer': self.meta_issuer, 'authorization_endpoint': ISSUER + '/oauth/authorize',
                   'token_endpoint': self.token_endpoint, 'registration_endpoint': ISSUER + '/api/oauth/register',
                   'revocation_endpoint': ISSUER + '/api/oauth/revoke', 'code_challenge_methods_supported': ['S256'],
                   'authorization_response_iss_parameter_supported': True}
            if self.links:
                doc['device_authorization_endpoint'] = self.links if isinstance(self.links, str) else ISSUER + '/api/oauth/device_authorization'
            return self._json(200, doc)
        if u.path == '/api/oauth/device_authorization':
            if self.link_answer is None:
                return 404, b'', {}
            if self.link_status != 200:
                return self._json(self.link_status, {'error': 'slow_down'})
            return self._json(200, self.link_answer)
        if u.path == '/api/oauth/register':
            return self._json(201, {'client_id': 'hc_cli'})
        if u.path == '/api/oauth/revoke':
            self.revoked.append(dict(urllib.parse.parse_qsl(body.decode()))['token'])
            return self._json(200, {})
        if u.path == '/api/oauth/token':
            f = dict(urllib.parse.parse_qsl(body.decode()))
            if f.get('grant_type') == 'urn:ietf:params:oauth:grant-type:device_code':
                self.link_asked.append((f.get('device_code'), f.get('client_id')))
                said = self.link_polls.pop(0) if self.link_polls else 'authorization_pending'
                if isinstance(said, BaseException):
                    raise said
                if said == 'ok':
                    return self._json(200, {'access_token': 'hat_first', 'refresh_token': 'hrt_first', 'expires_in': 3600, 'scope': 'account:read'})
                if isinstance(said, int):
                    return self._json(said, {'error': 'temporarily_unavailable'})
                return self._json(400, {'error': said})
            if f.get('grant_type') == 'authorization_code':
                challenge, redirect = self.codes.pop(f.get('code'), (None, None))
                made = base64.urlsafe_b64encode(hashlib.sha256(f.get('code_verifier', '').encode()).digest()).decode().rstrip('=')
                if challenge is None or made != challenge or redirect != f.get('redirect_uri') or f.get('resource') != SERVER:
                    return self._json(400, {'error': 'invalid_grant'})
                return self._json(200, {'access_token': 'hat_first', 'refresh_token': 'hrt_first', 'expires_in': 3600, 'scope': 'account:read'})
            if self.refresh_status:
                return self._json(self.refresh_status, {'error': 'temporarily_unavailable'})
            pair = self.refresh.pop(f.get('refresh_token'), None)
            if not pair:
                return self._json(400, {'error': 'invalid_grant'})
            self.good = {pair[0]}
            return self._json(200, {'access_token': pair[0], 'refresh_token': pair[1], 'expires_in': 3600, 'scope': 'account:read'})
        raise AssertionError('unexpected request: %s %s' % (method, url))

    @staticmethod
    def _json(status, obj, headers=None):
        return status, json.dumps(obj).encode(), dict(headers or {})

    def _mcp(self, headers, msg):
        if msg['method'] == 'tools/list':
            return self._json(200, {'jsonrpc': '2.0', 'id': 1, 'result': {'tools': [{'name': 'search_markets', 'title': 'Search Hence markets'}]}})
        name = msg['params']['name']
        if name in ('get_my_account', 'check_thesis', 'save_thesis_draft'):
            token = headers.get('Authorization', '')[7:]
            if token not in self.good:
                return self._json(401, {'jsonrpc': '2.0', 'id': 1, 'error': {'code': -32001, 'message': 'Sign in to Hence to use this.'}},
                                  {'www-authenticate': 'Bearer resource_metadata="x", scope="account:read"'})
            if name == 'get_my_account':
                return self._ok(real_account_answer('ivan'))
            self.theses.append((name, msg['params']['arguments']['thesis']))
            return self._ok(real_verdict(self.verdict if name == 'check_thesis' else self.save_verdict))
        if name == 'get_thesis_guide':
            return self._ok(tools.get_thesis_guide({}, None))
        if self.tool_error:
            return self._json(200, {'jsonrpc': '2.0', 'id': 1, 'result': {'content': [{'type': 'text', 'text': self.tool_error}], 'isError': True}})
        return self._ok(MARKETS)

    def _ok(self, value):
        return self._json(200, {'jsonrpc': '2.0', 'id': 1, 'result': {'content': [{'type': 'text', 'text': json.dumps(value)}],
                                                                       'structuredContent': value, 'isError': False}})

    def browser(self, change=None):
        """A person pressing Allow: follows the sign-in link and lands on the command's port."""
        def open_browser(url):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            self.authorize = q
            self.codes['hac_code'] = (q['code_challenge'], q['redirect_uri'])
            back = {'code': 'hac_code', 'state': q['state'], 'iss': ISSUER}
            if change:
                change(back)
            try:
                urllib.request.urlopen(q['redirect_uri'] + '?' + urllib.parse.urlencode(back), timeout=5).read()
            except Exception:
                pass
        return open_browser

    def sent_tokens(self, url=SERVER):
        return [h.get('Authorization') for m, u, h, b in self.requests if u == url]


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.store = Store(os.path.join(self.dir.name, 'hence', 'credentials.json'))
        self.hence = Hence()

    def run_cli(self, *argv, browser=None, server=SERVER):
        out, err = io.StringIO(), io.StringIO()
        code = main.run(['--server', server] + list(argv), out=out, err=err, store=self.store, sender=self.hence, open_browser=browser)
        return code, out.getvalue(), err.getvalue()

    def login(self):
        code, out, err = self.run_cli('login', browser=self.hence.browser())
        self.assertEqual(code, 0, err)
        return out, err


class Reading(Case):
    def test_a_public_tool_prints_a_table_and_never_sends_a_credential(self):
        self.login()
        code, out, err = self.run_cli('markets', 'nvda')
        self.assertEqual((code, err), (0, ''))
        self.assertIn('trade.xyz', out)
        self.assertEqual(self.hence.sent_tokens()[-1], None)          # signed in, and still not sent

    def test_a_figure_that_was_not_read_is_not_a_zero(self):
        code, out, _ = self.run_cli('markets', 'nvda')
        spot = [line for line in out.splitlines() if 'Robinhood Chain' in line][0]
        self.assertEqual(spot.count('n/a'), 5)
        self.assertNotRegex(spot, r'\$0|\b0\.00\b|\+0\.00%')

    def test_nothing_the_server_said_is_dropped(self):
        code, out, _ = self.run_cli('markets', 'nvda')
        self.assertIn('unavailable: {"spot": "Hence could not be reached"}', out)
        self.assertIn('matches: 2', out)

    def test_json_is_the_exact_answer_wherever_the_flag_is_typed(self):
        for argv in (['--json', 'markets', 'nvda'], ['markets', 'nvda', '--json']):
            code, out, _ = self.run_cli(*argv)
            self.assertEqual(json.loads(out), MARKETS, argv)

    def test_a_tool_that_could_not_do_it_is_stderr_and_exit_1_with_stdout_empty(self):
        self.hence.tool_error = 'Hence could not be reached. Nothing was read; try again shortly.'
        for argv in (['markets', 'nvda'], ['markets', 'nvda', '--json']):
            code, out, err = self.run_cli(*argv)
            self.assertEqual((code, out), (1, ''), argv)
            self.assertIn('Nothing was read', err)

    def test_an_unreachable_server_is_stderr_and_exit_1_with_stdout_empty(self):
        def dead(*a):
            raise client.Unreachable('Hence could not be reached (URLError). Nothing was read.')
        out, err = io.StringIO(), io.StringIO()
        code = main.run(['markets', 'btc'], out=out, err=err, store=self.store, sender=dead)
        self.assertEqual((code, out.getvalue()), (1, ''))
        self.assertIn('could not be reached', err.getvalue())

    def test_an_answer_without_structure_is_not_printed_as_if_it_were_one(self):
        self.hence._ok = lambda value: Hence._json(200, {'jsonrpc': '2.0', 'id': 1, 'result': {'content': [], 'isError': False}})
        code, out, err = self.run_cli('markets', 'nvda')
        self.assertEqual((code, out), (1, ''))

    def test_any_tool_can_be_called_by_name(self):
        code, out, _ = self.run_cli('call', 'search_markets', '--arg', 'query=nvda', '--arg', 'limit=3', '--args', '{"kind": "perp"}')
        self.assertEqual(code, 0)
        sent = json.loads(self.hence.requests[-1][3])['params']
        self.assertEqual(sent['arguments'], {'kind': 'perp', 'query': 'nvda', 'limit': 3})
        self.assertEqual(self.hence.requests[-1][2]['Mcp-Name'], 'search_markets')

    def test_a_thesis_is_named_by_id_or_by_its_link(self):
        self.run_cli('thesis', 'https://app.hence.markets/t/E6E70C06-6211-4956-8E0C-806342E0738F?x=1')
        self.assertEqual(json.loads(self.hence.requests[-1][3])['params']['arguments'], {'thesis_id': 'e6e70c06-6211-4956-8e0c-806342e0738f'})
        code, out, err = self.run_cli('thesis', 'nope')
        self.assertEqual((code, out), (1, ''))

    def test_only_https_or_this_machine(self):
        for bad in ('http://example.com/mcp', 'ftp://mcp.hence.markets/mcp', 'https://user:pw@mcp.hence.markets/mcp', 'mcp.hence.markets'):
            with self.assertRaises(client.CliError, msg=bad):
                client.check_server(bad)
        self.assertEqual(client.check_server('http://127.0.0.1:4340/mcp/'), 'http://127.0.0.1:4340/mcp')


class SigningIn(Case):
    def test_login_stores_the_sign_in_in_a_file_only_its_owner_can_read(self):
        out, err = self.login()
        self.assertIn('Connected.', out)
        self.assertEqual(stat.S_IMODE(os.stat(self.store.path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.store.path)).st_mode), 0o700)
        self.assertEqual(self.store.access_token(SERVER), 'hat_first')
        q = self.hence.authorize
        self.assertEqual((q['response_type'], q['code_challenge_method'], q['resource'], q['scope']), ('code', 'S256', SERVER, 'account:read'))
        self.assertRegex(q['redirect_uri'], r'^http://127\.0\.0\.1:\d+/callback$')

    def test_no_credential_is_ever_printed(self):
        out, err = self.login()
        code, out2, err2 = self.run_cli('whoami')
        code, out3, err3 = self.run_cli('logout')
        everything = out + out2 + out3 + err2 + err3
        self.assertNotRegex(everything, r'hat_|hrt_|hac_')
        # the sign-in link is shown (the person may need to copy it); it carries no secret
        self.assertNotRegex(err, r'hat_|hrt_|hac_|code_verifier')

    def test_whoami_sends_the_credential_only_after_the_server_asks(self):
        self.login()
        code, out, err = self.run_cli('whoami')
        self.assertEqual(code, 0, err)
        self.assertIn('Signed in as @ivan', out)
        self.assertEqual(self.hence.sent_tokens()[-2:], [None, 'Bearer hat_first'])

    def test_an_expired_sign_in_is_renewed_once_and_the_new_pair_replaces_the_old(self):
        self.login()
        self.hence.good = set()                                # Hence no longer accepts the first token
        code, out, err = self.run_cli('whoami')
        self.assertEqual(code, 0, err)
        entry = self.store.get(SERVER)
        self.assertEqual((entry['access_token'], entry['refresh_token']), ('hat_second', 'hrt_second'))

    def test_a_sign_in_hence_ended_asks_the_person_to_sign_in_again(self):
        self.login()
        self.hence.good, self.hence.refresh = set(), {}
        code, out, err = self.run_cli('whoami')
        self.assertEqual((code, out), (3, ''))
        self.assertIn('hence login', err)
        self.assertIsNone(self.store.get(SERVER).get('refresh_token'))
        self.assertEqual(self.store.get(SERVER)['client_id'], 'hc_cli')     # the registration is kept

    def test_a_renewal_that_got_no_answer_keeps_the_sign_in(self):
        self.login()
        self.hence.good, self.hence.refresh_status = set(), 503
        code, out, err = self.run_cli('whoami')
        self.assertEqual((code, out), (1, ''))
        self.assertEqual(self.store.get(SERVER)['refresh_token'], 'hrt_first')

    def test_not_signed_in_is_exit_3(self):
        code, out, err = self.run_cli('whoami')
        self.assertEqual((code, out), (3, ''))
        self.assertIn('hence login', err)

    def test_a_credential_is_never_sent_to_another_server(self):
        self.login()
        other = 'https://other.example/mcp'
        seen = []

        def elsewhere(url, method, headers, body, timeout):
            seen.append(headers.get('Authorization'))
            return 401, json.dumps({'error': {'message': 'Sign in.'}}).encode(), {'www-authenticate': 'Bearer scope="account:read"'}
        out, err = io.StringIO(), io.StringIO()
        code = main.run(['--server', other, 'whoami'], out=out, err=err, store=self.store, sender=elsewhere)
        self.assertEqual(code, 3)
        self.assertEqual(seen, [None])

    def test_logout_tells_hence_and_forgets(self):
        self.login()
        code, out, err = self.run_cli('logout')
        self.assertEqual(code, 0)
        self.assertIn('Hence has closed the connection', out)
        self.assertEqual(self.hence.revoked, ['hrt_first'])
        self.assertIsNone(self.store.access_token(SERVER))
        code, out, err = self.run_cli('logout')
        self.assertIn('was not connected', out)

    def test_a_server_without_sign_in_says_so(self):
        self.hence.accounts = False
        code, out, err = self.run_cli('login', browser=self.hence.browser())
        self.assertEqual((code, out), (1, ''))
        self.assertIn('not accepting sign-ins yet', err)


class SigningInByLink(Case):
    """`hence login --link`: for a machine with no browser of the person's. Hence gives a link and a short code; the
    person opens it anywhere and presses Allow; the command asks Hence until they have."""

    def setUp(self):
        super().setUp()
        self.hence.links = True
        self.now = [1000.0]
        self.slept = []
        self.store = Store(self.store.path, clock=lambda: self.now[0])     # one clock for the command and its credentials file

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now[0] += seconds

    def link(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = main.run(['--server', SERVER, 'login', '--link'] + list(argv), out=out, err=err, store=self.store, sender=self.hence,
                        sleep=self.sleep, clock=lambda: self.now[0])
        return code, out.getvalue(), err.getvalue()

    def starts(self):
        return [b for m, u, h, b in self.hence.requests if u.endswith('/api/oauth/device_authorization')]

    def test_the_person_is_shown_the_link_and_the_code_and_the_command_waits_for_their_answer(self):
        self.hence.link_polls = ['authorization_pending', 'authorization_pending', 'ok']
        code, out, err = self.link()
        self.assertEqual(code, 0, err)
        self.assertIn(ISSUER + '/oauth/link?code=BCDF-GHJK', err)
        self.assertIn('Hence will show the code BCDF-GHJK. Press Allow only if it matches.', err)
        self.assertIn('The link works for 15 more minutes.', err)
        self.assertIn('Connected. This terminal may: account:read.', out)
        self.assertEqual(self.slept, [5, 5])
        self.assertEqual(self.store.access_token(SERVER), 'hat_first')
        self.assertIsNone(self.store.get(SERVER).get('link'))               # a collected link is not kept
        asked = dict(urllib.parse.parse_qsl(self.starts()[0].decode()))
        self.assertEqual(asked, {'client_id': 'hc_cli', 'resource': SERVER, 'scope': 'account:read'})
        self.assertEqual(set(self.hence.link_asked), {('hdc_device', 'hc_cli')})

    def test_this_terminals_half_of_the_link_is_never_printed_and_goes_only_to_the_sign_in_service(self):
        self.hence.link_polls = ['ok']
        code, out, err = self.link()
        self.assertNotRegex(out + err, r'hdc_|hat_|hrt_')
        code, out, err = self.link('--no-wait', '--json')
        self.assertNotRegex(out + err, r'hdc_|hat_|hrt_')
        carried = [u for m, u, h, b in self.hence.requests if b and b'hdc_device' in b]
        self.assertEqual(set(carried), {ISSUER + '/api/oauth/token'})

    def test_asked_to_slow_down_it_asks_less_often(self):
        self.hence.link_polls = ['slow_down', 'slow_down', 'authorization_pending', 'ok']
        code, out, err = self.link()
        self.assertEqual((code, self.slept), (0, [10, 15, 15]))

    def test_a_no_is_said_as_a_no_and_nothing_is_kept(self):
        self.hence.link_polls = ['authorization_pending', 'access_denied']
        code, out, err = self.link()
        self.assertEqual((code, out), (1, ''))
        self.assertIn('You declined in Hence. Nothing was connected.', err)
        self.assertIsNone(self.store.access_token(SERVER))
        self.assertIsNone(self.store.get(SERVER).get('link'))

    def test_a_link_nobody_answered_ends_and_is_never_asked_about_again(self):
        for said in ('expired_token', 'invalid_grant', 'unsupported_grant_type'):
            self.hence.link_polls, self.hence.link_asked = [said], []
            code, out, err = self.link()
            self.assertEqual((code, out), (1, ''), said)
            self.assertIn('Nothing was connected', err)
            self.assertEqual(len(self.hence.link_asked), 1)
            self.assertIsNone(self.store.get(SERVER).get('link'))
        # and the command stops on its own clock when the service keeps saying "not yet"
        self.hence.link_asked, self.slept = [], []
        code, out, err = self.link()
        self.assertEqual((code, out), (1, ''))
        self.assertIn('Nobody answered the sign-in link in time', err)
        self.assertEqual(sum(self.slept), 900)
        self.assertIsNone(self.store.get(SERVER).get('link'))

    def test_hence_not_answering_keeps_the_link(self):
        from hence_cli.client import Unreachable
        self.hence.link_polls = [503, Unreachable('down'), 429, 'ok']
        code, out, err = self.link()
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.hence.link_asked), 4)

    def test_not_reached_is_never_reported_as_not_answered_yet(self):
        # `--no-wait` looks once. A look that Hence did not answer says nothing about the person: before this, it
        # printed "waiting" and exit 0, the same as a real "not yet", to an agent whose person had already pressed Allow.
        from hence_cli.client import Unreachable
        self.link('--no-wait')
        for failure in (503, 429, Unreachable('down')):
            self.hence.link_polls, self.hence.link_asked = [failure], []
            code, out, err = self.link('--no-wait', '--json')
            self.assertEqual((code, out), (1, ''), failure)
            self.assertIn('Hence could not be asked whether the link was answered. The link is kept', err)
            self.assertEqual(len(self.hence.link_asked), 1)
            self.assertEqual(self.store.get(SERVER)['link']['device_code'], 'hdc_device')      # still there, in the file
        # and the same link is collected by the next run: no second one was made
        self.hence.link_polls = ['ok']
        code, out, err = self.link('--no-wait', '--json')
        self.assertEqual((code, json.loads(out)), (0, {'status': 'connected', 'scope': 'account:read'}))
        self.assertEqual(len(self.starts()), 1)

    def test_a_link_another_run_finished_is_never_asked_about_again(self):
        # Two runs can hold one link (an agent's first `hence login --link` outlives its tool call; it starts another).
        # Asked about a second time, Hence closes the connection the first answer made: "Connected." over dead tokens.
        self.link('--no-wait')
        waited = []

        def the_other_run_collects(seconds):
            waited.append(seconds)
            self.now[0] += seconds
            self.store.update(SERVER, link=None, access_token='hat_other', refresh_token='hrt_other',
                              expires_at=self.now[0] + 3600, scope='account:read')
        self.sleep = the_other_run_collects
        self.hence.link_polls, self.hence.link_asked = ['authorization_pending', 'ok'], []
        code, out, err = self.link()
        self.assertEqual(code, 0, err)
        self.assertIn('Connected. This terminal may: account:read.', out)
        self.assertEqual((len(self.hence.link_asked), waited), (1, [5]))     # the one ask before the other run finished; none after
        self.assertEqual(self.store.access_token(SERVER), 'hat_other')       # what that run saved is untouched

    def test_a_link_another_run_dropped_says_so_and_connects_nothing(self):
        self.link('--no-wait')
        self.sleep = lambda seconds: self.store.update(SERVER, link=None)    # `hence logout`, or the other run was told no
        self.hence.link_polls, self.hence.link_asked = ['authorization_pending', 'ok'], []
        code, out, err = self.link()
        self.assertEqual((code, out), (1, ''))
        self.assertIn('already finished or dropped this sign-in link, and this terminal is not connected', err)
        self.assertEqual(len(self.hence.link_asked), 1)
        self.assertIsNone(self.store.access_token(SERVER))

    def test_only_one_run_asks_at_a_time(self):
        self.link('--no-wait')
        marker = self.store.path + '.link.lock'
        open(marker, 'w').close()                                            # another run is asking right now
        self.hence.link_polls = ['ok']
        code, out, err = self.link('--no-wait', '--json')
        self.assertEqual((code, json.loads(out)['status']), (0, 'waiting'))
        self.assertEqual(self.hence.link_asked, [])                         # this run did not ask
        self.assertTrue(os.path.exists(marker))                             # and did not take the other run's marker away
        # a marker left by a run that died is taken over, and removed after the ask
        old = time.time() - 600
        os.utime(marker, (old, old))
        code, out, err = self.link('--no-wait', '--json')
        self.assertEqual((code, json.loads(out)['status']), (0, 'connected'))
        self.assertFalse(os.path.exists(marker))
        with self.store.only_one('link') as first:
            with self.store.only_one('link') as second:
                self.assertEqual((first, second), (True, False))
            self.assertTrue(os.path.exists(marker))                         # the loser's exit left the holder's marker alone
        self.assertFalse(os.path.exists(marker))

    def test_a_new_link_in_place_of_one_that_ran_out_says_so(self):
        code, out, err = self.link('--no-wait', '--json')
        self.assertEqual((json.loads(out)['new'], json.loads(out)['earlier_link_ended']), (True, False))
        self.now[0] += 890
        self.hence.link_answer = dict(self.hence.link_answer, device_code='hdc_second', user_code='LMNP-QRST',
                                      verification_uri_complete=ISSUER + '/oauth/link?code=LMNP-QRST')
        code, out, err = self.link('--no-wait', '--json')
        said = json.loads(out)
        self.assertEqual((said['status'], said['code'], said['new'], said['earlier_link_ended']), ('waiting', 'LMNP-QRST', True, True))
        self.now[0] += 890
        code, out, err = self.link('--no-wait')
        self.assertTrue(out.startswith('The earlier sign-in link is no longer waiting. This is a new one, with a new code.\n'), out)
        # the one still waiting is not announced as new
        code, out, err = self.link('--no-wait')
        self.assertNotIn('no longer waiting', out)

    def test_too_many_links_from_this_address_is_said_plainly(self):
        self.hence.link_status = 429
        code, out, err = self.link()
        self.assertEqual((code, out), (1, ''))
        self.assertIn('as many sign-in links as it holds at once. Use the one you already have', err)
        self.assertIsNone(self.store.get(SERVER).get('link'))

    def test_an_agent_can_get_the_link_without_waiting_and_finish_later_with_the_same_one(self):
        code, out, err = self.link('--no-wait')
        self.assertEqual((code, err), (0, ''))
        self.assertIn(ISSUER + '/oauth/link?code=BCDF-GHJK', out)
        self.assertIn('When it is allowed, run `hence login --link` to finish. Nothing is connected until then.', out)
        self.assertEqual(self.hence.link_asked, [])                         # a link made a moment ago is not asked about
        self.assertIsNone(self.store.access_token(SERVER))
        self.assertEqual(stat.S_IMODE(os.stat(self.store.path).st_mode), 0o600)     # the waiting half sits where the sign-in does
        # asked again before the person answered: the same link, one look, still nothing connected
        self.now[0] += 60
        code, out, err = self.link('--no-wait', '--json')
        self.assertEqual(json.loads(out), {'status': 'waiting', 'url': ISSUER + '/oauth/link?code=BCDF-GHJK', 'code': 'BCDF-GHJK', 'expires_in': 840,
                                           'new': False, 'earlier_link_ended': False})
        self.assertEqual(len(self.hence.link_asked), 1)
        # the person allowed: finishing collects it at once, with no second link
        self.hence.link_polls = ['ok']
        code, out, err = self.link('--json')
        self.assertEqual((code, json.loads(out)), (0, {'status': 'connected', 'scope': 'account:read'}))
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(self.slept, [])
        self.assertEqual(self.store.access_token(SERVER), 'hat_first')

    def test_a_link_that_ran_out_is_not_picked_up_again(self):
        self.link('--no-wait')
        self.now[0] += 890                                                   # ten seconds left: not worth showing anyone
        self.hence.link_polls = ['ok']
        code, out, err = self.link()
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.starts()), 2)

    def test_a_server_that_does_not_offer_links_says_so_and_points_at_the_browser_way(self):
        for setup in ({'links': False}, {'link_answer': None}):
            for k, v in setup.items():
                setattr(self.hence, k, v)
            code, out, err = self.link()
            self.assertEqual((code, out), (1, ''))
            self.assertIn('does not offer sign-in by link yet. Run `hence login` on a machine with a browser instead.', err)
            self.assertIsNone(self.store.get(SERVER).get('link'))

    def test_a_link_that_is_not_on_the_sign_in_service_is_never_shown(self):
        good = dict(self.hence.link_answer)
        for change in ({'verification_uri_complete': 'https://evil.example/oauth/link?code=BCDF-GHJK'},
                       {'verification_uri': 'https://evil.example/oauth/link'},
                       {'verification_uri_complete': 'http://app.hence.markets/oauth/link?code=BCDF-GHJK'},
                       {'verification_uri_complete': ISSUER + '/oauth/link?code=BCDF-GHJK\x1b[2J'},
                       {'verification_uri': 'https://[x'},                  # an address that cannot be read at all: refused, not a crash
                       {'verification_uri_complete': 'https://[x'},
                       {'verification_uri_complete': ISSUER + '/oauth/link?code=BCDF-GHJK\nOpen https://evil.example instead'},
                       {'verification_uri_complete': None}):
            self.hence.link_answer = dict(good, **change)
            code, out, err = self.link()
            self.assertEqual((code, out), (1, ''), change)
            self.assertIn("not on Hence's sign-in service. Not showing it.", err)
            self.assertNotIn('evil.example', out + err)
            self.assertIsNone(self.store.get(SERVER).get('link'))
        self.assertEqual(self.hence.link_asked, [])

    def test_a_code_that_is_not_plain_letters_is_never_shown(self):
        good = dict(self.hence.link_answer)
        for change in ({'user_code': 'BCDF-GHJK\x1b[31m'}, {'user_code': 'visit evil.example'}, {'user_code': ''}, {'user_code': None},
                       {'device_code': ''}, {'device_code': None}):
            self.hence.link_answer = dict(good, **change)
            code, out, err = self.link()
            self.assertEqual((code, out), (1, ''), change)
            self.assertIn('could not be read. Nothing changed.', err)
            self.assertNotIn('evil', err)

    def test_a_link_address_without_the_code_asks_the_person_to_type_it(self):
        self.hence.link_answer = {k: v for k, v in self.hence.link_answer.items() if k != 'verification_uri_complete'}
        code, out, err = self.link('--no-wait')
        self.assertIn('  ' + ISSUER + '/oauth/link\n', out)
        self.assertIn('Enter the code BCDF-GHJK when Hence asks for it', out)

    def test_how_long_and_how_often_are_bounded_whatever_the_service_says(self):
        self.hence.link_answer = dict(self.hence.link_answer, expires_in=10 ** 9, interval=0)
        code, out, err = self.link('--no-wait', '--json')
        self.assertEqual(json.loads(out)['expires_in'], 1800)
        self.assertEqual(self.store.get(SERVER)['link']['interval'], 1)
        self.hence.link_answer = dict(self.hence.link_answer, expires_in='soon', interval=True)
        self.store.update(SERVER, link=None)
        self.link('--no-wait')
        self.assertEqual((self.store.get(SERVER)['link']['interval'], self.store.get(SERVER)['link']['expires_at'] - self.now[0]), (5, 600))

    def test_no_wait_without_link_is_not_understood_as_anything_else(self):
        out, err = io.StringIO(), io.StringIO()
        code = main.run(['--server', SERVER, 'login', '--no-wait'], out=out, err=err, store=self.store, sender=self.hence)
        self.assertEqual((code, out.getvalue()), (1, ''))
        self.assertIn('--no-wait goes with --link.', err.getvalue())
        self.assertEqual(self.hence.requests, [])

    def test_logging_out_forgets_a_link_still_waiting(self):
        self.link('--no-wait')
        self.assertIsNotNone(self.store.get(SERVER).get('link'))
        self.run_cli('logout')
        self.assertIsNone(self.store.get(SERVER).get('link'))
        self.assertEqual(self.store.get(SERVER)['client_id'], 'hc_cli')     # the registration is kept


class WritingAThesis(Case):
    def file(self, thesis=None, text=None):
        path = os.path.join(self.dir.name, 'thesis.json')
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text if text is not None else json.dumps(thesis if thesis is not None else main.TEMPLATE))
        return path

    def run_draft(self, *argv, confirm=None):
        out, err = io.StringIO(), io.StringIO()
        code = main.run(['--server', SERVER] + list(argv), out=out, err=err, store=self.store, sender=self.hence, confirm=confirm)
        return code, out.getvalue(), err.getvalue()

    def test_the_blank_thesis_is_one_the_format_accepts(self):
        code, out, _ = self.run_cli('draft', 'new')
        blank = json.loads(out)
        self.assertEqual(code, 0)
        props = tools.THESIS['properties']
        self.assertLessEqual(set(tools.THESIS['required']), set(blank))
        self.assertLessEqual(set(blank), set(props))
        self.assertEqual(blank['format'], tools.THESIS_FORMAT)
        self.assertEqual(sum(h['weight_pct'] for h in blank['holdings']) + blank['cash_weight_pct'], 100)
        self.assertEqual(self.hence.requests, [])                      # no server needed to start writing

    def test_the_guide_needs_no_account(self):
        code, out, err = self.run_cli('guide')
        self.assertEqual((code, err), (0, ''))
        self.assertIn('# Writing a Hence thesis yourself', out)
        self.assertEqual(self.hence.sent_tokens()[-1], None)

    def test_check_shows_the_verdict_and_saves_nothing(self):
        self.login()
        code, out, _ = self.run_draft('draft', 'check', self.file())
        self.assertEqual(code, 0)
        for said in ('Overfunded buildout', 'xyz:NVDA', 'Hyperliquid', 'Worth knowing:', 'No sources are cited.', 'Nothing is saved yet'):
            self.assertIn(said, out)
        self.assertEqual([name for name, _ in self.hence.theses], ['check_thesis'])
        self.assertEqual(self.hence.theses[0][1], main.TEMPLATE)

    def test_a_thesis_with_problems_is_exit_1_and_is_never_saved(self):
        self.login()
        self.hence.verdict = {'ok': False, 'saved': False, 'problems': [{'field': 'title', 'problem': 'Required. Write the title.'}], 'warnings': []}
        for argv in (['draft', 'check', self.file()], ['draft', 'save', self.file(), '--yes']):
            code, out, _ = self.run_draft(*argv)
            self.assertEqual(code, 1, argv)
            self.assertIn('1 problem. Nothing was saved.', out)
            self.assertIn('title: Required. Write the title.', out)
        self.assertNotIn('save_thesis_draft', [name for name, _ in self.hence.theses])

    def test_save_asks_first_and_no_is_no(self):
        self.login()
        asked = []
        code, out, err = self.run_draft('draft', 'save', self.file(), confirm=lambda: asked.append(1) or False)
        self.assertEqual((code, out, asked), (1, '', [1]))
        self.assertIn('Not saved', err)
        self.assertIn('xyz:NVDA', err)                                 # what would be saved was shown before the question
        self.assertNotIn('save_thesis_draft', [name for name, _ in self.hence.theses])
        # with no terminal to ask in, and no --yes, it does not save
        out2, err2 = io.StringIO(), io.StringIO()
        code = main.run(['--server', SERVER, 'draft', 'save', self.file()], out=out2, err=err2, store=self.store, sender=self.hence, stdin=io.StringIO(''))
        self.assertEqual((code, out2.getvalue()), (1, ''))
        self.assertNotIn('save_thesis_draft', [name for name, _ in self.hence.theses])

    def test_yes_saves_the_same_thesis_that_was_checked_as_a_draft(self):
        self.login()
        code, out, _ = self.run_draft('draft', 'save', self.file(), confirm=lambda: True)
        self.assertEqual(code, 0)
        self.assertIn('Saved as a private draft: https://app.hence.markets/#/thesis/create?draft=d-1', out)
        self.assertIn('Hence has not researched it', out)
        self.assertEqual([name for name, _ in self.hence.theses], ['check_thesis', 'save_thesis_draft'])
        self.assertEqual(self.hence.theses[0][1], self.hence.theses[1][1])
        code, out, _ = self.run_draft('draft', 'save', self.file(), '--yes', '--json')
        self.assertEqual((code, json.loads(out)['saved_as']), (0, 'draft'))

    def test_a_file_that_is_not_a_thesis_is_said_before_anything_is_sent(self):
        self.login()
        before = len(self.hence.requests)
        for path in (self.file(text='not json'), self.file(text='[1, 2]'), os.path.join(self.dir.name, 'missing.json')):
            code, out, err = self.run_draft('draft', 'check', path)
            self.assertEqual((code, out), (1, ''))
        self.assertEqual(len(self.hence.requests), before)

    def test_writing_needs_a_sign_in(self):
        code, out, err = self.run_draft('draft', 'check', self.file())
        self.assertEqual((code, out), (3, ''))
        self.assertIn('hence login', err)


class RefusedAnswers(Case):
    def refused(self, change=None, **setup):
        for k, v in setup.items():
            setattr(self.hence, k, v)
        code, out, err = self.run_cli('login', browser=self.hence.browser(change))
        self.assertEqual((code, out), (1, ''), err)
        self.assertIsNone(self.store.access_token(SERVER))
        return err

    def test_an_answer_for_another_sign_in_is_dropped(self):
        self.assertIn('did not match this sign-in', self.refused(lambda back: back.update(state='someone-elses')))

    def test_an_answer_from_another_service_is_dropped(self):
        self.assertIn("did not come from Hence's sign-in service", self.refused(lambda back: back.update(iss='https://evil.example')))
        self.assertIn("did not come from Hence's sign-in service", self.refused(lambda back: back.pop('iss')))

    def test_a_cancel_is_said_as_a_cancel(self):
        def cancel(back):
            back.pop('code')
            back['error'] = 'access_denied'
        self.assertIn('You cancelled in Hence', self.refused(cancel))

    def test_sign_in_details_about_another_server_are_refused(self):
        self.assertIn('do not match its address', self.refused(meta_resource='https://evil.example/mcp'))

    def test_a_sign_in_service_that_does_not_name_itself_is_refused(self):
        self.assertIn('did not confirm who it is', self.refused(meta_issuer='https://evil.example'))

    def test_a_sign_in_address_that_is_not_https_is_refused(self):
        self.assertIn('not on https', self.refused(token_endpoint='http://app.hence.markets/api/oauth/token'))

    def test_the_code_is_useless_without_the_secret_made_here(self):
        # the stand-in's token endpoint recomputes the challenge from the verifier it is sent
        self.login()
        sent = [dict(urllib.parse.parse_qsl(b.decode())) for m, u, h, b in self.hence.requests if u.endswith('/api/oauth/token')][0]
        made = base64.urlsafe_b64encode(hashlib.sha256(sent['code_verifier'].encode()).digest()).decode().rstrip('=')
        self.assertEqual(made, self.hence.authorize['code_challenge'])
        self.assertGreaterEqual(len(sent['code_verifier']), 43)


class Rendering(unittest.TestCase):
    def test_unread_figures(self):
        self.assertEqual((render.pct(None), render.money(None), render.price(None), render.text('')), ('n/a',) * 4)
        self.assertEqual((render.pct(0), render.pct(-1.234), render.money(1850000000.0), render.price(0.00001234)),
                         ('+0.00%', '-1.23%', '$1.85B', '1.234e-05'))
        self.assertEqual(render.pct(True), 'n/a')               # a boolean is not a figure
        self.assertEqual((render.count(4.0), render.count(3), render.count(None), render.count(True)), ('4', '3', 'n/a', 'n/a'))

    def test_an_incomplete_price_history_says_so(self):
        text = render.thesis({'title': 'T', 'author': '@a', 'topic': 'x', 'url': 'u', 'performance': {
            'period_days': 90, 'from': 'a', 'to': 'b', 'return_pct': None, 'benchmark': 'BTC', 'benchmark_return_pct': 1.0,
            'max_drawdown_pct': None, 'complete': False, 'holdings_left_out': 2}})
        self.assertIn('n/a', text)
        self.assertIn('incomplete: 2 holdings', text)
        self.assertIn('Price history: n/a', render.thesis({'title': 'T', 'url': 'u', 'performance': None}))

    def test_a_tool_newer_than_this_release_prints_whole(self):
        self.assertEqual(json.loads(render.show('some_new_tool', {'a': 1})), {'a': 1})


class ViewsMatchTheServer(unittest.TestCase):
    """Every view is fed the answer the server's own tool function produces from the test
    fixtures. A view that reads a field the server does not send shows up here as a missing
    fact, not later as a wrong sentence on someone's screen."""

    def setUp(self):
        self.up = StubUpstream(standard_routes())

    def test_every_tool_the_server_lists_has_a_view_or_prints_whole(self):
        for t in tools.TOOLS + tools.ACCOUNT_TOOLS:
            self.assertIn(t['name'], render.VIEWS, '%s has no view: add one, or accept JSON on purpose here' % t['name'])

    def test_account(self):
        text = render.account(real_account_answer('ivan'))
        self.assertIn('Signed in as @ivan', text)
        self.assertIn('https://app.hence.markets/u/ivan', text)
        self.assertIn('This connection may: account:read', text)
        none = render.account(real_account_answer(None))
        self.assertIn('Signed in to a Hence account', none)
        self.assertIn('has not claimed a username yet', none)       # the server's own note, printed as it came
        self.assertNotIn('@', none)

    def test_my_theses_thesis_and_portfolio(self):
        from .test_my_account import BASE, DETAIL, PERF, PORTFOLIO, ROW, App
        class Account:
            def __init__(self, app):
                self.app = app
            def get(self, path, query=None):
                return self.app.get('grant', path, query)
        app = App({BASE + '/theses': {'theses': [ROW], 'total': 5, 'snapshot': 's', 'next_offset': 1, 'unread': 2},
                   BASE + '/theses/' + T1: DETAIL, BASE + '/theses/%s/performance' % T1: PERF, BASE + '/portfolio': PORTFOLIO})
        listed = render.show('list_my_theses', tools.list_my_theses({}, None, Account(app)))
        for said in ('Overbuilt', '[private, active]', 'https://app.hence.markets/t/' + T1, '--cursor', 'not complete'):
            self.assertIn(said, listed)
        one = render.show('get_my_thesis', tools.get_my_thesis({'thesis_id': T1}, None, Account(app)))
        for said in ('[private, active]', 'Overbuilt', 'xyz:NVDA', '-6.86%'):
            self.assertIn(said, one)
        held = render.show('get_my_portfolio', tools.get_my_portfolio({}, None, Account(app)))
        for said in ('xyz:NVDA', 'short', 'not complete: could not read 0x2222…2222 on Entropy', '$12.50', '$4.20K', 'not the value now',
                     'Not included (this is not the whole portfolio):', '  - spot token balances'):
            self.assertIn(said, held)
        dark = dict(PORTFOLIO, positions=dict(PORTFOLIO['positions'], positions=None), history=None, last_recorded_value=None, unavailable=['positions', 'history'])
        unknown = render.show('get_my_portfolio', tools.get_my_portfolio({}, None, Account(App({BASE + '/portfolio': dark}))))
        self.assertIn('Open perpetual positions: n/a (they could not be read)', unknown)
        self.assertIn('Trading results: n/a (they could not be read)', unknown)
        self.assertNotIn('none', unknown.split('unavailable')[0])          # unknown is never printed as "none"
        empty = dict(PORTFOLIO, positions=dict(PORTFOLIO['positions'], positions=[], complete=True, unread=[]),
                     history=dict(PORTFOLIO['history'], has_history=False))
        nothing = render.show('get_my_portfolio', tools.get_my_portfolio({}, None, Account(App({BASE + '/portfolio': empty}))))
        self.assertIn('Open perpetual positions: none', nothing)
        self.assertIn('Trading results: nothing recorded yet', nothing)

    def test_search_and_featured(self):
        found = tools.search_theses({'query': ''}, self.up)
        text = render.show('search_theses', found)
        for t in found['theses']:
            self.assertIn(t['title'], text)
            self.assertIn(t['url'], text)
        featured = tools.get_featured_theses({}, self.up)
        text = render.show('get_featured_theses', featured)
        for t in featured['theses']:
            self.assertIn(t['title'], text)
            if t.get('return_1m_pct') is not None:
                self.assertIn(render.pct(t['return_1m_pct']), text)

    def test_thesis(self):
        value = tools.get_thesis({'thesis_id': T1}, self.up)
        text = render.show('get_thesis', value)
        self.assertIn(value['title'], text)
        self.assertIn(value['url'], text)
        for h in value['holdings']:
            self.assertIn(h['symbol'], text)
        if isinstance(value.get('performance'), dict) and value['performance'].get('return_pct') is not None:
            self.assertIn(render.pct(value['performance']['return_pct']), text)

    def test_markets(self):
        value = tools.search_markets({'query': ''}, self.up)
        text = render.show('search_markets', value)
        for m in value['markets']:
            self.assertIn(m['symbol'], text)
            if m.get('price') is not None:
                self.assertIn(render.price(m['price']), text)


class Packaging(unittest.TestCase):
    """The plugin files and the skill: what an agent installs. They must point at the same
    server the code does, and name each other consistently, or the install succeeds and then
    nothing works."""
    ROOT = os.path.join(SRC, '..')

    def read(self, rel):
        with open(os.path.join(self.ROOT, rel), encoding='utf-8') as f:
            return f.read()

    def test_the_plugin_and_its_marketplace_agree(self):
        plugin = json.loads(self.read('.claude-plugin/plugin.json'))
        market = json.loads(self.read('.claude-plugin/marketplace.json'))
        self.assertEqual([p['name'] for p in market['plugins']], [plugin['name']])
        self.assertEqual(market['plugins'][0]['source'], './')
        self.assertTrue(market['owner']['name'] and plugin['description'] and plugin['version'] and plugin['author']['name'])
        self.assertNotRegex(plugin['name'], r'^(claude|anthropic|cc-plugin)')

    def test_the_plugin_points_at_the_server_the_code_points_at(self):
        servers = json.loads(self.read('.mcp.json'))['mcpServers']
        self.assertEqual(servers, {'hence': {'type': 'http', 'url': client.DEFAULT_SERVER}})
        from gateway import config
        self.assertEqual(client.DEFAULT_SERVER, 'https://mcp.hence.markets/mcp')
        with unittest.mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('HENCE_MCP_RESOURCE', None)
            self.assertEqual(config.resource(), client.DEFAULT_SERVER)

    def test_the_skill_names_only_tools_and_commands_that_exist(self):
        text = self.read('skills/hence/SKILL.md')
        front = text.split('---')[1]
        self.assertRegex(front, r'(?m)^name: hence$')
        description = re.search(r'(?m)^description: (.+)$', front).group(1)
        self.assertLessEqual(len(description), 1024)
        known = {t['name'] for t in tools.TOOLS + tools.ACCOUNT_TOOLS + tools.RESEARCH_TOOLS + tools.TRADE_TOOLS + tools.TRADING_TOOLS}
        for name in set(re.findall(r'`((?:search|get|propose|start|save|check|list|place)_[a-z_]+)`', text)):
            self.assertIn(name, known, name)
        self.assertIn(client.DEFAULT_SERVER, text)
        sub = {a.dest: a for a in main._parser()._subparsers._group_actions}['command'].choices
        for command in set(re.findall(r'(?m)^hence ([a-z]+)', text)):
            self.assertIn(command, sub, command)


class Source(unittest.TestCase):
    def files(self):
        out = {}
        for name in sorted(os.listdir(SRC)):
            if name.endswith('.py'):
                with open(os.path.join(SRC, name), encoding='utf-8') as f:
                    out[name] = f.read()
        return out

    def test_standard_library_only(self):
        # decimal: an amount of money sent from an agent wallet is never a float (hence_cli/wallet.py)
        allowed = {'argparse', 'base64', 'decimal', 'hashlib', 'hmac', 'http', 'json', 'os', 're', 'secrets', 'sys', 'threading', 'time', 'urllib',
                   'webbrowser'}
        for name, text in self.files().items():
            for mod in re.findall(r'^\s*(?:import|from)\s+([A-Za-z_][\w]*)', text, re.M):
                self.assertIn(mod, allowed, '%s imports %s' % (name, mod))

    def test_only_the_command_prints_and_never_a_credential(self):
        for name, text in self.files().items():
            if name != 'main.py':
                self.assertNotRegex(text, r'^\s*print\(', name)
        for line in self.files()['main.py'].splitlines():
            if 'print(' in line:
                self.assertNotRegex(line, r'token|verifier|secret', line)

    def test_the_network_is_reached_in_one_place(self):
        # through one opener that never follows a redirect: urllib's default would re-send the person's
        # credential to wherever a Location points, another host or plain http included
        hits = [name for name, text in self.files().items() if '_OPENER.open(' in text]
        self.assertEqual(hits, ['client.py'])
        self.assertEqual([name for name, text in self.files().items() if 'urlopen(' in text], [])
        client = self.files()['client.py']
        self.assertIn('def redirect_request(self, req, fp, code, msg, headers, newurl):\n        return None', client)
        self.assertIn('_OPENER = urllib.request.build_opener(_NoRedirect)', client)


if __name__ == '__main__':
    unittest.main()
