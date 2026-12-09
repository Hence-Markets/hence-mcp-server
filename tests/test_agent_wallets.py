"""Agent wallets: an agent gets a Hyperliquid account of its own, holding only what was sent to
it (`hence wallet`, and the five tools behind it).

The wallet is owned by a key the command line makes and keeps, and by nothing else: the person
is not an owner, so a lost key file is money nobody can move, and that is said before any is
sent. Hence builds every request the wallet is asked to sign; the command line signs it. What these pin, in the
order a mistake would cost money:

  * the key signs three things and nothing else. A request for any other action, chain, field,
    fee, amount or destination is refused before a signature exists, and nothing is sent;
  * the key is never replaced, sent or printed: an unreadable key file is an error, never "no
    key", and the same key always reaches the same wallet;
  * the signer is right: RFC 6979's own vectors, and the signatures the Hence app's verifier
    accepts over the requests the app really builds (the same vectors are pinned in the app's
    tests, so the two repositories cannot drift apart unnoticed);
  * a failure is never a result: a balance that was not read stays null, "done" is said only
    for a request whose status is, and an answer that cannot be read is refused whole;
  * the tools exist only behind their own switch, and are never listed for a chat.
"""
import base64
import copy
import hashlib
import io
import json
import os
import stat
import tempfile
import unittest
from decimal import Decimal
from unittest import mock

from gateway import appauth, config, protocol, shape, tools
from hence_cli import main, p256, wallet
from hence_cli.client import CliError
from hence_cli.store import Store

from .support import StubUpstream, standard_routes
from .test_account import GRANT, TOKEN, modern
from .test_agent_trading import TRADING_ON, answer, order, status
from .test_cli import SERVER

WALLETS_ON = dict(TRADING_ON, HENCE_MCP_WALLETS='1')
SCOPES = ['account:read', 'portfolio:read', 'trades:place']
HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, '..', 'hence_cli')
NAMES = ['get_agent_wallet', 'create_agent_wallet', 'set_agent_wallet_trading', 'send_from_agent_wallet', 'sign_agent_wallet_request']

# RFC 6979, appendix A.2.5: the test key for P-256, and its signatures with SHA-256
RFC_KEY = int('C9AFA9D845BA75166B5C215767B1D6934E50C3DB36E89B127B8A622B120F6721', 16)
RFC_PUBLIC = (int('60FED4BA255A9D31C961EB74C6356D68C049B8923B61FA6CE669622E60F29FB6', 16),
              int('7903FE1008B8BC99A41AE9E95628BC64F2F1B20C2D7E9F5177A3C294D4462299', 16))
RFC_SIGNATURES = {
    b'sample': ('EFD48B2AACB6A8FD1140DD9CD45E81D69D2C877B56AAF991C34D0EA84EAF3716', 'F7CB1C942D657C41D436C7A1B6E29F65F3E900DBB9AFF4064DC4AB2F843ACDA8'),
    b'test': ('F1ABB023518351CD71D881567B1EA663ED3EFCF6C5132B354F28D3B0B7D38367', '019F4113742A2B14BD25926B49C649155F267E60D3814B4C0CC84250E46F0083'),
}
# The same key's public half as Privy registers it, and the three requests the Hence app builds for one wallet
# (app id, wallet id, request ids, times and addresses below), with what the command line signs for each. Made
# with the app's own builder and checked by the app's own verifier; the app's tests pin the same values
# (tests/test_agent_wallets.py there, `CommandLineVectors`).
GOLDEN_PUBLIC = 'MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEYP7UuiVanTHJYet0xjVtaMBJuJI7Yfps5mliLmDyn7Z5A/4QCLi8maQa6elWKLxk8vGyDC1+n1F3o8KU1EYimQ=='
T = 1765000000000
APP_ID = 'cm0testappid0000000000000'
A1, A2, A3 = '0x' + '11' * 20, '0x' + '22' * 20, '0x' + '33' * 20
GOLDEN = {
    'approve_key': ('5ad8212032ee142ec49d062c57c2d8400f51a6a23b728574bf5791bbb1b0150d',
                    'MEUCIQC1LFY9xCE+IPTBLpUyB9QpsedpVffttxK9R8AiSdQm0AIgC/aOdaoYvc3YxFaUOFZYDEr39jfMJeKCsaznJs4y3VQ='),
    'approve_fee': ('2d4fd2fdd20c20f6eb41fdda1b554c901f79730988908901c50b48ab31118ccd',
                    'MEQCIBRy0UjvjnuZUAZSQWRF2qdPpK+SePQvSwEnAfRVM6UmAiAIcquWt6ggSBfjLEm0tmqWLsQSwPtmq8LYVf37CygMzg=='),
    'send': ('e4365007c8946e3e49e5dbac0e9cac959ad96ac0cd4cd1548c5cc77aea3bdbc8',
             'MEYCIQDz0dOUETdjQ4QMbl87iOEWBBtOEK2kvyCsDuOhADYz6QIhALa/7LrzhBVPAYx83XA+MyE+xHSdGfvlBpKJAlZYlXyc'),
}

DOMAIN_FIELDS = [{'name': 'name', 'type': 'string'}, {'name': 'version', 'type': 'string'},
                 {'name': 'chainId', 'type': 'uint256'}, {'name': 'verifyingContract', 'type': 'address'}]
FIELDS = {
    'approve_key': ('HyperliquidTransaction:ApproveAgent', [('hyperliquidChain', 'string'), ('agentAddress', 'address'), ('agentName', 'string'), ('nonce', 'uint64')]),
    'approve_fee': ('HyperliquidTransaction:ApproveBuilderFee', [('hyperliquidChain', 'string'), ('maxFeeRate', 'string'), ('builder', 'address'), ('nonce', 'uint64')]),
    'send': ('HyperliquidTransaction:UsdSend', [('hyperliquidChain', 'string'), ('destination', 'string'), ('amount', 'string'), ('time', 'uint64')]),
}


def request_for(kind, message, action_id=None, wallet_id='wlt_golden', expires=T + 600000):
    """A request exactly as the Hence app builds it (agent_wallets.Privy.sign_request there)."""
    primary, fields = FIELDS[kind]
    typed = {'types': {'EIP712Domain': copy.deepcopy(DOMAIN_FIELDS), primary: [{'name': n, 'type': t} for n, t in fields]}, 'primary_type': primary,
             'domain': {'name': 'HyperliquidSignTransaction', 'version': '1', 'chainId': 42161, 'verifyingContract': '0x' + '0' * 40},
             'message': message}
    return {'url': 'https://api.privy.io/v1/wallets/%s/rpc' % wallet_id,
            'body': {'method': 'eth_signTypedData_v4', 'params': {'typed_data': typed}},
            'headers': {'privy-app-id': APP_ID, 'privy-idempotency-key': action_id or 'wa_golden_' + kind, 'privy-request-expiry': str(expires)}}


def golden(kind):
    return request_for(kind, {
        'approve_key': {'hyperliquidChain': 'Mainnet', 'agentAddress': A1, 'agentName': 'hence-agent-self', 'nonce': T},
        'approve_fee': {'hyperliquidChain': 'Mainnet', 'maxFeeRate': '0.04%', 'builder': A2, 'nonce': T + 1},
        'send': {'hyperliquidChain': 'Mainnet', 'destination': A3, 'amount': '25.00', 'time': T},
    }[kind])


def payload(request):
    return wallet.canonical({'version': 1, 'method': 'POST', 'url': request['url'], 'body': request['body'], 'headers': request['headers']})


def der_numbers(signature):
    """(r, s) of a base64 DER ECDSA signature, read strictly."""
    raw = base64.b64decode(signature, validate=True)
    assert raw[0] == 0x30 and raw[1] == len(raw) - 2, 'not one DER sequence'
    out, i = [], 2
    for _ in range(2):
        assert raw[i] == 0x02
        n = raw[i + 1]
        part = raw[i + 2:i + 2 + n]
        assert part and not (part[0] & 0x80) and not (len(part) > 1 and part[0] == 0 and not part[1] & 0x80), 'not a minimal positive integer'
        out.append(int.from_bytes(part, 'big'))
        i += 2 + n
    assert i == len(raw)
    return tuple(out)


def point_of(public_key):
    raw = base64.b64decode(public_key, validate=True)
    assert len(raw) == 91 and raw[26] == 4
    return int.from_bytes(raw[27:59], 'big'), int.from_bytes(raw[59:], 'big')


def source(name):
    with open(os.path.join(SRC, name), encoding='utf-8') as f:
        return f.read()


class Signer(unittest.TestCase):
    def test_the_published_vectors(self):
        self.assertEqual(p256.public_point(RFC_KEY), RFC_PUBLIC)
        for message, (r, s) in RFC_SIGNATURES.items():
            self.assertEqual(p256.sign_numbers(RFC_KEY, message), (int(r, 16), int(s, 16)), message)
            self.assertTrue(p256.verify_numbers(RFC_PUBLIC, message, int(r, 16), int(s, 16)))
            self.assertFalse(p256.verify_numbers(RFC_PUBLIC, message + b'.', int(r, 16), int(s, 16)))
            self.assertFalse(p256.verify_numbers(RFC_PUBLIC, message, int(r, 16), int(s, 16) + 1))

    def test_the_public_key_is_spelled_as_privy_registers_it(self):
        self.assertEqual(p256.public_key(RFC_KEY), GOLDEN_PUBLIC)
        raw = base64.b64decode(GOLDEN_PUBLIC)
        # SubjectPublicKeyInfo { id-ecPublicKey, prime256v1 }, then the uncompressed point
        self.assertEqual(raw[:27].hex(), '3059301306072a8648ce3d020106082a8648ce3d03010703420004')
        self.assertEqual(point_of(GOLDEN_PUBLIC), RFC_PUBLIC)

    def test_a_signature_is_one_der_sequence_and_verifies(self):
        for i in range(12):
            key = p256.new_key()
            text = 'request %d ü' % i
            r, s = der_numbers(p256.sign(key, text))
            self.assertTrue(p256.verify_numbers(p256.public_point(key), text.encode('utf-8'), r, s))
            self.assertEqual(p256.sign(key, text), p256.sign(key, text))          # the nonce comes from the key and the text, never from chance
        # an integer whose top bit is set gets its leading zero, one that starts with zeros loses them
        self.assertEqual(p256.der(0x80, 1).hex(), '300702020080020101')
        self.assertEqual(p256.der(1, p256.N - 1)[:5].hex(), '3026020101')

    def test_only_a_real_key_is_a_key(self):
        for bad in (0, p256.N, p256.N + 5, -1, True, '1', None, 1.0):
            with self.assertRaises(p256.BadKey, msg=repr(bad)):
                p256.check_key(bad)
        for bad in ('', 'zz' * 32, '00' * 32, 'ab' * 31, 'ab' * 33, None, 7):
            with self.assertRaises(p256.BadKey, msg=repr(bad)):
                p256.from_hex(bad)
        self.assertEqual(p256.from_hex(p256.to_hex(RFC_KEY)), RFC_KEY)
        for _ in range(50):
            self.assertTrue(1 <= p256.new_key() < p256.N)
        # a point that is not on the curve verifies nothing
        self.assertFalse(p256.verify_numbers((RFC_PUBLIC[0], RFC_PUBLIC[1] + 1), b'sample', 5, 5))


class TheAppsOwnRequests(unittest.TestCase):
    """The three requests as the Hence app builds them, and what the command line makes of each."""

    def test_each_is_read_signed_and_its_signature_is_the_one_the_app_verified(self):
        said = {'approve_key': {'kind': 'approve_key', 'agent_address': A1, 'agent_name': 'hence-agent-self'},
                'approve_fee': {'kind': 'approve_fee', 'rate': '0.04%', 'builder': A2},
                'send': {'kind': 'send', 'destination': A3, 'amount': '25.00'}}
        for kind, (digest, signature) in GOLDEN.items():
            request = golden(kind)
            self.assertEqual(hashlib.sha256(payload(request).encode('utf-8')).hexdigest(), digest, kind)
            self.assertEqual(wallet.read(kind, request, T, amount=Decimal('25.00') if kind == 'send' else None), said[kind])
            self.assertEqual(wallet.authorize(RFC_KEY, request), signature, kind)
            self.assertTrue(p256.verify_numbers(RFC_PUBLIC, payload(request).encode('utf-8'), *der_numbers(signature)))

    def test_the_text_that_is_signed_is_the_canonical_form(self):
        # keys sorted, no spaces, text as it is (not \\u-escaped), a whole number as its digits
        self.assertEqual(wallet.canonical({'b': [1, True, None, 'é"x'], 'a': {'z': 0, 'y': 'n'}}), '{"a":{"y":"n","z":0},"b":[1,true,null,"é\\"x"]}')
        self.assertTrue(payload(golden('send')).startswith('{"body":{"method":"eth_signTypedData_v4","params":{"typed_data":{"domain":{"chainId":42161,'))
        self.assertTrue(payload(golden('send')).endswith('"method":"POST","url":"https://api.privy.io/v1/wallets/wlt_golden/rpc","version":1}'))
        # a fraction has no one spelling this command shares with Privy: it is refused, never guessed at
        for bad in ({'a': 1.5}, {'a': 2 ** 53}, {1: 'a'}, {'é': 1}, {'a': object()}, {'a': b'x'}):
            with self.assertRaises(ValueError, msg=repr(bad)):
                wallet.canonical(bad)


class OnlyThreeThingsAreSigned(unittest.TestCase):
    def refused(self, kind, change, now=T, **asked):
        request = golden(kind)
        change(request)
        if kind == 'send':
            asked.setdefault('amount', Decimal('25.00'))
        with self.assertRaises(wallet.NotSigned) as caught:
            wallet.read(kind, request, now, **asked)
        self.assertIn('Nothing was signed and nothing was sent.', str(caught.exception))
        return str(caught.exception)

    @staticmethod
    def typed(request):
        return request['body']['params']['typed_data']

    def test_another_action_is_never_signed(self):
        def withdraw(r):
            t = self.typed(r)
            t['primary_type'] = 'HyperliquidTransaction:Withdraw'
            t['types'] = {'EIP712Domain': copy.deepcopy(DOMAIN_FIELDS), 'HyperliquidTransaction:Withdraw': t['types']['HyperliquidTransaction:UsdSend']}
        self.refused('send', withdraw)
        # a send dressed as an approval, and the other way round
        with self.assertRaises(wallet.NotSigned):
            wallet.read('approve_key', golden('send'), T)
        with self.assertRaises(wallet.NotSigned):
            wallet.read('send', golden('approve_key'), T, amount=Decimal('25.00'))
        with self.assertRaises(wallet.NotSigned):
            wallet.read('transfer', golden('send'), T, amount=Decimal('25.00'))

    def test_one_changed_or_added_field_is_enough(self):
        for kind in GOLDEN:
            for change in (
                lambda r: self.typed(r)['domain'].update(chainId=1),
                lambda r: self.typed(r)['domain'].update(chainId='42161'),
                lambda r: self.typed(r)['domain'].update(chainId=True),
                lambda r: self.typed(r)['domain'].update(name='Exchange'),
                lambda r: self.typed(r)['domain'].update(verifyingContract=A1),
                lambda r: self.typed(r)['message'].update(hyperliquidChain='Testnet'),
                lambda r: self.typed(r)['message'].update(extra='x'),
                lambda r: self.typed(r)['message'].pop('hyperliquidChain'),
                lambda r: self.typed(r).update(extra={}),
                lambda r: self.typed(r)['types']['EIP712Domain'].append({'name': 'salt', 'type': 'bytes32'}),
                lambda r: self.typed(r)['types'].update(Other=[]),
                lambda r: self.typed(r).update(message=[]),
                lambda r: r['body']['params'].update(typed_data='x'),
                lambda r: r['body']['params'].update(extra=1),
                lambda r: r['body'].update(method='eth_sendTransaction'),
                lambda r: r['body'].update(method='personal_sign'),
                lambda r: r['body'].update(extra=1),
                lambda r: r.update(extra=1),
                lambda r: r.pop('headers'),
            ):
                self.refused(kind, change)

    def test_only_a_privy_wallet_and_only_its_three_headers(self):
        for change in (
            lambda r: r.update(url='https://api.privy.io.evil.example/v1/wallets/wlt_golden/rpc'),
            lambda r: r.update(url='http://api.privy.io/v1/wallets/wlt_golden/rpc'),
            lambda r: r.update(url='https://api.privy.io/v1/wallets/wlt_golden/rpc?x=1'),
            lambda r: r.update(url='https://api.privy.io/v1/wallets/wlt_golden/export'),
            lambda r: r.update(url='https://api.privy.io/v1/wallets/wlt_golden/rpc\n'),
            lambda r: r.update(url='https://api.privy.io/v1/key_quorums'),
            lambda r: r['headers'].update({'privy-authorization-signature': 'x'}),
            lambda r: r['headers'].pop('privy-idempotency-key'),
            lambda r: r['headers'].update({'privy-app-id': ''}),
            lambda r: r['headers'].update({'privy-app-id': 7}),
        ):
            self.refused('send', change)

    def test_a_request_is_signed_only_while_it_is_fresh(self):
        self.assertIn('clock', self.refused('send', lambda r: r['headers'].update({'privy-request-expiry': str(T)})))               # already over
        self.refused('send', lambda r: r['headers'].update({'privy-request-expiry': str(T + 24 * 3600 * 1000)}))                    # good for a day
        self.refused('send', lambda r: r['headers'].update({'privy-request-expiry': 'soon'}))
        self.refused('send', lambda r: None, now=T + 600001)                                                                         # read after it ran out
        self.refused('send', lambda r: self.typed(r)['message'].update(time=T + 2 * 24 * 3600 * 1000))                              # dated days from now
        self.refused('approve_key', lambda r: self.typed(r)['message'].update(nonce=str(T)))
        self.refused('approve_key', lambda r: self.typed(r)['message'].update(nonce=True))

    def test_the_trading_key_and_the_fee_are_hences_and_bounded(self):
        self.refused('approve_key', lambda r: self.typed(r)['message'].update(agentName='someone-else'))
        self.refused('approve_key', lambda r: self.typed(r)['message'].update(agentAddress='0x' + 'AB' * 20))       # not the one spelling
        self.refused('approve_key', lambda r: self.typed(r)['message'].update(agentAddress='0x1234'))
        for rate in ('0.11%', '1%', '100%', '0.04', '-0.04%', '0.04 %', '4e-2%', ''):
            self.assertIn('fee', self.refused('approve_fee', lambda r: self.typed(r)['message'].update(maxFeeRate=rate)), rate)
        for rate in ('0.1%', '0.05%', '0%'):
            request = golden('approve_fee')
            self.typed(request)['message']['maxFeeRate'] = rate
            self.assertEqual(wallet.read('approve_fee', request, T)['rate'], rate)

    def test_a_send_is_the_amount_and_the_wallet_that_were_asked_for(self):
        self.assertIn('$25.00, not the amount asked for', self.refused('send', lambda r: None, amount=Decimal('24.99')))
        self.assertIn('not the amount asked for', self.refused('send', lambda r: self.typed(r)['message'].update(amount='250.00')))
        self.refused('send', lambda r: None, amount=None)
        for amount in ('25', '25.0', '25.000', '2.5e1', '-25.00', ' 25.00'):
            self.refused('send', lambda r: self.typed(r)['message'].update(amount=amount))
        # a refusal names the destination in full: its short tag is eight characters of forty
        self.assertIn('it sends to %s, not the wallet asked for' % A3, self.refused('send', lambda r: None, to='0x4444-4444'))
        self.refused('send', lambda r: self.typed(r)['message'].update(destination='0x' + '44' * 20), to='0x3333-3333')
        self.refused('send', lambda r: self.typed(r)['message'].update(destination='alice.eth'))
        for to in (None, '0x3333-3333', A3, A3.upper().replace('0X', '0x')):
            self.assertEqual(wallet.read('send', golden('send'), T, amount=Decimal('25.00'), to=to)['destination'], A3)

    def test_an_address_that_only_looks_like_the_one_asked_for_is_not_it(self):
        # same first four and last four characters as the wallet asked for, another wallet in between
        alike = '0x3333' + '00' * 16 + '3333'
        self.assertEqual(wallet.tag(alike), wallet.tag(A3))
        self.assertIn('it sends to %s, not the wallet asked for' % A3, self.refused('send', lambda r: None, to=alike))
        said = self.refused('send', lambda r: self.typed(r)['message'].update(destination=alike), to=A3)
        self.assertIn('it sends to %s, not the wallet asked for' % alike, said)
        # asked for by its tag, the look-alike is READ (a tag only says which wallet was meant): what is returned
        # is the address in full, and the command shows that, never the tag, before anything is signed
        request = golden('send')
        self.typed(request)['message']['destination'] = alike
        self.assertEqual(wallet.read('send', request, T, amount=Decimal('25.00'), to='0x3333-3333')['destination'], alike)
        self.assertEqual((wallet.is_address(A3), wallet.is_address('0x3333-3333'), wallet.is_address(A3[:-1]), wallet.is_address(None)),
                         (True, False, False, False))
        self.assertEqual((wallet.is_tag('0x3333-3333'), wallet.is_tag(A3), wallet.is_tag('0x3333-333'), wallet.is_tag(None)), (True, False, False, False))

    def test_an_amount_is_money_never_a_float(self):
        self.assertEqual([str(wallet.dollars(v)) for v in ('25', '25.5', '$1,250.999', '0.019', 7, '1,250', '$1,000,000.5')],
                         ['25.00', '25.50', '1250.99', '0.01', '7.00', '1250.00', '1000000.50'])
        # a comma separates thousands or the amount is refused: "1,25" with its comma dropped is $125
        for bad in ('1,25', '0,5', '0,500', '$1,2,3', '$$5', '5$', '$', '1,2345', ',500', '1,000,', '12,34.00', '1.250,00', '1,000,000,000,000',
                    '', 'ten', 'nan', 'inf', '-5', '0', None, '0.00', '0.001', '0.009', '2.5e1', '1e400', '.5', '5.', '+5', '1_000', ' ',
                    '9' * 13, '1.' + '0' * 19,
                    '\uff12\uff15', '\u0662\u0665', '2\uff15.00'):          # digits of another script are not this amount
            with self.assertRaises(CliError, msg=repr(bad)):
                wallet.dollars(bad)
        self.assertIn('at least one cent', str(self.said(lambda: wallet.dollars('0.009'))))
        self.assertIn('A comma only separates thousands', str(self.said(lambda: wallet.dollars('1,25'))))
        self.assertEqual(str(wallet.dollars('9' * 12)), '9' * 12 + '.00')

    @staticmethod
    def said(act):
        try:
            act()
        except CliError as e:
            return e
        raise AssertionError('nothing was refused')

    def test_digits_are_the_plain_ones_everywhere_a_request_is_read(self):
        # Python's \d and int() take any script's digits; the venue and Privy do not read them as these numbers
        for change in (lambda r: self.typed(r)['message'].update(amount='\uff12\uff15.00'),
                       lambda r: self.typed(r)['message'].update(amount='25.\u0660\u0660'),
                       lambda r: r['headers'].update({'privy-request-expiry': '\uff11' + r['headers']['privy-request-expiry'][1:]})):
            self.refused('send', change)
        self.refused('approve_fee', lambda r: self.typed(r)['message'].update(maxFeeRate='0.\uff10\uff14%'))
        for line in source('wallet.py').splitlines():
            if 're.compile(' in line:
                self.assertNotIn('\\d', line)
        self.assertNotRegex(source('wallet.py'), r'\bfloat\(')

    def test_the_command_reads_a_request_before_it_signs_one(self):
        code = source('main.py')
        body = code[code.index('def _wallet('):code.index('WAIT_EVERY_S = 60')]
        # the one place a signature is made is handed only requests that `wallet.read` returned for
        self.assertEqual(body.count('wallet.authorize('), 1)
        self.assertEqual(body.count('wallet.read('), 2)
        self.assertLess(body.index("read = [wallet.read(r['kind'], r.get('request'), now_ms()) for r in requests]"),
                        body.index('for request, said in zip(requests, read):'))
        self.assertLess(body.index("said = wallet.read('send', requests[0].get('request'), now_ms(), amount=amount, to=to)"),
                        body.index("result = sign_and_send(public, requests[0]"))
        self.assertNotIn('authorize', source('render.py') + source('client.py') + source('auth.py'))


class TheKey(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, 'hence', 'wallet-keys.json')
        self.keys = wallet.Keys(self.path)

    def test_it_is_made_once_kept_private_and_never_replaced(self):
        self.assertIsNone(self.keys.get(SERVER))
        self.assertFalse(os.path.exists(self.path))                               # looking makes nothing
        key, made = self.keys.make(SERVER)
        self.assertTrue(made)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.path)).st_mode), 0o700)
        self.assertEqual((self.keys.get(SERVER), self.keys.make(SERVER)), (key, (key, False)))
        self.assertEqual(wallet.Keys(self.path).get(SERVER), key)
        # another server address has its own key, and making it leaves the first alone
        other, made = self.keys.make('https://mcp.example/mcp')
        self.assertTrue(made)
        self.assertNotEqual(other, key)
        self.assertEqual(self.keys.get(SERVER), key)
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ['wallet-keys.json'])        # no temporary file or marker left behind

    def test_a_file_that_cannot_be_read_is_an_error_and_is_left_alone(self):
        os.makedirs(os.path.dirname(self.path))
        for content in ('', '{', '[]', '{"servers": []}', '{"servers": {"%s": {}}}' % SERVER, '{"servers": {"%s": {"key": "zz"}}}' % SERVER,
                        '{"servers": {"%s": {"key": "%s"}}}' % (SERVER, '00' * 32)):
            with open(self.path, 'w') as f:
                f.write(content)
            for act in (lambda: self.keys.get(SERVER), lambda: self.keys.make(SERVER), lambda: self.keys.make('https://mcp.example/mcp')):
                with self.assertRaises(CliError) as caught:
                    act()
                self.assertIn(self.path, str(caught.exception))
                self.assertIn('left exactly as it is', str(caught.exception))
            with open(self.path) as f:
                self.assertEqual(f.read(), content)

    def test_a_loosened_file_is_tightened_before_use(self):
        key, _ = self.keys.make(SERVER)
        os.chmod(self.path, 0o644)
        self.assertEqual(self.keys.get(SERVER), key)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_two_runs_never_make_two_keys(self):
        # another run holds the marker: this one does nothing rather than write a second key over the first
        os.makedirs(os.path.dirname(self.path))
        with open(self.path + '.lock', 'w'):
            pass
        with self.assertRaises(CliError) as caught:
            self.keys.make(SERVER)
        self.assertIn('Another `hence wallet` command is running', str(caught.exception))
        self.assertFalse(os.path.exists(self.path))

    def test_a_key_file_that_changed_since_it_was_read_is_not_written_over(self):
        # Two runs each took over a marker that looked left behind and read the same file. The second to write
        # would put its older copy over the first's new key: it looks again first, and does nothing.
        first = self.keys.make(SERVER)[0]
        other, third, real = 'https://mcp.example/mcp', 'https://third.example/mcp', p256.new_key

        def another_run_writes_first():
            with open(self.path) as f:
                data = json.load(f)
            data['servers'][other] = {'key': p256.to_hex(real()), 'made_at': 1}
            with open(self.path, 'w') as f:
                json.dump(data, f)
            return real()
        with mock.patch.object(wallet.p256, 'new_key', another_run_writes_first):
            with self.assertRaises(CliError) as caught:
                self.keys.make(third)
        self.assertIn('changed while a key was being made', str(caught.exception))
        self.assertIn('Nothing was done', str(caught.exception))
        kept = wallet.Keys(self.path)
        self.assertEqual(kept.get(SERVER), first)
        self.assertIsNotNone(kept.get(other))                                     # the other run's key is still there
        self.assertIsNone(kept.get(third))
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ['wallet-keys.json'])

    def test_a_link_that_leads_nowhere_is_a_key_file_that_cannot_be_read(self):
        # the key kept on a drive that is not plugged in: never an empty place to write a new key
        os.makedirs(os.path.dirname(self.path))
        os.symlink(os.path.join(self.dir.name, 'gone', 'wallet-keys.json'), self.path)
        for act in (lambda: self.keys.get(SERVER), lambda: self.keys.make(SERVER)):
            with self.assertRaises(CliError) as caught:
                act()
            self.assertIn('left exactly as it is', str(caught.exception))
        self.assertTrue(os.path.islink(self.path))
        self.assertFalse(os.path.exists(os.path.join(self.dir.name, 'gone')))

    def test_two_first_runs_at_once_keep_one_key(self):
        # Both runs found no key file (each took over a marker that looked left behind). The second one's file is
        # not put over the first's: it reads the first's key and says it made none.
        first = wallet.Keys(self.path).make(SERVER)[0]
        real, written = os.path.lexists, wallet.Keys(self.path)._read()
        with mock.patch.object(wallet.os.path, 'lexists', lambda p: False if p == self.path else real(p)):
            # this run looked before the other wrote: it is told no file is there, and reads none
            with mock.patch.object(wallet.Keys, '_read', autospec=True, side_effect=[{}, written]):
                key, made = self.keys.make(SERVER)
        self.assertEqual((key, made), (first, False))
        self.assertEqual(wallet.Keys(self.path).get(SERVER), first)
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ['wallet-keys.json'])

    def test_a_wallet_is_not_shown_for_a_key_that_is_no_longer_the_one_kept(self):
        code = source('main.py')
        body = code[code.index("if ns.what == 'create':"):code.index('key = keys.get(server)\n    if key is None:')]
        self.assertLess(body.index("answer = call('create_agent_wallet'"), body.index('if keys.get(server) != key:'))
        self.assertLess(body.index('if keys.get(server) != key:'), body.index("print(render.show('get_agent_wallet', answer"))
        self.assertIn('do not send money', body)

    def test_the_key_leaves_this_module_only_as_a_signature_or_its_public_half(self):
        code = source('main.py')
        body = code[code.index('def _wallet('):code.index('WAIT_EVERY_S = 60')]
        # every use of the key in the command: its public half, or a signature over a request that was read
        self.assertEqual(sorted(set(__import__('re').findall(r'[\w.]*\(key\b[^)]*\)', body))), ['wallet.authorize(key, request[\'request\'])',
                                                                                               'wallet.p256.public_key(key)'])
        for line in body.splitlines():
            if 'print(' in line:
                self.assertNotRegex(line, r'\bkey\b(?! (file|for|in|is|and))', line)
        self.assertNotIn('to_hex', code)


# ── the gateway ──────────────────────────────────────────────────────────────────────────────

WALLET = {'status': 'ready', 'address': '0x' + 'a1' * 20, 'balance_usd': 250.0, 'can_send_usd': 180.5,
          'positions': [{'market_id': 'perp:BTC', 'side': 'long', 'size': 0.002, 'entry_price': 93000.0, 'value_usd': 186.4, 'unrealized_pnl_usd': 0.4}],
          'trading': 'active', 'stopped_by_person': False,
          'limits': {'max_order_usd': 50, 'daily_usd': 200, 'max_leverage': 3, 'max_slippage_pct': 1.0, 'expires_at': '2026-12-14T00:00:00+00:00'},
          'how_to_fund': 'Money reaches this wallet only by a transfer INSIDE Hyperliquid.', 'how_to_send': '`hence wallet send` returns money to the person.',
          'requests': [{'action_id': 'wa_one', 'kind': 'approve_key', 'what': 'Approve Hence\'s trading key.', 'status': 'done', 'problem': None,
                        'what_now': 'Done.'}]}
NONE = {'status': 'none', 'address': None, 'how_to': 'This connection has no wallet of its own. `hence wallet create` makes one.'}


class App:
    """The Hence app, as far as these tools reach it: answers per operation, and a record of what was sent."""

    def __init__(self, answers=None, scopes=SCOPES):
        self.answers, self.scopes, self.sent = dict(answers or {}), list(scopes), []

    def connection(self, token):
        return {'grant': GRANT, 'scopes': self.scopes, 'client_name': 'Hence CLI'}

    def wallet(self, grant, op, payload):
        self.sent.append((op, json.loads(json.dumps(payload))))
        said = self.answers[op]
        if isinstance(said, BaseException):
            raise said
        return copy.deepcopy(said)

    def forget(self, token):
        pass


class Case(unittest.TestCase):
    env = WALLETS_ON

    def setUp(self):
        patcher = mock.patch.dict(os.environ, self.env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.up = StubUpstream(standard_routes())

    def call(self, name, arguments=None, app=None, signed_in=True):
        headers = {'authorization': 'Bearer ' + TOKEN} if signed_in else None
        self.status, out, extra = protocol.handle_full(*modern('tools/call', {'name': name, 'arguments': arguments or {}}, headers, name), self.up, auth=app)
        self.headers = extra or {}
        return out if not isinstance(out, dict) or 'result' not in out else out['result']

    def value(self, *a, **k):
        result = self.call(*a, **k)
        self.assertEqual((self.status, result['isError']), (200, False), result)
        return result['structuredContent']

    def refusal(self, *a, **k):
        result = self.call(*a, **k)
        self.assertEqual(self.status, 200)
        self.assertIs(result['isError'], True, result)
        self.assertNotIn('structuredContent', result)
        return result['content'][0]['text']


class BehindItsSwitchAndNeverListed(Case):
    def listed(self):
        _, out = protocol.handle(*modern('tools/list', None, {'authorization': 'Bearer ' + TOKEN}), self.up, auth=App())
        return [t['name'] for t in out['result']['tools']]

    def test_the_switch_is_strict_and_needs_agent_trading(self):
        self.assertTrue(config.wallets_active())
        for off in ({'HENCE_MCP_WALLETS': '0'}, {'HENCE_MCP_WALLETS': 'true'}, {'HENCE_MCP_WALLETS': ''}, {'HENCE_MCP_TRADING': '0'},
                    {'HENCE_MCP_ACCOUNTS': '0'}, {'HENCE_MCP_GATEWAY_SECRET': 'short'}):
            with mock.patch.dict(os.environ, off):
                self.assertFalse(config.wallets_active(), off)
                for name in NAMES:
                    self.assertIsNone(tools.find(name), (off, name))
        with mock.patch.dict(os.environ, {'HENCE_MCP_WALLETS': '0'}):
            out = self.call('get_agent_wallet', {'public_key': GOLDEN_PUBLIC}, app=App({'read': WALLET}))
            self.assertEqual(out['error']['message'], 'Unknown tool: get_agent_wallet')

    def test_a_chat_is_never_offered_them(self):
        self.assertEqual([t['name'] for t in tools.WALLET_TOOLS], NAMES)
        listed = self.listed()
        self.assertIn('place_trade', listed)
        for name in NAMES:
            self.assertNotIn(name, listed)
            self.assertNotIn(name, [t['name'] for t in tools.listed()])
            self.assertIsNotNone(tools.find(name))                              # answered all the same, for the command line
        # nothing the server says about itself names them either
        self.assertNotIn('wallet', protocol.instructions().lower().replace('their wallet', '').replace('own wallet', ''))

    def test_they_take_the_permission_agent_trading_takes(self):
        self.assertEqual({t['scope'] for t in tools.WALLET_TOOLS}, {'trades:place'})
        self.call('get_agent_wallet', {'public_key': GOLDEN_PUBLIC}, app=App({'read': WALLET}, scopes=['account:read', 'trades:propose']))
        self.assertEqual(self.status, 403)
        self.assertIn('scope="trades:place"', self.headers['WWW-Authenticate'])
        self.call('get_agent_wallet', {'public_key': GOLDEN_PUBLIC}, signed_in=False)
        self.assertEqual(self.status, 401)
        writers = [t['name'] for t in tools.WALLET_TOOLS if t['annotations']['readOnlyHint'] is not True]
        self.assertEqual(writers, NAMES[1:])
        self.assertEqual([t['name'] for t in tools.WALLET_TOOLS if t['annotations']['destructiveHint']], ['sign_agent_wallet_request'])

    def test_six_fixed_paths_and_no_key(self):
        self.assertEqual((appauth.WALLET_PATH, appauth.WALLET_OPS), ('/api/agents/v1/wallet', ('read', 'create', 'trading', 'trading-off', 'send', 'submit')))
        sent = []

        def send(url, method, headers, body, timeout):
            sent.append((url, method, headers, json.loads(body)))
            return 200, json.dumps(NONE).encode(), {}
        auth = appauth.AppAuth(base='https://app.example', send=send)
        for op in appauth.WALLET_OPS:
            auth.wallet(GRANT, op, {'public_key': GOLDEN_PUBLIC})
        self.assertEqual([(u, m) for u, m, _, _ in sent], [('https://app.example/api/agents/v1/wallet' + ('' if op == 'read' else '/' + op), 'POST')
                                                          for op in appauth.WALLET_OPS])
        self.assertEqual(sent[0][2]['X-Hence-Agent-Grant'], GRANT)
        self.assertNotIn('Authorization', sent[0][2])                           # the person's token is never forwarded
        for bad in ('export', '../exchange', '', 'read/../../me', None):
            with self.assertRaises(ValueError):
                auth.wallet(GRANT, bad, {})
        self.assertEqual(len(sent), 6)
        with open(os.path.join(HERE, '..', 'gateway', 'appauth.py'), encoding='utf-8') as f:
            code = f.read()
        self.assertLess(code.index("if op not in WALLET_OPS:\n            raise ValueError"), code.index("path = WALLET_PATH + ('' if op == 'read' else '/' + op)"))


class WhatIsSentAndPassedOn(Case):
    def test_the_key_is_sent_as_given_and_the_wallet_is_passed_on(self):
        app = App({'read': WALLET, 'create': WALLET})
        for name, op in (('get_agent_wallet', 'read'), ('create_agent_wallet', 'create')):
            out = self.value(name, {'public_key': GOLDEN_PUBLIC}, app=app)
            self.assertEqual(app.sent[-1], (op, {'public_key': GOLDEN_PUBLIC}))
            self.assertEqual({k: out[k] for k in WALLET}, WALLET)
            self.assertIn('Trading is on for this wallet', out['next'])

    def test_a_balance_that_was_not_read_stays_unread(self):
        out = self.value('get_agent_wallet', {'public_key': GOLDEN_PUBLIC},
                         app=App({'read': dict(WALLET, balance_usd=None, can_send_usd=None, positions=None)}))
        self.assertEqual((out['balance_usd'], out['can_send_usd'], out['positions']), (None, None, None))
        self.assertIn('A null figure was not read and is not zero.', out['next'])
        # only a real zero is said as empty
        empty = self.value('get_agent_wallet', {'public_key': GOLDEN_PUBLIC},
                           app=App({'read': dict(WALLET, balance_usd=0, can_send_usd=0, positions=[], trading='off', limits=None)}))
        self.assertIn('holds no money', empty['next'])
        unread = self.value('get_agent_wallet', {'public_key': GOLDEN_PUBLIC},
                            app=App({'read': dict(WALLET, balance_usd=None, can_send_usd=None, positions=None, trading='off', limits=None)}))
        self.assertNotIn('holds no money', unread['next'])

    def test_money_on_the_spot_side_is_passed_on_never_an_empty_wallet(self):
        note = 'This wallet holds $40.00 on Hyperliquid\'s spot side, not in its perpetuals account.'
        spot = dict(WALLET, balance_usd=0, can_send_usd=0, positions=[], trading='off', limits=None, spot_usd=40.0, spot_note=note)
        out = self.value('get_agent_wallet', {'public_key': GOLDEN_PUBLIC}, app=App({'read': spot}))
        self.assertEqual((out['spot_usd'], out['spot_note']), (40.0, note))
        self.assertIn(note + ' Do not call the wallet empty.', out['next'])
        self.assertNotIn('holds no money', out['next'])
        # nothing in the perpetuals account and the spot side NOT READ is half a reading, never an empty wallet
        half = self.value('get_agent_wallet', {'public_key': GOLDEN_PUBLIC}, app=App({'read': dict(spot, spot_usd=None, spot_note=None)}))
        self.assertIn('its spot side was not read. Do not call the wallet empty', half['next'])
        self.assertNotIn('The wallet holds no money', half['next'])
        # read, and nothing there: an empty wallet is said as one
        none = self.value('get_agent_wallet', {'public_key': GOLDEN_PUBLIC}, app=App({'read': dict(spot, spot_usd=0, spot_note=None)}))
        self.assertIn('The wallet holds no money', none['next'])
        # tokens other than dollars there: the app's sentence comes with a zero, and is passed on
        other = 'This wallet holds tokens other than US dollars on Hyperliquid\'s spot side.'
        out = self.value('get_agent_wallet', {'public_key': GOLDEN_PUBLIC}, app=App({'read': dict(spot, spot_usd=0.0, spot_note=other)}))
        self.assertEqual((out['spot_usd'], out['spot_note']), (0.0, other))
        self.assertIn(other + ' Do not call the wallet empty.', out['next'])
        self.assertNotIn('holds no money', out['next'])
        # none there, or not read: said as that, and the note is not asked for
        for value in (0, None):
            out = self.value('get_agent_wallet', {'public_key': GOLDEN_PUBLIC}, app=App({'read': dict(WALLET, spot_usd=value, spot_note=None)}))
            self.assertEqual(out['spot_usd'], value)
            self.assertNotIn('spot_note', out)
        # an app that does not read the spot side is passed on as before
        self.assertNotIn('spot_usd', self.value('get_agent_wallet', {'public_key': GOLDEN_PUBLIC}, app=App({'read': WALLET})))
        for bad in (dict(spot, spot_note=None), dict(spot, spot_note=''), dict(spot, spot_usd='40'), dict(spot, spot_usd=True)):
            said = self.refusal('get_agent_wallet', {'public_key': GOLDEN_PUBLIC}, app=App({'read': bad}))
            self.assertIn('could not be read (agent wallet)', said, bad)

    def test_a_list_of_positions_cut_short_says_so(self):
        many = [dict(WALLET['positions'][0], market_id='perp:M%d' % i) for i in range(60)]
        out = self.value('get_agent_wallet', {'public_key': GOLDEN_PUBLIC}, app=App({'read': dict(WALLET, positions=many)}))
        self.assertEqual((len(out['positions']), out['more_positions']), (50, 10))
        self.assertNotIn('more_positions', self.value('get_agent_wallet', {'public_key': GOLDEN_PUBLIC}, app=App({'read': WALLET})))

    def test_no_wallet_and_a_stopped_one_say_what_to_do(self):
        out = self.value('get_agent_wallet', {'public_key': GOLDEN_PUBLIC}, app=App({'read': NONE}))
        self.assertEqual((out['status'], out['address'], out['how_to']), ('none', None, NONE['how_to']))
        stopped = self.value('get_agent_wallet', {'public_key': GOLDEN_PUBLIC},
                             app=App({'read': dict(WALLET, trading='off', limits=None, stopped_by_person=True)}))
        self.assertIn('Only they can allow it again', stopped['next'])
        self.assertIn('do not try to turn it on, from this wallet or another', stopped['next'])

    def test_an_answer_that_cannot_be_read_is_refused_whole(self):
        bad = [dict(WALLET, status='frozen'), dict(WALLET, address='0x12…abcd'), dict(WALLET, address='0x' + 'A1' * 20), dict(WALLET, balance_usd='250'),
               dict(WALLET, trading='maybe'), dict(WALLET, stopped_by_person='no'), dict(WALLET, limits=None), dict(WALLET, limits={'max_order_usd': 50}),
               dict(WALLET, positions=[{'market_id': 'perp:BTC', 'side': 'long'}]), dict(WALLET, positions=[dict(WALLET['positions'][0], size=0)]),
               dict(WALLET, requests=[{'action_id': 'wa_one', 'kind': 'withdraw', 'what': 'x', 'status': 'done', 'problem': None, 'what_now': None}]),
               dict(WALLET, requests=[dict(WALLET['requests'][0], status='sent')]), dict(WALLET, how_to_fund=''), dict(NONE, address='0x' + 'a1' * 20),
               dict(NONE, how_to=None), [], None, 'ok']
        bad += [{k: v for k, v in WALLET.items() if k != missing} for missing in WALLET if missing != 'status']
        for answer_ in bad:
            said = self.refusal('get_agent_wallet', {'public_key': GOLDEN_PUBLIC}, app=App({'read': answer_}))
            self.assertEqual(said, 'Hence gave an answer that could not be read (agent wallet). The wallet was not read. Please try again shortly.', answer_)

    def test_the_shape_is_checked_here_and_nothing_is_sent_when_it_is_wrong(self):
        app = App({'read': WALLET})
        for name, arguments in (
            ('get_agent_wallet', {}), ('get_agent_wallet', {'public_key': 'not base64!'}), ('get_agent_wallet', {'public_key': 'A' * 300}),
            ('get_agent_wallet', {'public_key': GOLDEN_PUBLIC, 'address': '0x1'}),
            ('set_agent_wallet_trading', {'public_key': GOLDEN_PUBLIC}), ('set_agent_wallet_trading', {'public_key': GOLDEN_PUBLIC, 'limits': {'max': 1}}),
            ('set_agent_wallet_trading', {'public_key': GOLDEN_PUBLIC, 'on': False, 'limits': {}}),
            ('send_from_agent_wallet', {'public_key': GOLDEN_PUBLIC}), ('send_from_agent_wallet', {'public_key': GOLDEN_PUBLIC, 'amount_usd': 0}),
            ('send_from_agent_wallet', {'public_key': GOLDEN_PUBLIC, 'amount_usd': '25'}),
            ('send_from_agent_wallet', {'public_key': GOLDEN_PUBLIC, 'amount_usd': 25, 'to': 'alice.eth'}),
            ('send_from_agent_wallet', {'public_key': GOLDEN_PUBLIC, 'amount_usd': 25, 'destination': A3}),
            ('sign_agent_wallet_request', {'public_key': GOLDEN_PUBLIC, 'action_id': 'ao_1', 'signature': 'AAAA'}),
            ('sign_agent_wallet_request', {'public_key': GOLDEN_PUBLIC, 'action_id': 'wa_1'}),
            ('sign_agent_wallet_request', {'public_key': GOLDEN_PUBLIC, 'action_id': 'wa_1', 'signature': 'AAAA', 'request': {}}),
        ):
            self.refusal(name, arguments, app=app)
        self.assertEqual(app.sent, [])

    def test_what_is_sent_for_trading_a_send_and_a_signature(self):
        asked = {'ok': True, 'problems': [], 'requests': [{'action_id': 'wa_golden_send', 'kind': 'send', 'what': 'Send $25.00.', 'request': golden('send'),
                                                           'expires_at': '2026-12-06T06:00:00+00:00'}]}
        limits = {'max_order_usd': 50, 'daily_usd': 200, 'max_leverage': 3, 'max_slippage_pct': 1, 'days': 7}
        app = App({'trading': asked, 'trading-off': {'ok': True, 'stopped': True}, 'send': asked,
                   'submit': {'action_id': 'wa_golden_send', 'kind': 'send', 'what': 'Send $25.00.', 'status': 'done', 'problem': None, 'what_now': 'Done.',
                              'trading': None}})
        self.value('set_agent_wallet_trading', {'public_key': GOLDEN_PUBLIC, 'limits': limits}, app=app)
        self.assertEqual(self.value('set_agent_wallet_trading', {'public_key': GOLDEN_PUBLIC, 'on': False}, app=app)['stopped'], True)
        out = self.value('send_from_agent_wallet', {'public_key': GOLDEN_PUBLIC, 'amount_usd': 25, 'to': '0x3333-3333'}, app=app)
        done = self.value('sign_agent_wallet_request', {'public_key': GOLDEN_PUBLIC, 'action_id': 'wa_golden_send', 'signature': GOLDEN['send'][1]}, app=app)
        self.assertEqual(app.sent, [('trading', {'public_key': GOLDEN_PUBLIC, 'limits': limits}), ('trading-off', {'public_key': GOLDEN_PUBLIC}),
                                    ('send', {'public_key': GOLDEN_PUBLIC, 'amount': 25, 'to': '0x3333-3333'}),
                                    ('submit', {'public_key': GOLDEN_PUBLIC, 'action_id': 'wa_golden_send', 'signature': GOLDEN['send'][1]})])
        # the request reaches the one who signs it exactly as the app built it: the same text is signed
        self.assertEqual(payload(out['requests'][0]['request']), payload(golden('send')))
        self.assertEqual((done['status'], done['trading'], done['next']), ('done', None, 'Done.'))

    def test_a_request_is_passed_on_untouched_or_not_at_all(self):
        def asked(change):
            request = golden('send')
            change(request)
            return {'ok': True, 'problems': [], 'requests': [{'action_id': 'wa_x', 'kind': 'send', 'what': 'Send.', 'request': request, 'expires_at': 'soon'}]}
        for change in (lambda r: r.update(url='https://evil.example/v1/wallets/w/rpc'), lambda r: r['body'].update(method='eth_sendTransaction'),
                       lambda r: r['headers'].update(extra='1'), lambda r: r.update(extra=1), lambda r: r['body']['params'].update(typed_data='x'),
                       lambda r: r['body']['params']['typed_data']['message'].update(amount=25.5),
                       lambda r: r['body']['params']['typed_data'].update(pad='x' * 9000)):
            self.assertIsNone(shape.wallet_requests(asked(change)))
        ok = asked(lambda r: None)
        self.assertIsNone(shape.wallet_requests(dict(ok, ok=False)))                 # a refusal beside a request
        self.assertIsNone(shape.wallet_requests(dict(ok, requests=[])))             # "ok" with nothing to sign
        self.assertIsNone(shape.wallet_requests(dict(ok, requests=ok['requests'] * 5)))
        self.assertIsNone(shape.wallet_requests({'ok': False, 'problems': [], 'requests': []}))      # a refusal with no reason
        no = shape.wallet_requests({'ok': False, 'requests': [], 'problems': [{'field': 'wallet', 'problem': 'This wallet holds no money yet.'}]})
        self.assertEqual((no['requests'], no['problems'][0]['problem']), ([], 'This wallet holds no money yet.'))
        self.assertIn('Nothing was asked of the wallet', no['next'])

    def test_done_is_said_only_for_a_request_that_is(self):
        base = {'action_id': 'wa_x', 'kind': 'approve_key', 'what': 'Approve Hence\'s trading key.', 'problem': None, 'what_now': None, 'trading': 'waiting_for_wallet'}
        for state, said, not_said in (('done', 'Done.', 'refused'), ('refused', 'It was refused and nothing changed.', 'Done'),
                                      ('unknown', 'Not known whether it happened', 'Done'), ('waiting_for_signature', 'still waiting', 'Done')):
            out = shape.wallet_result(dict(base, status=state))
            self.assertIn(said, out['next'])
            self.assertNotIn(not_said, out['next'])
        self.assertIn('Trading is on for this wallet.', shape.wallet_result(dict(base, status='done', trading='active'))['next'])
        self.assertIn('Trading is not on yet', shape.wallet_result(dict(base, status='done'))['next'])
        for bad in (dict(base, status='sent'), dict(base, status='done', trading='yes'), {k: v for k, v in dict(base, status='done').items() if k != 'problem'},
                    dict(base, status='done', kind='withdraw'), None):
            self.assertIsNone(shape.wallet_result(bad))
        wrong = shape.wallet_result({'ok': False, 'requests': [], 'problems': [{'field': 'signature', 'problem': 'That is not this wallet\'s key\'s signature.'}]})
        self.assertEqual((wrong['ok'], wrong['next']), (False, 'Nothing was sent. Fix the problem and send the signature again.'))

    def test_a_key_the_app_cannot_read_is_said_in_its_words(self):
        said = self.refusal('get_agent_wallet', {'public_key': GOLDEN_PUBLIC}, app=App({'read': {
            'ok': False, 'requests': [], 'problems': [{'field': 'public_key', 'problem': 'The public key must be a P-256 key.'}]}}))
        self.assertEqual(said, 'The public key must be a P-256 key.')

    def test_what_hence_refuses_or_does_not_answer(self):
        for op, name, arguments in (('trading', 'set_agent_wallet_trading', {'public_key': GOLDEN_PUBLIC, 'limits': {'max_order_usd': 50}}),
                                    ('submit', 'sign_agent_wallet_request', {'public_key': GOLDEN_PUBLIC, 'action_id': 'wa_1', 'signature': 'AAAA'})):
            said = self.refusal(name, arguments, app=App({op: appauth.Refused(409, 'stopped_by_person', 'The person stopped this wallet\'s trading in Hence.')}))
            self.assertEqual(said, 'The person stopped this wallet\'s trading in Hence.')
        said = self.refusal('sign_agent_wallet_request', {'public_key': GOLDEN_PUBLIC, 'action_id': 'wa_1', 'signature': 'AAAA'},
                            app=App({'submit': appauth.Unavailable('Hence could not be reached (TimeoutError)')}))
        self.assertEqual(said, 'Hence could not be reached (TimeoutError). Hence did not confirm that. Read the wallet (`hence wallet`) to see whether it '
                               'happened before sending it again. Please try again shortly.')


class TradingFromItsOwnWallet(unittest.TestCase):
    """What get_trading_status and place_trade say when the connection trades a wallet of its own."""

    def test_the_status_says_so_and_never_offers_add_funds(self):
        own = status(own_wallet=True, wallet_address='0x' + 'a1' * 20, fund_url='https://app.hence.markets/#/portfolio?fund=perps',
                     how_to_fund='Money reaches this wallet only by a transfer INSIDE Hyperliquid.', how_to='This connection trades its own wallet.')
        out = shape.trading_status(own, 'https://app.hence.markets')
        self.assertEqual((out['own_wallet'], out['fund_url'], out['how_to_fund']), (True, None, 'Money reaches this wallet only by a transfer INSIDE Hyperliquid.'))
        self.assertIn('on this connection\'s OWN wallet', out['next'])
        self.assertIn('is not in get_my_portfolio', out['next'])
        self.assertNotIn('Add funds', out['next'])
        self.assertNotIn('wallet_address', out)                                 # the address is read with `hence wallet`, not handed to a chat
        self.assertNotIn('a1a1a1', json.dumps(out))
        waiting = shape.trading_status(dict(own, status='waiting_for_wallet', limits=None), 'https://app.hence.markets')
        self.assertIn('`hence wallet trade`', waiting['next'])
        self.assertIn('not by the person in Hence', waiting['next'])
        self.assertNotIn('setup_url: it opens', waiting['next'])
        # a connection that trades its person's account is told what it was told before
        plain = shape.trading_status(status(), 'https://app.hence.markets')
        self.assertNotIn('own_wallet', plain)
        self.assertIn('for this person within `limits`', plain['next'])

    def test_an_order_says_where_it_filled_and_how_money_gets_there(self):
        filled = shape.order_placed(answer(own_wallet=True), 'https://app.hence.markets')
        self.assertIs(filled['own_wallet'], True)
        self.assertIn('It filled in this connection\'s OWN wallet, not in the person\'s account', filled['next'])
        broke = order(status='rejected', problem='Insufficient margin to place order.', venue_order_id=None, needs_funds=True, filled_size=None, avg_price=None,
                      filled_usd=None, what_now='Refused.')
        out = shape.order_placed(answer(broke, ok=False, placed=True, own_wallet=True, fund_url='https://app.hence.markets/#/portfolio?fund=perps'),
                                 'https://app.hence.markets')
        self.assertIsNone(out['fund_url'])
        self.assertIn('this connection\'s own wallet does not hold enough money', out['next'])
        self.assertIn('NEW client_order_id', out['next'])
        self.assertNotIn('Add funds', out['next'])
        plain = shape.order_placed(answer(), 'https://app.hence.markets')
        self.assertNotIn('own_wallet', plain)
        self.assertNotIn('OWN wallet', plain['next'])


# ── the command ──────────────────────────────────────────────────────────────────────────────

class Hence:
    """The Hence app behind the real gateway, for `hence wallet`: one person, their wallets, and this agent's
    wallet as the app keeps it. It checks every signature the way the app does (over the request it built)."""
    PERSON = ['0x' + '5e' * 20]
    ADDRESS = '0x' + 'a1' * 20
    ALIKE = '0x5e5e' + '00' * 16 + '5e5e'       # another wallet with the person's wallet's short tag

    def __init__(self):
        self.sent, self.wallets, self.actions, self.signed = [], {}, {}, []
        self.balance, self.fee_approved, self.tamper, self.lose, self.lag = 250.0, False, None, False, 0
        self.more = {}                           # what else the app says about the wallet, as it answers it

    def connection(self, token):
        return {'grant': GRANT, 'scopes': SCOPES, 'client_name': 'Hence CLI'}

    def forget(self, token):
        pass

    def _view(self, w):
        on = w['trading'] == 'active'
        recent = [{'action_id': a['id'], 'kind': a['kind'], 'what': a['what'], 'status': a['status'], 'problem': None,
                   'what_now': 'Done.' if a['status'] == 'done' else 'Waiting for this wallet\'s key to sign it.'}
                  for a in list(self.actions.values())[-5:]]
        return dict({'status': 'ready', 'address': self.ADDRESS, 'balance_usd': self.balance, 'can_send_usd': self.balance, 'positions': [],
                     'trading': w['trading'], 'stopped_by_person': False,
                     'limits': dict(w['limits'], expires_at='2026-12-14T00:00:00+00:00') if on else None,
                     'how_to_fund': 'Money reaches this wallet only by a transfer INSIDE Hyperliquid: the person sends USDC to `address`.',
                     'how_to_send': '`hence wallet send` returns money to a wallet of the person\'s on Hence, and nowhere else.', 'requests': recent},
                    **self.more)

    def _ask(self, kind, message, what):
        action_id = 'wa_%s_%d' % (kind, len(self.actions) + 1)
        request = request_for(kind, message, action_id, 'wlt_agent')
        self.actions[action_id] = {'id': action_id, 'kind': kind, 'what': what, 'status': 'waiting_for_signature', 'request': copy.deepcopy(request)}
        if self.tamper:
            self.tamper(kind, request)
        return {'action_id': action_id, 'kind': kind, 'what': what, 'request': request, 'expires_at': '2026-12-06T06:00:00+00:00'}

    def wallet(self, grant, op, body):
        self.sent.append((op, json.loads(json.dumps(body))))
        key = body['public_key']
        point_of(key)
        if op == 'create':
            self.wallets.setdefault(key, {'trading': 'off', 'limits': None, 'done': set()})
        w = self.wallets.get(key)
        if op in ('read', 'create'):
            if w and w['trading'] == 'waiting_for_wallet' and w['done'] >= w['needs']:
                if self.lag:
                    self.lag -= 1
                else:
                    w['trading'] = 'active'
            return self._view(w) if w else copy.deepcopy(NONE)
        if not w:
            raise appauth.Refused(409, 'no_wallet', NONE['how_to'])
        if op == 'trading-off':
            was = w['trading'] != 'off'
            w.update(trading='off', limits=None)
            return {'ok': True, 'stopped': was}
        if op == 'trading':
            if self.balance <= 0:
                return {'ok': False, 'requests': [], 'problems': [{'field': 'wallet', 'problem': 'This wallet holds no money yet, and Hyperliquid '
                                                                    'approves nothing for an empty account.'}]}
            limits = body['limits']
            if limits['max_order_usd'] > 25000:
                return {'ok': False, 'requests': [], 'problems': [{'field': 'max_order_usd', 'problem': 'The largest order must be a number from 10 to 25,000.'}]}
            w.update(trading='waiting_for_wallet', limits={k: v for k, v in limits.items() if k != 'days'}, done=set(),
                     needs={'approve_key'} if self.fee_approved else {'approve_key', 'approve_fee'})
            out = [self._ask('approve_key', {'hyperliquidChain': 'Mainnet', 'agentAddress': A1, 'agentName': 'hence-agent-self', 'nonce': T},
                             'Approve Hence\'s trading key hence-agent-self for this wallet on Hyperliquid. It places orders; it cannot send or withdraw.')]
            if not self.fee_approved:
                out.append(self._ask('approve_fee', {'hyperliquidChain': 'Mainnet', 'maxFeeRate': '0.04%', 'builder': A2, 'nonce': T + 1},
                                     'Approve Hence\'s fee of up to 0.04% on this wallet\'s orders.'))
            return {'ok': True, 'problems': [], 'requests': out}
        if op == 'send':
            hits = [p for p in self.PERSON if body.get('to') in (None, p, wallet.tag(p))]
            if len(hits) != 1:
                return {'ok': False, 'requests': [], 'problems': [{'field': 'to', 'problem': 'Money from this wallet goes only to a wallet of the '
                                                                   'person\'s on Hence: %s.' % ', '.join(wallet.tag(p) for p in self.PERSON)}]}
            if body['amount'] > self.balance:
                return {'ok': False, 'requests': [], 'problems': [{'field': 'amount', 'problem': 'Only $%.2f can be sent right now.' % self.balance}]}
            amount = '%.2f' % body['amount']
            return {'ok': True, 'problems': [], 'requests': [self._ask('send', {'hyperliquidChain': 'Mainnet', 'destination': hits[0], 'amount': amount, 'time': T},
                                                                         'Send $%s from this wallet to the person\'s wallet %s.' % (amount, hits[0]))]}
        a = self.actions[body['action_id']]
        if not p256.verify_numbers(point_of(key), payload(a['request']).encode('utf-8'), *der_numbers(body['signature'])):
            return {'ok': False, 'requests': [], 'problems': [{'field': 'signature', 'problem': 'That is not this wallet\'s key\'s signature over the request. '
                                                                'Nothing was sent.'}]}
        self.signed.append(a['id'])
        if self.lose:
            a['status'] = 'unknown'
            return {'action_id': a['id'], 'kind': a['kind'], 'what': a['what'], 'status': 'unknown', 'problem': 'Hyperliquid\'s answer was lost.',
                    'what_now': 'Not known whether it happened: the answer was lost. Read the wallet.', 'trading': None if a['kind'] == 'send' else w['trading']}
        a['status'] = 'done'
        if a['kind'] == 'send':
            self.balance -= float(a['request']['body']['params']['typed_data']['message']['amount'])
        else:
            w['done'].add(a['kind'])
            if w['done'] >= w['needs'] and not self.lag:
                w['trading'] = 'active'
        return {'action_id': a['id'], 'kind': a['kind'], 'what': a['what'], 'status': 'done', 'problem': None, 'what_now': 'Done.',
                'trading': None if a['kind'] == 'send' else w['trading']}


P = Hence.PERSON[0]


class Command(unittest.TestCase):
    """`hence wallet ...` through the real gateway, with the app behind it standing in."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.store = Store(os.path.join(self.dir.name, 'credentials.json'))
        self.store.update(SERVER, access_token=TOKEN, expires_at=None)
        self.keys = wallet.Keys(os.path.join(self.dir.name, 'wallet-keys.json'))
        self.app, self.up, self.slept = Hence(), StubUpstream(standard_routes()), []
        patcher = mock.patch.dict(os.environ, WALLETS_ON)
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

    def made(self):
        code, out, err = self.cli('wallet', 'create')
        self.assertEqual(code, 0, err)
        return p256.public_key(self.keys.get(SERVER))

    def test_no_wallet_says_so_and_asks_hence_nothing(self):
        code, out, err = self.cli('wallet')
        self.assertEqual((code, err, self.app.sent), (0, '', []))
        self.assertIn('This terminal has no agent wallet. `hence wallet create` makes one', out)
        self.assertEqual(json.loads(self.cli('wallet', '--json')[1]), {'status': 'none', 'address': None})
        for argv in (('wallet', 'trade', '--max-order', '50', '--daily', '200', '--yes'), ('wallet', 'send', '25', '--yes'), ('wallet', 'trade', '--off')):
            code, out, err = self.cli(*argv)
            self.assertEqual((code, out), (1, ''), argv)
            self.assertIn('This terminal has no agent wallet. `hence wallet create` makes one.', err)
        self.assertEqual(self.app.sent, [])
        self.assertFalse(os.path.exists(self.keys.path))                         # and no key was made by asking

    def test_create_makes_the_key_first_and_the_same_wallet_every_time(self):
        code, out, err = self.cli('wallet', 'create')
        self.assertEqual(code, 0, err)
        public = p256.public_key(self.keys.get(SERVER))
        self.assertEqual(self.app.sent, [('create', {'public_key': public})])
        self.assertIn('A key for this wallet was made and kept in %s.' % self.keys.path, err)
        # the key is the wallet's only owner, and that is said plainly every time a wallet is made: nobody is named
        # as able to reach the money without the file
        self.assertIn('This wallet is owned by the key in %s and by nothing else. Keep that file, and a copy of it somewhere safe: if it is '
                      'lost or deleted, nobody can move the money in the wallet, not you and not Hence.' % self.keys.path, err)
        self.assertNotRegex(err, r'(?i)and by your|through Hence|reached only by')
        for said in ('Agent wallet ' + Hence.ADDRESS, 'holds $250.00, of which $250.00 can be sent back', 'trading: off', 'No open positions.',
                     'Adding money: Money reaches this wallet only by a transfer INSIDE Hyperliquid'):
            self.assertIn(said, out, said)
        code, out, err = self.cli('wallet', 'create')
        self.assertEqual((code, self.app.sent[-1]), (0, ('create', {'public_key': public})))
        self.assertNotIn('A key for this wallet was made', err)
        self.assertEqual(len(self.app.wallets), 1)
        code, out, err = self.cli('wallet')
        self.assertEqual((code, self.app.sent[-1]), (0, ('read', {'public_key': public})))
        self.assertIn('Agent wallet ' + Hence.ADDRESS, out)
        # nothing printed anywhere is the key
        secret = p256.to_hex(self.keys.get(SERVER))
        for argv in (('wallet',), ('wallet', '--json'), ('wallet', 'create'), ('wallet', 'create', '--json')):
            code, out, err = self.cli(*argv)
            self.assertNotIn(secret, out + err)
        self.assertNotIn(secret, json.dumps(self.app.sent))

    def test_what_the_wallet_holds_elsewhere_and_who_stopped_it_are_printed(self):
        self.made()
        note = 'This wallet holds $40.00 on Hyperliquid\'s spot side, not in its perpetuals account.'
        self.app.balance = 0.0
        self.app.more = {'spot_usd': 40.0, 'spot_note': note}
        code, out, err = self.cli('wallet')
        self.assertEqual(code, 0, err)
        self.assertIn('  holds $0.00, of which $0.00 can be sent back\n  and $40.00 on the spot side, which is not traded or sent from here\n  ' + note, out)
        got = json.loads(self.cli('wallet', '--json')[1])
        self.assertEqual((got['balance_usd'], got['spot_usd'], got['spot_note']), (0.0, 40.0, note))
        self.assertIn('Do not call the wallet empty', got['next'])
        # not read is said as not read, and none there says nothing
        self.app.more = {'spot_usd': None}
        self.assertIn('  and n/a on the spot side, which is not traded or sent from here (not read)', self.cli('wallet')[1])
        self.assertIn('its spot side was not read', json.loads(self.cli('wallet', '--json')[1])['next'])
        self.app.more = {'spot_usd': 0}
        self.assertNotIn('spot side', self.cli('wallet')[1])
        other = 'This wallet holds tokens other than US dollars there.'
        self.app.more = {'spot_usd': 0.0, 'spot_note': other}
        out = self.cli('wallet')[1]
        self.assertIn('  ' + other, out)
        self.assertNotIn('which is not traded or sent from here', out)
        position = {'market_id': 'perp:BTC', 'side': 'long', 'size': 0.002, 'entry_price': 93000.0, 'value_usd': 186.4, 'unrealized_pnl_usd': 0.4}
        self.app.more = {'positions': [dict(position, market_id='perp:M%d' % i) for i in range(60)], 'stopped_by_person': True}
        out = self.cli('wallet')[1]
        self.assertEqual((out.count('perp:M'), '  and 10 more that are not shown here' in out), (50, True))
        self.assertIn('STOPPED by the person in Hence: only they can allow it again', out)

    def test_a_key_that_was_kept_but_whose_wallet_was_not_confirmed_is_used_again(self):
        self.app.wallet = mock.Mock(side_effect=appauth.Unavailable('Hence could not be reached (TimeoutError)'))
        code, out, err = self.cli('wallet', 'create')
        self.assertEqual((code, out), (1, ''))
        self.assertIn('Hence did not confirm the wallet. Ask again with the same key: it reaches the same wallet, never a second one.', err)
        first = self.keys.get(SERVER)
        self.assertIsNotNone(first)
        del self.app.wallet
        self.assertEqual(self.made(), p256.public_key(first))

    def test_trading_on_signs_both_approvals_and_says_on_only_when_it_is(self):
        public = self.made()
        code, out, err = self.cli('wallet', 'trade', '--max-order', '50', '--daily', '200', confirm=lambda: True)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.app.sent[1], ('trading', {'public_key': public, 'limits': {'max_order_usd': 50, 'daily_usd': 200, 'max_leverage': 3,
                                                                                         'max_slippage_pct': 1, 'days': 7}}))
        self.assertEqual([op for op, _ in self.app.sent[2:]], ['submit', 'submit'])
        self.assertEqual(self.app.signed, ['wa_approve_key_1', 'wa_approve_fee_2'])          # each signature verified against the request the app built
        self.assertIn('Turn on trading for this agent\'s own wallet: up to $50.00 an order, $200.00 in 24 hours, 3x leverage, 1% slippage, for 7 days.', err)
        # which key and who is paid are Hence's to say: both are printed in full, so what was approved is on the record
        self.assertIn('Approving Hence\'s trading key %s for this wallet (it places orders; it cannot send or withdraw).' % A1, err)
        self.assertIn('Approving Hence\'s fee of up to 0.04%% on this wallet\'s orders (paid to %s).' % A2, err)
        self.assertIn('[done]', out)
        self.assertIn('trading for this wallet: active', out)
        self.assertEqual(self.slept, [])
        code, out, err = self.cli('wallet')
        self.assertIn('trading: active', out)
        self.assertIn('limits: $50.00 per order, $200.00 per day, leverage up to 3x, slippage up to 1.00%', out)

    def test_a_fee_already_approved_is_one_signature(self):
        self.made()
        self.app.fee_approved = True
        code, out, err = self.cli('wallet', 'trade', '--max-order', '50', '--daily', '200', '--leverage', '5', '--slippage', '0.5', '--days', '30', '--yes')
        self.assertEqual((code, self.app.signed), (0, ['wa_approve_key_1']))
        self.assertEqual(self.app.sent[1][1]['limits'], {'max_order_usd': 50, 'daily_usd': 200, 'max_leverage': 5, 'max_slippage_pct': 0.5, 'days': 30})
        self.assertNotIn('Turn it on?', err)

    def test_trading_asks_first_and_no_asks_hence_for_nothing(self):
        self.made()
        code, out, err = self.cli('wallet', 'trade', '--max-order', '50', '--daily', '200', confirm=lambda: False)
        self.assertEqual((code, out, [op for op, _ in self.app.sent]), (1, '', ['create']))
        self.assertIn('Not turned on. To turn it on without being asked, add --yes.', err)
        code, out, err = self.cli('wallet', 'trade', '--yes')
        self.assertEqual((code, out, [op for op, _ in self.app.sent]), (1, '', ['create']))
        self.assertIn('Say the limits', err)

    def test_venue_listing_that_lags_is_waited_for_and_not_on_is_never_said_as_on(self):
        self.made()
        self.app.lag = 1                                                         # listed on the second look
        code, out, err = self.cli('wallet', 'trade', '--max-order', '50', '--daily', '200', '--yes')
        self.assertEqual((code, self.slept), (0, [2, 2]), err)
        self.assertIn('trading for this wallet: active', out)
        self.app.wallets.clear()
        self.app.actions.clear()
        self.slept.clear()
        self.made()
        self.app.lag = 99
        code, out, err = self.cli('wallet', 'trade', '--max-order', '50', '--daily', '200', '--yes')
        self.assertEqual((code, self.slept), (1, [2, 2, 2]))
        self.assertIn('trading for this wallet: waiting_for_wallet', out)
        self.assertNotIn('active', out)
        self.assertIn('trading is not on for this wallet yet: Hyperliquid has not listed the approvals', err)

    def test_problems_mean_nothing_was_asked_of_the_wallet(self):
        self.made()
        self.app.balance = 0.0
        code, out, err = self.cli('wallet', 'trade', '--max-order', '50', '--daily', '200', '--yes')
        self.assertEqual((code, self.app.signed), (1, []))
        self.assertIn('1 problem. Nothing was asked of the wallet.', out)
        self.assertIn('wallet: This wallet holds no money yet', out)
        self.app.balance = 250.0
        code, out, err = self.cli('wallet', 'trade', '--max-order', '99999', '--daily', '99999', '--yes')
        self.assertEqual((code, self.app.signed), (1, []))
        self.assertIn('max_order_usd: The largest order must be a number from 10 to 25,000.', out)

    def test_turning_it_off_needs_no_signature(self):
        public = self.made()
        self.cli('wallet', 'trade', '--max-order', '50', '--daily', '200', '--yes')
        code, out, err = self.cli('wallet', 'trade', '--off')
        self.assertEqual((code, self.app.sent[-1]), (0, ('trading-off', {'public_key': public})))
        self.assertIn('Trading is off for this wallet: Hence destroyed its trading key.', out)
        code, out, err = self.cli('wallet', 'trade', '--off')
        self.assertIn('Trading was not on for this wallet. Nothing changed.', out)

    def test_a_send_goes_to_the_person_and_asks_first(self):
        public = self.made()
        code, out, err = self.cli('wallet', 'send', '25', confirm=lambda: False)
        self.assertEqual((code, out, self.app.signed), (1, '', []))
        # the destination is shown in full, and so is the command that sends without asking
        self.assertIn('Send $25.00 from this agent\'s wallet to %s.' % P, err)
        self.assertIn('This command cannot check whose it is: read it before you answer.', err)
        self.assertIn('Not sent. To send without being asked, once that address is known to be your person\'s: '
                      '`hence wallet send 25.00 --to %s --yes`.' % P, err)
        self.assertNotIn('0x5e5e-5e5e', err)
        code, out, err = self.cli('wallet', 'send', '25.50', '--to', '0x5E5E-5e5e', confirm=lambda: True)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.app.sent[-2], ('send', {'public_key': public, 'amount': 25.5, 'to': '0x5e5e-5e5e'}))
        self.assertEqual(self.app.sent[-1][0], 'submit')
        self.assertEqual(len(self.app.signed), 1)
        self.assertEqual(self.app.balance, 224.5)
        self.assertIn('Sending $25.50 to %s.' % P, err)
        for said in ('Send $25.50 from this wallet to the person\'s wallet 0x5e5e5e5e', '[done]', 'Done.'):
            self.assertIn(said, out)
        self.assertNotIn('trading for this wallet', out)

    def test_without_being_asked_a_send_needs_its_destination_in_full(self):
        public = self.made()
        asked = len(self.app.sent)
        # nobody is shown the address, so the caller must have given it: Hence is not asked for anything otherwise
        for argv in (('wallet', 'send', '25', '--yes'), ('wallet', 'send', '25', '--to', '0x5e5e-5e5e', '--yes')):
            code, out, err = self.cli(*argv)
            self.assertEqual((code, out, len(self.app.sent), self.app.signed), (1, '', asked, []), argv)
            self.assertIn('Nothing was sent. To send without being asked, give the destination in full: `--to <address> --yes`.', err)
            self.assertIn('`hence wallet send 25` without --yes shows the address Hence would send to', err)
        for to in ('alice.eth', '0x5e5e', '0x' + '5e' * 21, P + ' x'):
            code, out, err = self.cli('wallet', 'send', '25', '--to', to)
            self.assertEqual((code, out, len(self.app.sent)), (1, '', asked), to)
            self.assertIn('--to is one of your Hence wallets: its address in full (0x and 40 characters), or its short tag (0x12ab-cd34).', err)
        code, out, err = self.cli('wallet', 'send', '25', '--to', P.upper().replace('0X', '0x'), '--yes')
        self.assertEqual(code, 0, err)
        self.assertEqual(self.app.sent[-2], ('send', {'public_key': public, 'amount': 25, 'to': P}))
        self.assertEqual((len(self.app.signed), self.app.balance), (1, 225.0))
        self.assertIn('Sending $25.00 to %s.' % P, err)
        self.assertNotIn('Send it?', err)

    def test_a_wallet_that_only_looks_like_the_persons_is_shown_in_full_or_refused(self):
        self.made()
        alike = lambda kind, r: r['body']['params']['typed_data']['message'].update(destination=Hence.ALIKE) if kind == 'send' else None
        self.app.tamper = alike
        # the destination given in full: the look-alike is not it, and nothing is signed
        code, out, err = self.cli('wallet', 'send', '25', '--to', P, '--yes')
        self.assertEqual((code, out, self.app.signed), (1, '', []))
        self.assertIn('it sends to %s, not the wallet asked for' % Hence.ALIKE, err)
        # named by its tag, or not named: the person is shown every character of where it would go, and says no
        for argv in (('wallet', 'send', '25', '--to', '0x5e5e-5e5e'), ('wallet', 'send', '25')):
            code, out, err = self.cli(*argv, confirm=lambda: False)
            self.assertEqual((code, out, self.app.signed), (1, '', []), argv)
            self.assertIn('Send $25.00 from this agent\'s wallet to %s.' % Hence.ALIKE, err)
            self.assertNotIn(P, err)
        self.assertEqual([op for op, _ in self.app.sent if op == 'submit'], [])

    def test_a_send_hence_refuses_is_said_and_nothing_is_signed(self):
        self.made()
        for argv, said in ((('wallet', 'send', '999', '--to', P, '--yes'), 'amount: Only $250.00 can be sent right now.'),
                           (('wallet', 'send', '25', '--to', '0x1234-abcd'), 'to: Money from this wallet goes only to a wallet of the person\'s on Hence'),
                           (('wallet', 'send', '25', '--to', '0x' + '77' * 20, '--yes'), 'to: Money from this wallet goes only to a wallet of the person\'s on Hence'),
                           ):
            code, out, err = self.cli(*argv)
            self.assertEqual((code, self.app.signed), (1, []), argv)
            self.assertIn(said, out)
        asked = len(self.app.sent)
        for amount in ('ten', '0', '-5', '0.001', '2.5e1', '\uff12\uff15', '9' * 13):
            code, out, err = self.cli('wallet', 'send', amount, '--to', P, '--yes')
            self.assertNotEqual(code, 0, amount)
            self.assertEqual((out, len(self.app.sent)), ('', asked), amount)
        self.assertEqual([op for op, _ in self.app.sent if op == 'submit'], [])

    def test_a_request_for_anything_else_is_not_signed_and_nothing_is_sent(self):
        self.made()
        elsewhere = lambda kind, r: r['body']['params']['typed_data']['message'].update(destination='0x' + '66' * 20) if kind == 'send' else None
        more = lambda kind, r: r['body']['params']['typed_data']['message'].update(amount='250.00') if kind == 'send' else None
        other_key = lambda kind, r: r['body']['params']['typed_data']['message'].update(agentName='x') if kind == 'approve_key' else None
        big_fee = lambda kind, r: r['body']['params']['typed_data']['message'].update(maxFeeRate='5%') if kind == 'approve_fee' else None
        export = lambda kind, r: r.update(url='https://api.privy.io/v1/wallets/wlt_agent/export')
        for tamper, argv in ((more, ('wallet', 'send', '25', '--to', P, '--yes')), (elsewhere, ('wallet', 'send', '25', '--to', P, '--yes')),
                             (elsewhere, ('wallet', 'send', '25', '--to', '0x5e5e-5e5e')),       # named by its tag: refused before anyone is asked
                             (other_key, ('wallet', 'trade', '--max-order', '50', '--daily', '200', '--yes')),
                             # the SECOND request is the bad one: the first is not signed either
                             (big_fee, ('wallet', 'trade', '--max-order', '50', '--daily', '200', '--yes'))):
            self.app.tamper = tamper
            code, out, err = self.cli(*argv)
            self.assertEqual((code, out), (1, ''), argv)
            self.assertIn('Nothing was signed and nothing was sent.', err)
            self.assertEqual((self.app.signed, [op for op, _ in self.app.sent if op == 'submit']), ([], []), argv)
        # a request for another Privy route never leaves the gateway at all
        self.app.tamper = export
        code, out, err = self.cli('wallet', 'send', '25', '--to', P, '--yes')
        self.assertEqual((code, out, self.app.signed), (1, '', []))
        self.assertIn('Hence gave an answer that could not be read (agent wallet).', err)

    def test_a_lost_answer_is_unknown_never_done(self):
        self.made()
        self.app.lose = True
        code, out, err = self.cli('wallet', 'send', '25', '--to', P, '--yes')
        self.assertEqual(code, 1)
        self.assertIn('[unknown]', out)
        self.assertIn('Not known whether it happened: the answer was lost. `hence wallet` shows where the wallet stands.', out)
        self.assertNotIn('Done', out)
        code, out, err = self.cli('wallet', 'trade', '--max-order', '50', '--daily', '200', '--yes')
        self.assertEqual((code, len(self.app.signed)), (1, 2))                    # it stops at the first request that is not done
        self.assertNotIn('Done', out)
        self.assertIn('trading is not on for this wallet.', err)

    def test_json_is_the_exact_answer(self):
        self.made()
        code, out, err = self.cli('wallet', '--json')
        got = json.loads(out)
        self.assertEqual((got['status'], got['address'], got['balance_usd'], got['trading']), ('ready', Hence.ADDRESS, 250.0, 'off'))
        code, out, err = self.cli('wallet', 'send', '25', '--to', P, '--yes', '--json')
        self.assertEqual((json.loads(out)['status'], json.loads(out)['kind']), ('done', 'send'))

    def test_a_server_without_agent_wallets_says_so_plainly(self):
        self.made()
        with mock.patch.dict(os.environ, {'HENCE_MCP_WALLETS': '0'}):
            for argv in (('wallet',), ('wallet', 'create'), ('wallet', 'trade', '--max-order', '50', '--daily', '200', '--yes'),
                         ('wallet', 'send', '25', '--to', P, '--yes')):
                code, out, err = self.cli(*argv)
                self.assertEqual((code, out), (1, ''), argv)
                self.assertTrue(err.endswith('hence: This Hence server does not offer agent wallets yet. Nothing was done.\n'), err)
                self.assertNotIn('Unknown tool', err)

    def test_parsing(self):
        for argv in (('wallet', 'send'), ('wallet', 'trade', '--leverage', 'high'), ('wallet', 'burn')):
            code, out, err = self.cli(*argv)
            self.assertEqual((code, out), (2, ''), argv)


class Documented(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(HERE, '..', name), encoding='utf-8') as f:
            return f.read()

    def test_the_readme_says_who_holds_what(self):
        text = ' '.join(self.read('README.md').split())
        for said in ('hence wallet create', '`HENCE_MCP_WALLETS`', 'never listed', 'wallet-keys.json', 'approve Hence\'s trading key',
                     'send US dollars to a wallet of the person\'s', 'owned by one key and by nothing else', 'Hence does not hold it',
                     'the person is not an owner', 'Nobody can move it without the key', 'without the file, nobody does',
                     # what is promised and what is not
                     'Hence cannot move money out of the wallet', 'Hence can trade the wallet while its trading is on',
                     'the command cannot know whose an address is', 'the destination must be given in full with `--to`',
                     'never a check', 'is never called an empty wallet', 'Their Stop holds every wallet of that agent'):
            self.assertIn(said, text, said)
        self.assertNotIn('hence wallet send 25 --yes', text)
        # nothing in the repository still says the person can reach the wallet's money by themselves
        for name in ('README.md', 'skills/hence/SKILL.md', 'hence_cli/wallet.py', 'hence_cli/main.py', 'gateway/tools.py', 'gateway/appauth.py'):
            said = ' '.join(self.read(name).split())
            self.assertNotRegex(said, r'(?i)either of whom|signature by one of the two|two owners|and by the person|and by your Hence account|reached only by|reachable only by|only its person could reach', name)
            # the first real transfer (2026-12-09) arrived whole: Hyperliquid charges the SENDER the dollar on top
            self.assertNotRegex(said, r'(?i)keeps 1 USDC', name)

    def test_the_skill_says_when_a_wallet_is_for(self):
        text = ' '.join(self.read('skills/hence/SKILL.md').split())
        for said in ('hence wallet create', 'hence wallet trade', 'hence wallet send', 'only what was sent to it', 'Only the person can add money',
                     'they hear the risk first', 'nobody can move the money, not them and not Hence', 'It is the wallet\'s only owner',
                     'Never use `--yes` with an address the person has not confirmed', 'Never call that wallet empty',
                     'from this wallet or by making another', 'in Hence (Add funds, then Transfer)',
                     'Hyperliquid charges the sender 1 USDC on top of the amount'):
            self.assertIn(said, text, said)
        # the skill never shows a send that asks nobody without the address it goes to
        self.assertNotRegex(text, r'hence wallet send \S+ --yes')


if __name__ == '__main__':
    unittest.main()
