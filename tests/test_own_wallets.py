"""Wallets Hence runs: the second kind of agent wallet (get_own_wallet, create_own_wallet,
set_own_wallet_trading, send_from_own_wallet, and `hence wallet` when no key file holds a wallet).

The agent holds no key. Hence's server signs for the wallet inside rules its wallet provider
enforces, so these tools carry nothing to sign and can be listed for a chat. What these pin, in
the order a mistake would cost money:

  * a step whose answer was lost is "unknown", and is never said or printed as done (or as failed);
  * a figure that was not read stays null, and is never said or printed as a zero;
  * every call is keyless: no body ever carries public_key (which would pick the other kind), and
    an answer carrying a request to sign is refused whole;
  * a keyless answer without `kind: hence` means this Hence does not run these wallets: a fact,
    never mistaken for a wallet, and any failure to read it is a failure, never "not offered";
  * behind its own strict switch, on top of agent wallets; off, everything lists and answers
    exactly as before, and a key-file wallet keeps working exactly as before.
"""
import copy
import io
import json
import os
import re
import tempfile
import unittest
from unittest import mock

from gateway import appauth, config, protocol, shape, tools
from hence_cli import main, render, wallet
from hence_cli.store import Store

from .support import StubUpstream, standard_routes
from .test_account import GRANT, TOKEN, modern
from .test_agent_wallets import NAMES as KEY_FILE_TOOLS, WALLETS_ON, Hence, T
from .test_cli import SERVER

RUN_ON = dict(WALLETS_ON, HENCE_MCP_WALLETS_RUN_BY_HENCE='1')
OWN_TOOLS = ['get_own_wallet', 'create_own_wallet', 'set_own_wallet_trading', 'send_from_own_wallet']
SCOPES = ['account:read', 'portfolio:read', 'trades:place']
ADDRESS = '0x' + 'b2' * 20
HOME = ['0x12ab-cd34']
LIMITS = {'max_order_usd': 50, 'daily_usd': 200, 'max_leverage': 3, 'max_slippage_pct': 1, 'days': 7}


def step(kind, status='done', **over):
    s = {'action_id': 'st_%s' % kind, 'kind': kind, 'what': {
        'approve_key': 'Approved Hence\'s trading key for this wallet.', 'approve_fee': 'Approved Hence\'s fee of up to 0.04%.',
        'set_mode': 'Switched the account to unified mode.', 'move_sides': 'Moved $40.00 to the perpetuals side.',
        'send': 'Sent $25.00 to 0x12ab-cd34.'}[kind], 'status': status, 'problem': None, 'what_now': None}
    s.update(over)
    return s


def ready(**over):
    w = {'status': 'ready', 'kind': 'hence', 'address': ADDRESS, 'balance_usd': 120.5, 'can_send_usd': 120.5,
         'positions': [{'market_id': 'perp:BTC', 'side': 'long', 'size': 0.001, 'entry_price': 93000.0, 'value_usd': 93.1, 'unrealized_pnl_usd': 0.1}],
         'account_mode': 'unified', 'trading': 'off', 'stopped_by_person': False, 'limits': None, 'home': list(HOME),
         'how_to_fund': 'The person sends USDC to `address` in Hence: Add funds, then Transfer.',
         'how_to_send': 'Money goes back only to the person\'s own wallets on Hence.', 'recent': [step('set_mode')]}
    w.update(over)
    return w


# What the app answers for no wallet, and for one it is still making or could not confirm, key for key (an earlier
# copy here carried figures and a home the app never sends for a wallet that is not there).
NONE = {'status': 'none', 'kind': 'hence', 'address': None, 'how_to': 'Ask for it to be made: only when the person asked for a separate wallet.'}
CREATING = {'status': 'creating', 'kind': 'hence', 'address': None, 'problem': None, 'how_to': 'The wallet is not made yet. Ask for it to be made again.'}
NOT_CONFIRMED = ('Hence made a wallet for this agent and could not confirm that it signs what it should and refuses everything else. It is not '
                 'used and has no address here, so nothing can be sent to it.')
ON_LIMITS = {'max_order_usd': 50.0, 'daily_usd': 200.0, 'max_leverage': 3, 'max_slippage_pct': 1.0, 'expires_at': '2026-12-17T00:00:00+00:00'}
TURNED_ON = {'ok': True, 'problems': [], 'requests': [], 'steps': [step('approve_key'), step('approve_fee')], 'trading': 'active'}
SENT = {'ok': True, 'problems': [], 'requests': [], 'steps': [step('send')]}
# what an app with its switch off answers a request with no key (today's answer to a missing key)
NO_KEY = {'ok': False, 'requests': [], 'problems': [{'field': 'public_key', 'problem': 'The public key must be a P-256 key.'}]}


class App:
    def __init__(self, answers=None, scopes=SCOPES):
        self.answers, self.scopes, self.sent = dict(answers or {}), list(scopes), []

    def connection(self, token):
        return {'grant': GRANT, 'scopes': self.scopes, 'client_name': 'Example Agent'}

    def wallet(self, grant, op, payload):
        self.sent.append((op, json.loads(json.dumps(payload))))
        said = self.answers[op]
        if isinstance(said, BaseException):
            raise said
        return copy.deepcopy(said)

    def forget(self, token):
        pass


class Case(unittest.TestCase):
    env = RUN_ON

    def setUp(self):
        patcher = mock.patch.dict(os.environ, self.env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.up = StubUpstream(standard_routes())

    def listed(self):
        _, out = protocol.handle(*modern('tools/list', None, {'authorization': 'Bearer ' + TOKEN}), self.up, auth=App())
        return out['result']['tools']

    def call(self, name, arguments=None, app=None):
        self.status, out, extra = protocol.handle_full(*modern('tools/call', {'name': name, 'arguments': arguments or {}},
                                                               {'authorization': 'Bearer ' + TOKEN}, name), self.up, auth=app)
        self.headers = extra or {}
        return out if not isinstance(out, dict) or 'result' not in out else out['result']

    def value(self, *a, **k):
        result = self.call(*a, **k)
        self.assertEqual((self.status, result['isError']), (200, False), result)
        self.assertEqual(json.loads(result['content'][0]['text']), result['structuredContent'])
        return result['structuredContent']

    def refusal(self, *a, **k):
        result = self.call(*a, **k)
        self.assertEqual(self.status, 200)
        self.assertIs(result['isError'], True, result)
        return result['content'][0]['text']


class BehindItsOwnSwitch(Case):
    def test_the_switch_is_strict_and_sits_on_top_of_agent_wallets(self):
        self.assertTrue(config.wallets_run_by_hence())
        for off in ({'HENCE_MCP_WALLETS_RUN_BY_HENCE': '0'}, {'HENCE_MCP_WALLETS_RUN_BY_HENCE': 'true'}, {'HENCE_MCP_WALLETS_RUN_BY_HENCE': ''},
                    {'HENCE_MCP_WALLETS': '0'}, {'HENCE_MCP_TRADING': '0'}, {'HENCE_MCP_ACCOUNTS': '0'}, {'HENCE_MCP_GATEWAY_SECRET': 'short'}):
            with mock.patch.dict(os.environ, off):
                self.assertFalse(config.wallets_run_by_hence(), off)
                for name in OWN_TOOLS:
                    self.assertIsNone(tools.find(name), (off, name))
                    self.assertNotIn(name, [t['name'] for t in tools.listed()])
        with mock.patch.dict(os.environ, {'HENCE_MCP_WALLETS_RUN_BY_HENCE': '0'}):
            app = App({'read': ready()})
            self.assertEqual(self.call('get_own_wallet', {}, app=app)['error']['message'], 'Unknown tool: get_own_wallet')
            self.assertEqual(app.sent, [])

    def test_off_everything_lists_and_says_exactly_what_it_did_before(self):
        with mock.patch.dict(os.environ, {'HENCE_MCP_WALLETS_RUN_BY_HENCE': '0'}):
            before = (json.dumps(self.listed()), protocol.instructions(), protocol.resource_metadata())
        os.environ.pop('HENCE_MCP_WALLETS_RUN_BY_HENCE')
        self.assertEqual((json.dumps(self.listed()), protocol.instructions(), protocol.resource_metadata()), before)
        self.assertNotIn('own_wallet', before[0] + before[1])

    def test_on_the_four_are_listed_last_and_the_key_file_tools_stay_unlisted(self):
        names = [t['name'] for t in self.listed()]
        self.assertEqual(names[-6:], ['get_trading_status', 'place_trade'] + OWN_TOOLS)
        self.assertEqual([t['name'] for t in tools.OWN_WALLET_TOOLS], OWN_TOOLS)
        for name in KEY_FILE_TOOLS:
            self.assertNotIn(name, names)
            self.assertIsNotNone(tools.find(name))                     # still answered for the command line's key-file wallet
        self.assertIn('create_own_wallet makes one', protocol.instructions())
        self.assertIn('only to the person\'s own wallets on Hence', protocol.instructions())

    def test_they_take_the_permission_agent_trading_takes(self):
        self.assertEqual({t['scope'] for t in tools.OWN_WALLET_TOOLS}, {'trades:place'})
        app = App({'read': ready()}, scopes=['account:read', 'trades:propose'])
        self.call('get_own_wallet', {}, app=app)
        self.assertEqual(self.status, 403)
        self.assertIn('scope="trades:place"', self.headers['WWW-Authenticate'])
        self.assertEqual(app.sent, [])
        listed = {t['name']: t for t in self.listed()}
        for name in OWN_TOOLS:
            self.assertEqual(listed[name]['securitySchemes'], [{'type': 'oauth2', 'scopes': ['trades:place']}])
            self.assertNotIn('scope', listed[name])

    def test_what_each_one_declares(self):
        by = {t['name']: t['annotations'] for t in tools.OWN_WALLET_TOOLS}
        self.assertEqual({n: (a['readOnlyHint'], a['destructiveHint'], a['idempotentHint']) for n, a in by.items()}, {
            'get_own_wallet': (True, False, True), 'create_own_wallet': (False, False, True),
            'set_own_wallet_trading': (False, False, True),
            # a send cannot be undone, and asking twice sends twice: there is no id to reach the same send by
            'send_from_own_wallet': (False, True, False)})
        for t in tools.OWN_WALLET_TOOLS:
            self.assertNotIn('public_key', json.dumps(t['inputSchema']))
            self.assertIs(t['inputSchema']['additionalProperties'], False)
            self.assertNotIn('anyOf', json.dumps(t['inputSchema']))
        # every other tool keeps its annotations: idempotent stays the default
        for t in tools.TOOLS + tools.ACCOUNT_TOOLS + tools.TRADING_TOOLS + tools.WALLET_TOOLS:
            self.assertIs(t['annotations']['idempotentHint'], True, t['name'])

    def test_words_the_public_reads_may_not_use_belong_to_signed_in_tools_only(self):
        """The public reads may not be named for trading, sending or creating (test_tools pins that on TOOLS).
        A wallet tool needs some of those words, so the rule is extended here on purpose: with every switch
        on, exactly these listed tools carry one, and each needs a connection with its own permission."""
        forbidden = re.compile(r'(trade|order|buy|sell|withdraw|transfer|send|deposit|fund|create|approve|sign)')
        with mock.patch.dict(os.environ, {'HENCE_MCP_TRADES': '1', 'HENCE_MCP_RESEARCH': '1'}):
            carrying = [t for t in tools.listed() if forbidden.search(t['name'])]
        self.assertEqual([t['name'] for t in carrying], ['propose_trade', 'get_trade_proposals', 'place_trade', 'create_own_wallet',
                                                         'send_from_own_wallet'])
        for t in carrying:
            self.assertTrue(t.get('scope'), t['name'])

    def test_the_descriptions_say_who_runs_it_and_where_money_goes(self):
        by = {t['name']: t['description'] for t in tools.OWN_WALLET_TOOLS}
        for name in ('get_own_wallet', 'create_own_wallet'):
            for said in ('Hence runs this wallet for this agent and you hold no key for it', 'It holds only what the person sent to it',
                         'money leaves it only towards the person\'s own wallets on Hence', 'the person can bring it home from Hence at any time'):
                self.assertIn(said, by[name], (name, said))
        self.assertIn('A null figure was not read: it is not zero', by['get_own_wallet'])
        self.assertIn('never say it was done', by['get_own_wallet'])
        self.assertIn('only when the person asked for a separate wallet', by['create_own_wallet'])
        for said in ('there is nothing for you to sign', 'Hence refuses any order outside the limits', 'limits the person agreed to',
                     '"unknown" is not known to have happened, never done'):
            self.assertIn(said, by['set_own_wallet_trading'], said)
        for said in ('PERSON\'S own wallets on Hence, and nowhere else', 'cannot be undone', 'only when the person asked for it',
                     'never sent and never failed', 'bring the money home themselves, from Hence, at any time'):
            self.assertIn(said, by['send_from_own_wallet'], said)
        for t in tools.OWN_WALLET_TOOLS:
            # a chat has no command line and no key: nothing here sends it to either
            self.assertNotRegex(t['description'] + t['unread'], r'hence wallet|sign_agent_wallet_request|public_key|key file')
        # an answer lost on a send or a trading change is not known, never "nothing was sent"
        self.assertEqual(tools.OWN_WALLET_TOOLS[3]['unread'], 'Hence did not confirm that. Not known whether it was sent: read the wallet before asking again.')
        self.assertNotIn('Nothing was', tools.OWN_WALLET_TOOLS[2]['unread'])


class KeylessCalls(Case):
    def test_no_call_ever_carries_a_key(self):
        app = App({'read': ready(), 'create': ready(), 'trading': TURNED_ON, 'trading-off': {'ok': True, 'stopped': True}, 'send': SENT})
        self.value('get_own_wallet', {}, app=app)
        self.value('create_own_wallet', {}, app=app)
        self.value('set_own_wallet_trading', {'limits': LIMITS}, app=app)
        self.value('set_own_wallet_trading', {'on': False}, app=app)
        self.value('send_from_own_wallet', {'amount_usd': 25}, app=app)
        self.value('send_from_own_wallet', {'all': True, 'to': '0x12AB-cd34'}, app=app)
        self.assertEqual(app.sent, [('read', {}), ('create', {}), ('trading', {'limits': LIMITS}), ('trading-off', {}), ('send', {'amount': 25}),
                                    ('send', {'amount': 'all', 'to': '0x12ab-cd34'})])
        self.assertNotIn('public_key', json.dumps(app.sent))

    def test_a_key_or_any_other_unknown_argument_is_refused_and_nothing_is_sent(self):
        app = App({'read': ready(), 'trading': TURNED_ON, 'send': SENT})
        for name, arguments in (
            ('get_own_wallet', {'public_key': 'AAAA'}), ('create_own_wallet', {'public_key': 'AAAA'}),
            ('set_own_wallet_trading', {}), ('set_own_wallet_trading', {'limits': {'max': 1}}), ('set_own_wallet_trading', {'on': False, 'limits': {}}),
            ('set_own_wallet_trading', {'limits': LIMITS, 'public_key': 'AAAA'}),
            ('send_from_own_wallet', {}), ('send_from_own_wallet', {'amount_usd': 0}), ('send_from_own_wallet', {'amount_usd': '25'}),
            ('send_from_own_wallet', {'amount_usd': 25, 'all': True}), ('send_from_own_wallet', {'all': False}),
            ('send_from_own_wallet', {'amount_usd': 25, 'to': '0x' + '12' * 20}), ('send_from_own_wallet', {'amount_usd': 25, 'to': 'alice.eth'}),
            ('send_from_own_wallet', {'amount_usd': 25, 'destination': '0x12ab-cd34'}), ('send_from_own_wallet', {'amount_usd': 25, 'public_key': 'AAAA'}),
        ):
            self.refusal(name, arguments, app=app)
        self.assertEqual(app.sent, [])

    def test_the_handlers_cannot_send_a_key_even_by_mistake(self):
        with self.assertRaises(ValueError):
            tools._own_wallet_call(None, 'read', {'public_key': 'AAAA'}, shape.own_wallet)


class TheWalletAsItStands(Case):
    def read(self, answer):
        return self.value('get_own_wallet', {}, app=App({'read': answer}))

    def test_a_ready_wallet_is_passed_on(self):
        out = self.read(ready())
        self.assertEqual({k: out[k] for k in ready()}, ready())
        self.assertIn('set_own_wallet_trading turns it on', out['next'])
        self.assertIn('Money leaves this wallet only towards the person\'s own wallets on Hence', out['next'])
        on = self.read(ready(trading='active', limits=ON_LIMITS))
        self.assertIn('Trading is on for this wallet: place_trade places orders from it within `limits`.', on['next'])

    def test_a_figure_that_was_not_read_stays_unread_and_only_a_real_zero_is_empty(self):
        out = self.read(ready(balance_usd=None, can_send_usd=None, positions=None, account_mode=None))
        self.assertEqual((out['balance_usd'], out['can_send_usd'], out['positions'], out['account_mode']), (None, None, None, None))
        self.assertIn('A null figure was not read and is not zero.', out['next'])
        self.assertNotIn('holds no money', out['next'])
        empty = self.read(ready(balance_usd=0, can_send_usd=0, positions=[]))
        self.assertIn('The wallet holds no money. Only the person can add some', empty['next'])

    def test_none_and_creating_say_what_to_do(self):
        out = self.read(NONE)
        self.assertEqual((out['status'], out['address'], out['how_to']), ('none', None, NONE['how_to']))
        self.assertIn('create_own_wallet makes one', out['next'])
        for key in ('balance_usd', 'home', 'problem'):
            self.assertNotIn(key, out)                                         # nothing held is said for a wallet that is not there
        making = self.read(CREATING)
        self.assertIn('Hence is still making the wallet', making['next'])
        self.assertNotIn('problem', making)
        # one Hence made and could not confirm is never "still being made": the app's own sentence is passed on
        failed = self.read(dict(CREATING, problem=NOT_CONFIRMED))
        self.assertEqual((failed['status'], failed['address'], failed['problem']), ('creating', None, NOT_CONFIRMED))
        self.assertIn('could not confirm it is safe to use', failed['next'])
        self.assertIn('Never give anyone an address for it', failed['next'])
        self.assertNotIn('still making', failed['next'])

    def test_stopped_and_unknown_steps_are_said(self):
        stopped = self.read(ready(stopped_by_person=True))
        self.assertIn('Only they can allow it again', stopped['next'])
        lost = self.read(ready(recent=[step('send', 'unknown', problem='Hyperliquid\'s answer was lost.')]))
        self.assertEqual(lost['recent'][0]['status'], 'unknown')
        self.assertIn('Never say it was done or that it failed', lost['next'])

    def test_an_answer_that_cannot_be_read_is_refused_whole(self):
        bad = [ready(status='frozen'), ready(address='0x12…abcd'), ready(address='0x' + 'B2' * 20), ready(balance_usd='120'), ready(balance_usd=True),
               ready(trading='maybe'), ready(stopped_by_person='no'), ready(trading='active', limits=None), ready(limits={'max_order_usd': 50}),
               ready(account_mode='cross'), ready(home=['0x' + '12' * 20]), ready(home='0x12ab-cd34'), ready(home=None),
               ready(positions=[{'market_id': 'perp:BTC', 'side': 'long'}]), ready(how_to_fund=''),
               ready(recent=[step('send', 'done_maybe')]), ready(recent=[dict(step('send'), kind='withdraw')]),
               ready(recent=[{k: v for k, v in step('send').items() if k != 'problem'}]), dict(NONE, address=ADDRESS), dict(NONE, home=['nope']),
               dict(CREATING, address=ADDRESS)]
        bad += [{k: v for k, v in ready().items() if k != missing} for missing in ready() if missing not in ('status', 'kind')]
        for answer in bad:
            said = self.refusal('get_own_wallet', {}, app=App({'read': answer}))
            self.assertEqual(said, 'Hence gave an answer that could not be read (own wallet). The wallet was not read. Please try again shortly.', answer)

    def test_no_kind_hence_means_this_hence_does_not_run_them(self):
        for answer in (NO_KEY, dict(ready(), kind=None), {k: v for k, v in ready().items() if k != 'kind'}, dict(ready(), kind='key')):
            for name in ('get_own_wallet', 'create_own_wallet'):
                self.assertEqual(self.refusal(name, {}, app=App({'read': answer, 'create': answer})), tools.NOT_RUN_HERE, answer)
        # "does not run them" is read from the answer's own shape and from nothing else: a refusal the app WROTE is
        # its own sentence, passed on as it is (an account in a mode Hence does not send from is not "not offered")
        mode = appauth.Refused(409, 'portfolio_margin', 'This wallet\'s Hyperliquid account is in portfolio margin. Nothing was changed.')
        for name, op, arguments in (('set_own_wallet_trading', 'trading', {'limits': LIMITS}), ('send_from_own_wallet', 'send', {'amount_usd': 5})):
            self.assertEqual(self.refusal(name, arguments, app=App({op: mode})), str(mode))
        self.assertEqual(shape.own_wallet(dict(ready(), account_mode='portfolio'))['account_mode'], 'portfolio')
        self.assertIsNone(shape.own_wallet(dict(ready(), account_mode='cross')))
        # the command line reads the server's sentence by its start: the two must not drift apart
        self.assertTrue(tools.NOT_RUN_HERE.startswith(main.NOT_RUN_HERE))

    def test_what_hence_refuses_or_does_not_answer(self):
        said = self.refusal('set_own_wallet_trading', {'limits': LIMITS},
                            app=App({'trading': appauth.Refused(409, 'stopped_by_person', 'The person stopped this agent\'s trading in Hence.')}))
        self.assertEqual(said, 'The person stopped this agent\'s trading in Hence.')
        said = self.refusal('send_from_own_wallet', {'amount_usd': 25}, app=App({'send': appauth.Unavailable('Hence could not be reached (TimeoutError)')}))
        self.assertEqual(said, 'Hence could not be reached (TimeoutError). Hence did not confirm that. Not known whether it was sent: read the wallet '
                               'before asking again. Please try again shortly.')
        self.assertNotIn('Nothing was sent', said)


class WhatHenceDid(Case):
    def test_done_is_said_only_when_every_step_is(self):
        on = self.value('set_own_wallet_trading', {'limits': LIMITS}, app=App({'trading': TURNED_ON}))
        self.assertEqual((on['ok'], on['trading'], [s['status'] for s in on['steps']]), (True, 'active', ['done', 'done']))
        self.assertIn('Done: trading is on', on['next'])
        lagging = shape.own_wallet_steps(dict(TURNED_ON, trading='waiting_for_wallet'))
        self.assertIn('trading is not on yet (waiting_for_wallet)', lagging['next'])
        self.assertIn('Do not say it is on', lagging['next'])
        sent = self.value('send_from_own_wallet', {'amount_usd': 25}, app=App({'send': SENT}))
        self.assertEqual(sent['steps'][0]['what'], 'Sent $25.00 to 0x12ab-cd34.')
        self.assertNotIn('trading', sent)

    def test_done_is_never_said_over_part_of_what_was_asked(self):
        # every step listed happened and the app says it is not the whole of it: "done" over that reads as all of it
        short = {'ok': False, 'requests': [], 'steps': [step('send')], 'sent_usd': '25.00',
                 'problems': [{'field': 'amount', 'problem': 'Only $25.00 was sent: the rest was not there to send.'}]}
        out = self.value('send_from_own_wallet', {'all': True}, app=App({'send': short}))
        self.assertEqual((out['ok'], out['sent_usd'], out['steps'][0]['status']), (False, '25.00', 'done'))
        self.assertTrue(out['next'].startswith('Only part of it was sent'), out['next'])
        self.assertNotIn('Done', out['next'])
        half = shape.own_wallet_steps({'ok': False, 'requests': [], 'steps': [step('set_mode')], 'trading': 'off',
                                       'problems': [{'field': 'wallet', 'problem': 'Hyperliquid does not show it yet.'}]})
        self.assertTrue(half['next'].startswith('Only part of what was asked happened'), half['next'])
        # what the app adds to a send is passed on only when it reads as what it should be
        kept = 'Hyperliquid takes $1.00 from the sender for the first transfer to a wallet that is new to it, so $1.00 was kept back for that.'
        out = shape.own_wallet_steps(dict(SENT, sent_usd='24.00', note=kept), sending=True)
        self.assertEqual((out['sent_usd'], out['note']), ('24.00', kept))
        self.assertIn('and what `note` says', out['next'])
        for bad in (24, '24', '24.000', '-1.00', 'all'):
            self.assertNotIn('sent_usd', shape.own_wallet_steps(dict(SENT, sent_usd=bad), sending=True), bad)
        self.assertNotIn('note', shape.own_wallet_steps(dict(TURNED_ON, note=kept)))              # a send's, and nothing else's

    def test_an_unknown_step_is_never_done(self):
        lost = {'ok': True, 'problems': [], 'requests': [], 'steps': [step('send', 'unknown', problem='Hyperliquid\'s answer was lost.')]}
        out = self.value('send_from_own_wallet', {'amount_usd': 25}, app=App({'send': lost}))
        self.assertEqual(out['steps'][0]['status'], 'unknown')
        self.assertTrue(out['next'].startswith('Not known whether it was sent: read the wallet (get_own_wallet) before asking again.'), out['next'])
        self.assertNotIn('Done', out['next'])
        half = {'ok': False, 'problems': [], 'requests': [], 'steps': [step('approve_key'), step('approve_fee', 'unknown')], 'trading': None}
        out = shape.own_wallet_steps(half)
        self.assertTrue(out['next'].startswith('Not known whether every step happened.'))
        self.assertNotIn('Done', out['next'])
        self.assertIsNone(out['trading'])

    def test_a_refusal_says_why_and_what_did_happen(self):
        refused = {'ok': False, 'problems': [], 'requests': [], 'steps': [step('approve_key'), step('approve_fee', 'refused', problem='Hyperliquid refused it.')],
                   'trading': 'waiting_for_wallet'}
        self.assertIn('Only the steps marked done happened', shape.own_wallet_steps(refused)['next'])
        nothing = {'ok': False, 'requests': [], 'steps': [], 'problems': [{'field': 'amount', 'problem': 'Only $12.34 can be sent right now.'}]}
        out = shape.own_wallet_steps(nothing, sending=True)
        self.assertEqual((out['problems'][0]['problem'], out['next']), ('Only $12.34 can be sent right now.', 'Nothing was sent. Fix every problem and ask again.'))

    def test_an_answer_that_does_not_add_up_is_refused_whole(self):
        to_sign = dict(SENT, requests=[{'action_id': 'wa_1', 'kind': 'send', 'what': 'Send.', 'request': {}, 'expires_at': 'soon'}])
        for bad in (to_sign, dict(SENT, requests=None), {k: v for k, v in SENT.items() if k != 'requests'}, dict(SENT, steps=None),
                    dict(SENT, ok='yes'), dict(SENT, steps=[]),                                           # "ok" with nothing done
                    dict(SENT, problems=[{'field': 'to', 'problem': 'x'}]),                               # "ok" beside a problem
                    dict(SENT, steps=[step('send', 'refused')]),                                          # "ok" beside a refusal
                    dict(SENT, ok=False),                                                                # a refusal with no reason
                    dict(SENT, steps=[step('send', 'sent')]), dict(SENT, steps=[dict(step('send'), kind='withdraw')]),
                    dict(SENT, steps=[step('send')] * 11), dict(SENT, problems=[{'field': 'to'}]), None, [], 'ok'):
            self.assertIsNone(shape.own_wallet_steps(bad, sending=True), bad)
        self.assertIsNone(shape.own_wallet_steps(dict(TURNED_ON, trading='on')))
        said = self.refusal('send_from_own_wallet', {'amount_usd': 25}, app=App({'send': to_sign}))
        self.assertEqual(said, 'Hence gave an answer that could not be read (own wallet). Hence did not confirm that. Not known whether it was sent: '
                               'read the wallet before asking again. Please try again shortly.')


# ── the command ──────────────────────────────────────────────────────────────────────────────

class Both(Hence):
    """The Hence app behind the real gateway, with both kinds: a body with public_key reaches the key-file wallet
    (test_agent_wallets.Hence), and a body without one the wallet Hence runs for this connection."""

    def __init__(self, offered=True):
        super().__init__()
        self.offered, self.own, self.keyless = offered, None, []
        self.own_balance, self.lose_send, self.read_fails = 120.5, False, None

    def _own_view(self):
        if self.own is None:
            return copy.deepcopy(NONE)
        return ready(balance_usd=self.own_balance, can_send_usd=self.own_balance, trading=self.own['trading'],
                     limits=dict(ON_LIMITS) if self.own['trading'] == 'active' else None, recent=list(self.own['recent'][-10:]))

    def wallet(self, grant, op, body):
        if 'public_key' in body:
            return super().wallet(grant, op, body)
        self.keyless.append((op, json.loads(json.dumps(body))))
        if not self.offered:
            return copy.deepcopy(NO_KEY)
        if op == 'read':
            if self.read_fails:
                raise self.read_fails
            return self._own_view()
        if op == 'create':
            self.own = self.own or {'trading': 'off', 'recent': [step('set_mode')]}
            return self._own_view()
        if self.own is None:
            raise appauth.Refused(409, 'no_wallet', 'This agent has no wallet Hence runs for it.')
        if op == 'trading-off':
            was = self.own['trading'] != 'off'
            self.own['trading'] = 'off'
            return {'ok': True, 'stopped': was}
        if op == 'trading':
            steps = [step('approve_key'), step('approve_fee')]
            self.own['trading'] = 'active'
            self.own['recent'] += steps
            return {'ok': True, 'problems': [], 'requests': [], 'steps': steps, 'trading': 'active'}
        if op == 'send':
            if body.get('to') not in (None,) + tuple(HOME):
                return {'ok': False, 'requests': [], 'steps': [], 'problems': [{'field': 'to', 'problem': 'Money goes only to the person\'s wallets.'}]}
            amount = self.own_balance if body['amount'] == 'all' else body['amount']
            if self.lose_send:
                return {'ok': True, 'problems': [], 'requests': [], 'steps': [step('send', 'unknown', what='Send $%.2f to 0x12ab-cd34.' % amount,
                                                                                    problem='Hyperliquid\'s answer was lost.')]}
            self.own_balance -= amount
            return {'ok': True, 'problems': [], 'requests': [], 'steps': [step('send', what='Sent $%.2f to 0x12ab-cd34.' % amount)]}
        raise AssertionError(op)


class Command(unittest.TestCase):
    env = RUN_ON

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.store = Store(os.path.join(self.dir.name, 'credentials.json'))
        self.store.update(SERVER, access_token=TOKEN, expires_at=None)
        self.keys = wallet.Keys(os.path.join(self.dir.name, 'wallet-keys.json'))
        self.app, self.up, self.slept = Both(), StubUpstream(standard_routes()), []
        patcher = mock.patch.dict(os.environ, self.env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def sender(self, url, method, headers, body, timeout):
        status_, out, extra = protocol.handle_full({k.lower(): v for k, v in headers.items()}, body, self.up, auth=self.app)
        return status_, json.dumps(out).encode(), {k.lower(): v for k, v in (extra or {}).items()}

    def cli(self, *argv, confirm=None):
        out, err = io.StringIO(), io.StringIO()
        code = main.run(list(argv), out=out, err=err, store=self.store, sender=self.sender, confirm=confirm, clock=lambda: T / 1000,
                        sleep=self.slept.append)
        return code, out.getvalue(), err.getvalue()

    def test_create_makes_a_wallet_hence_runs_and_no_key(self):
        code, out, err = self.cli('wallet', 'create')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.app.keyless, [('read', {}), ('create', {})])
        self.assertEqual(self.app.sent, [])                                       # nothing reached the key-file wallet
        self.assertFalse(os.path.exists(self.keys.path))                          # and no key was made
        self.assertIn(main.OWN_WALLET_SAID, err)
        self.assertNotIn('owned by the key', err)
        for said in ('Agent wallet %s  (Hence runs it: this terminal holds no key for it)' % ADDRESS, 'holds $120.50, of which $120.50 can be sent back',
                     'account mode: unified', 'trading: off', 'Money from it goes only to your wallets on Hence: 0x12ab-cd34'):
            self.assertIn(said, out, said)
        # asked again, it is the same wallet
        self.assertEqual(self.cli('wallet', 'create')[0], 0)
        self.assertEqual(self.app.keyless[-1], ('create', {}))
        code, out, err = self.cli('wallet')
        self.assertEqual((code, self.app.keyless[-1]), (0, ('read', {})))
        self.assertIn('Agent wallet ' + ADDRESS, out)

    def test_no_wallet_yet_says_so(self):
        code, out, err = self.cli('wallet')
        self.assertEqual((code, err), (0, ''))
        self.assertIn('Agent wallet: none. `hence wallet create` makes one', out)
        self.assertEqual(json.loads(self.cli('wallet', '--json')[1])['status'], 'none')
        for argv in (('wallet', 'trade', '--max-order', '50', '--daily', '200', '--yes'), ('wallet', 'send', '25', '--yes'), ('wallet', 'trade', '--off')):
            code, out, err = self.cli(*argv)
            self.assertEqual((code, out), (1, ''), argv)
            self.assertIn('This terminal has no agent wallet. `hence wallet create` makes one.', err)
        self.assertEqual([op for op, _ in self.app.keyless], ['read'] * 5)
        self.assertFalse(os.path.exists(self.keys.path))

    def test_a_wallet_hence_could_not_confirm_is_printed_as_not_used_and_nothing_is_asked_of_it(self):
        # one Hence made and could not confirm used to read "Hence is still making it", for ever
        self.app._own_view = lambda: dict(CREATING, problem=NOT_CONFIRMED)
        code, out, err = self.cli('wallet')
        self.assertEqual(code, 0)
        self.assertIn('Agent wallet: not used. ' + NOT_CONFIRMED, out)
        self.assertNotIn('still making', out)
        for argv in (('wallet', 'trade', '--max-order', '50', '--daily', '200', '--yes'), ('wallet', 'send', '25', '--yes')):
            code, out, err = self.cli(*argv)
            self.assertEqual((code, out), (1, ''), argv)
            self.assertIn(NOT_CONFIRMED + ' Nothing was done.', err)
        self.assertEqual({op for op, _ in self.app.keyless}, {'read'})
        self.app._own_view = lambda: dict(CREATING)
        self.assertIn('Hence is still making it', self.cli('wallet')[1])

    def test_a_send_that_only_partly_happened_is_not_a_success(self):
        self.cli('wallet', 'create')
        original = self.app.wallet
        short = {'ok': False, 'requests': [], 'steps': [step('send')], 'sent_usd': '25.00', 'to': HOME[0], 'note': None, 'kind': 'hence',
                 'problems': [{'field': 'amount', 'problem': 'Only $25.00 was sent: the rest was not there to send.'}]}
        self.app.wallet = lambda grant, op, body: copy.deepcopy(short) if op == 'send' else original(grant, op, body)
        code, out, err = self.cli('wallet', 'send', 'all', '--yes')
        self.assertEqual(code, 1)
        self.assertIn('Only $25.00 was sent: the rest was not there to send.', out)
        self.assertIn('hence: only part of it was sent.', err)
        # and what Hence says about a send that did happen is printed with it
        kept = 'Hyperliquid takes $1.00 from the sender for the first transfer to a wallet that is new to it, so $1.00 was kept back for that.'
        whole = dict(SENT, sent_usd='24.00', to=HOME[0], note=kept, kind='hence')
        self.app.wallet = lambda grant, op, body: copy.deepcopy(whole) if op == 'send' else original(grant, op, body)
        code, out, err = self.cli('wallet', 'send', 'all', '--yes')
        self.assertEqual(code, 0, err)
        self.assertIn(kept, out)

    def test_a_figure_that_was_not_read_prints_as_not_read(self):
        self.cli('wallet', 'create')
        self.app.own_balance = None
        self.app._own_view = lambda: ready(balance_usd=None, can_send_usd=None, positions=None, account_mode=None)
        code, out, err = self.cli('wallet')
        self.assertIn('holds n/a, of which n/a can be sent back', out)
        self.assertIn('account mode: n/a (not read)', out)
        self.assertIn('Positions: n/a (not read)', out)
        self.assertNotIn('$0.00', out)

    def test_trading_on_and_off_needs_no_signature_and_shows_each_step(self):
        self.cli('wallet', 'create')
        code, out, err = self.cli('wallet', 'trade', '--max-order', '50', '--daily', '200', confirm=lambda: True)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.app.keyless[-1], ('trading', {'limits': LIMITS}))
        self.assertIn('Turn on trading for this agent\'s own wallet: up to $50.00 an order, $200.00 in 24 hours', err)
        for said in ('What Hence did:', '[done] Approved Hence\'s trading key for this wallet.', '[done] Approved Hence\'s fee of up to 0.04%.',
                     'trading for this wallet: active'):
            self.assertIn(said, out, said)
        self.assertEqual((self.app.signed, self.slept), ([], []))
        code, out, err = self.cli('wallet', 'trade', '--off')
        self.assertEqual((code, self.app.keyless[-1]), (0, ('trading-off', {})))
        self.assertIn('Trading is off for this wallet.', out)
        code, out, err = self.cli('wallet', 'trade', '--max-order', '50', '--daily', '200', confirm=lambda: False)
        self.assertEqual((code, out, self.app.keyless[-1][0]), (1, '', 'read'))
        self.assertIn('Not turned on. To turn it on without being asked, add --yes.', err)

    def test_steps_taken_but_not_listed_yet_are_waited_for_and_never_said_as_on(self):
        self.cli('wallet', 'create')
        late = {'ok': True, 'problems': [], 'requests': [], 'steps': [step('approve_key'), step('approve_fee')], 'trading': 'waiting_for_wallet'}
        original = self.app.wallet

        def lagging(grant, op, body):
            return copy.deepcopy(late) if op == 'trading' else original(grant, op, body)
        self.app.wallet = lagging
        code, out, err = self.cli('wallet', 'trade', '--max-order', '50', '--daily', '200', '--yes')
        self.assertEqual((code, self.slept), (1, [2, 2, 2]))
        self.assertIn('trading for this wallet: waiting_for_wallet', out)
        self.assertNotIn('active', out)
        self.assertIn('trading is not on for this wallet yet', err)

    def test_a_send_goes_to_the_persons_wallet_and_asks_first(self):
        self.cli('wallet', 'create')
        code, out, err = self.cli('wallet', 'send', '25', confirm=lambda: False)
        self.assertEqual((code, out, self.app.keyless[-1][0]), (1, '', 'read'))
        self.assertIn('Send $25.00 from this agent\'s wallet to your wallet 0x12ab-cd34 on Hence.', err)
        self.assertIn('Not sent. To send without being asked, add --yes.', err)
        code, out, err = self.cli('wallet', 'send', '25', '--yes')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.app.keyless[-1], ('send', {'amount': 25}))
        self.assertIn('[done] Sent $25.00 to 0x12ab-cd34.', out)
        code, out, err = self.cli('wallet', 'send', 'all', '--to', '0x12AB-CD34', confirm=lambda: True)
        self.assertEqual((code, self.app.keyless[-1]), (0, ('send', {'amount': 'all', 'to': '0x12ab-cd34'})))
        self.assertIn('Send everything it can send ($95.50)', err)
        # an address in full is read as the tag of one of the person's wallets; anything else is refused before Hence is asked
        code, out, err = self.cli('wallet', 'send', '5', '--to', '0x12ab' + '00' * 16 + 'cd34', '--yes')
        self.assertEqual((code, self.app.keyless[-1]), (0, ('send', {'amount': 5, 'to': '0x12ab-cd34'})))
        asked = len(self.app.keyless)
        for argv in (('wallet', 'send', '5', '--to', '0x9999-0000', '--yes'), ('wallet', 'send', '5', '--to', 'alice.eth', '--yes'),
                     ('wallet', 'send', 'ten', '--yes'), ('wallet', 'send', '0', '--yes')):
            code, out, err = self.cli(*argv)
            self.assertEqual((code, out), (1, ''), argv)
            self.assertNotEqual(self.app.keyless[-1][0], 'send', argv)
        self.assertEqual([op for op, _ in self.app.keyless[asked:]], ['read'] * 4)
        self.assertIn('is not one of them. Nothing was sent.', self.cli('wallet', 'send', '5', '--to', '0x9999-0000', '--yes')[2])

    def test_a_lost_answer_is_unknown_never_done(self):
        self.cli('wallet', 'create')
        self.app.lose_send = True
        code, out, err = self.cli('wallet', 'send', '25', '--yes')
        self.assertEqual(code, 1)
        self.assertIn('[unknown] Send $25.00 to 0x12ab-cd34.', out)
        self.assertIn('Not known whether it happened: its answer was lost. `hence wallet` shows where the wallet stands.', out)
        self.assertNotIn('[done]', out)
        self.assertNotRegex(out, r'(?i)\bdone\b|\bsent \$')
        got = json.loads(self.cli('wallet', 'send', '25', '--yes', '--json')[1])
        self.assertEqual(got['steps'][0]['status'], 'unknown')
        self.assertIn('Not known whether it was sent', got['next'])

    def test_a_key_file_wallet_keeps_working_exactly_as_before(self):
        # a key made before (today's flow): the wallet Hence runs is never asked about, and the key is used as it was
        with mock.patch.dict(os.environ, {'HENCE_MCP_WALLETS_RUN_BY_HENCE': '0'}):
            self.assertEqual(self.cli('wallet', 'create')[0], 0)
        public = __import__('hence_cli.p256', fromlist=['public_key']).public_key(self.keys.get(SERVER))
        self.app.keyless.clear()
        code, out, err = self.cli('wallet', 'create')
        self.assertEqual((code, self.app.sent[-1]), (0, ('create', {'public_key': public})))
        self.assertIn('This wallet is owned by the key in %s and by nothing else.' % self.keys.path, err)
        self.assertIn('nobody can move the money in the wallet, not you and not Hence', err)
        self.assertNotIn(main.OWN_WALLET_SAID, err)
        for argv in (('wallet',), ('wallet', 'trade', '--off')):
            self.assertEqual(self.cli(*argv)[0], 0, argv)
        self.assertEqual(self.app.keyless, [])

    def test_a_hence_that_does_not_run_them_makes_a_key_file_wallet_as_before(self):
        self.app.offered = False
        code, out, err = self.cli('wallet', 'create')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.app.keyless, [('read', {})])
        public = __import__('hence_cli.p256', fromlist=['public_key']).public_key(self.keys.get(SERVER))
        self.assertEqual(self.app.sent, [('create', {'public_key': public})])
        self.assertIn('A key for this wallet was made and kept in %s.' % self.keys.path, err)
        self.assertIn('This wallet is owned by the key in %s and by nothing else.' % self.keys.path, err)

    def test_a_server_with_the_switch_off_is_today_exactly(self):
        with mock.patch.dict(os.environ, {'HENCE_MCP_WALLETS_RUN_BY_HENCE': '0'}):
            code, out, err = self.cli('wallet')
            self.assertEqual((code, err), (0, ''))
            self.assertIn('This terminal has no agent wallet. `hence wallet create` makes one: a Hyperliquid account only this agent trades', out)
            self.assertEqual(json.loads(self.cli('wallet', '--json')[1]), {'status': 'none', 'address': None})
            self.assertEqual(self.cli('wallet', 'create')[0], 0)
        self.assertEqual(self.app.keyless, [])                                    # the tool is not there: Hence was never asked keyless

    def test_a_read_that_fails_is_never_taken_for_not_offered(self):
        self.app.read_fails = appauth.Unavailable('Hence could not be reached (TimeoutError)')
        code, out, err = self.cli('wallet', 'create')
        self.assertEqual((code, out), (1, ''))
        self.assertIn('Hence could not be reached (TimeoutError). The wallet was not read.', err)
        self.assertFalse(os.path.exists(self.keys.path))                          # no key-file wallet made in its place
        self.assertEqual([op for op, _ in self.app.keyless], ['read'])
        self.assertEqual(self.app.sent, [])


class Rendered(unittest.TestCase):
    def test_an_unknown_step_is_never_printed_as_done_or_failed(self):
        for view in (render.own_wallet_steps({'ok': True, 'problems': [], 'steps': [step('send', 'unknown')]}),
                     render.own_wallet(dict(ready(), recent=[step('send', 'unknown')]))):
            self.assertIn('[unknown]', view)
            self.assertIn('Not known whether it happened', view)
            self.assertNotRegex(view, r'(?i)\[done\]|\bfailed\b|did not happen')

    def test_the_four_have_views(self):
        for name in OWN_TOOLS:
            self.assertIn(name, render.VIEWS)


class Documented(unittest.TestCase):
    def test_the_readme_has_the_switch_and_the_two_kinds(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'README.md'), encoding='utf-8') as f:
            text = ' '.join(f.read().split())
        for said in ('`HENCE_MCP_WALLETS_RUN_BY_HENCE`', 'Two kinds of agent wallet', 'A wallet Hence runs', 'A key-file wallet',
                     'The agent holds no key', 'only to the person\'s own wallets on Hence', 'bring it home from Hence at any time',
                     'its key file is the only thing that can move its money', 'not known whether it happened',
                     'asks Hence which kind it has before every `hence wallet` command', 'An agent has one wallet, of one kind',
                     'is never used and never has an address'):
            self.assertIn(said, text, said)
        for name in OWN_TOOLS:
            self.assertIn('`%s`' % name, text)
        # a public repository: nothing about where or how it is run
        section = text[text.index('Two kinds of agent wallet'):text.index('## Cards inside the chat')]
        self.assertNotRegex(section, r'(?i)\bVM\b|deploy|incident|docker|tunnel|cloudflare|ssh')


if __name__ == '__main__':
    unittest.main()
