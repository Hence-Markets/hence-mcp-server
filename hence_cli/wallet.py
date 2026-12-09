"""An agent wallet's key: where it is kept, and the only things it signs.

An agent wallet is a Hyperliquid account this agent trades instead of its person's, holding
only what was sent to it. It is owned, at Privy, by a key made HERE and by nothing else: Hence
does not hold the key, and the person is not an owner (a wallet with a person among its owners
is listed as one of that person's own wallets). Hence can ask the wallet for something only
with a signature by this key. That makes this file the place where the wallet's safety is
decided, in two ways.

  1. The key. One per server address, in wallet-keys.json beside the sign-in, readable only
     by its owner. It is never sent anywhere, never printed, and never replaced: a key file
     that cannot be read is an error, not "no key", because the key is the wallet's only
     owner: a new one made over it would leave the wallet's money out of anyone's reach.

  2. What the key signs. Hence builds each request and this command signs it, so a request
     is read here before it is signed, against the only three things an agent wallet is ever
     asked to do: approve Hence's trading key (which can place orders and cannot move money),
     approve Hence's fee, and send US dollars to a wallet of the person's. The typed data is
     rebuilt from scratch from the few values that may vary and compared with what was sent,
     byte for byte in its canonical form. Anything else (another action, another chain, an
     extra field, a fee above the venue's own ceiling, an amount or a destination other than
     the one asked for) is refused and nothing is signed.

What this file cannot know, and so does not pretend to check: WHOSE an address is. Hence names
the trading key, the fee's receiver and the wallet a send goes to. The first two are bounded by
what they are (a trading key cannot move money; the fee has a ceiling). The third is not, so a
send's destination is checked against the full address the caller gave, and the command line
(main.py) signs a send only for an address that was typed in full or confirmed on screen.

The signature is Privy's authorization signature: ECDSA P-256 over the RFC 8785 canonical
form of the request (https://docs.privy.io/api-reference/authorization-signatures).
"""
import json
import os
import re
import time
from decimal import Decimal, InvalidOperation, ROUND_DOWN

from . import p256
from .client import CliError
from .store import _OnlyOne, directory

KEY_FILE = 'wallet-keys.json'
ZERO = '0x' + '0' * 40
OWN_KEY_NAME = 'hence-agent-self'          # the one name Hence's trading key carries on an agent wallet
MAX_FEE_PCT = Decimal('0.1')               # Hyperliquid's own ceiling for a builder's fee on perpetuals
CLOCK_SLACK_MS = 60 * 60 * 1000            # how far a request's time may be from this machine's clock
KINDS = ('approve_key', 'approve_fee', 'send')

_ADDRESS = re.compile(r'^0x[0-9a-f]{40}$')
_TAG = re.compile(r'^0x[0-9a-f]{4}-[0-9a-f]{4}$')
_URL = re.compile(r'^https://api\.privy\.io/v1/wallets/[A-Za-z0-9_-]{1,64}/rpc$')
# [0-9], never \d: \d also matches every other script's digits, which Decimal() and int() read as the same
# numbers. A request spelled with them is not one of the three shapes, whatever value it comes to.
_RATE = re.compile(r'^(0|[1-9][0-9]{0,2})(\.[0-9]{1,6})?%$')
_AMOUNT = re.compile(r'^(0|[1-9][0-9]{0,11})\.[0-9]{2}$')
_EXPIRY = re.compile(r'^[1-9][0-9]{0,15}$')
_TYPED_AMOUNT = re.compile(r'^[0-9]{1,12}(\.[0-9]{1,18})?$')
_GROUPED_AMOUNT = re.compile(r'^[1-9][0-9]{0,2}(,[0-9]{3}){1,3}(\.[0-9]{1,18})?$')      # 0,500 is not five hundred
_HEADERS = ('privy-app-id', 'privy-idempotency-key', 'privy-request-expiry')
_DOMAIN_FIELDS = [{'name': 'name', 'type': 'string'}, {'name': 'version', 'type': 'string'},
                  {'name': 'chainId', 'type': 'uint256'}, {'name': 'verifyingContract', 'type': 'address'}]
_SHAPES = {
    'approve_key': ('HyperliquidTransaction:ApproveAgent',
                    (('hyperliquidChain', 'string'), ('agentAddress', 'address'), ('agentName', 'string'), ('nonce', 'uint64'))),
    'approve_fee': ('HyperliquidTransaction:ApproveBuilderFee',
                    (('hyperliquidChain', 'string'), ('maxFeeRate', 'string'), ('builder', 'address'), ('nonce', 'uint64'))),
    'send': ('HyperliquidTransaction:UsdSend',
             (('hyperliquidChain', 'string'), ('destination', 'string'), ('amount', 'string'), ('time', 'uint64'))),
}


class NotSigned(CliError):
    """A request this command will not sign. Nothing was signed and nothing was sent."""


# ── the key ──────────────────────────────────────────────────────────────────────────────────

class Keys:
    def __init__(self, path=None):
        self.path = path or os.path.join(directory(), KEY_FILE)

    def _read(self):
        """Every key in the file, by server address. A file that is not there is no keys; a file that is there
        and cannot be read is an error, said with its path: it is never treated as empty and written over.
        "Not there" is asked of the NAME (lexists): a link that leads nowhere (the key kept on a drive that is
        not plugged in) is a key file that cannot be read, never an empty place to write a new key."""
        if not os.path.lexists(self.path):
            return {}
        try:
            if os.stat(self.path).st_mode & 0o077:
                os.chmod(self.path, 0o600)            # someone loosened it: tighten before use
            with open(self.path) as f:
                data = json.load(f)
            servers = data['servers']
            if not isinstance(servers, dict):
                raise ValueError
            for entry in servers.values():
                p256.from_hex(entry['key'])
            return servers
        except Exception:
            raise CliError('The wallet key file %s could not be read. It was left exactly as it is, and nothing was done: '
                           'a new key over it would cut this terminal off from its wallet.' % self.path)

    def get(self, server):
        """This terminal's wallet key for `server`, or None when it has none."""
        entry = self._read().get(server)
        return p256.from_hex(entry['key']) if entry else None

    def make(self, server):
        """-> (the key for `server`, whether it was made just now). One that exists is returned and never replaced.
        A new one is on disk, and read back from it, before it is returned: a wallet is never made for a key that
        was not kept."""
        with _OnlyOne(self.path + '.lock', 30) as mine:
            if not mine:
                raise CliError('Another `hence wallet` command is running on this machine. Nothing was done; try again in a moment.')
            there = os.path.lexists(self.path)
            servers = self._read()
            if server in servers:
                return p256.from_hex(servers[server]['key']), False
            before = json.loads(json.dumps(servers))           # what was there, as read: compared again before it is replaced
            servers[server] = {'key': p256.to_hex(p256.new_key()), 'made_at': int(time.time())}
            folder = os.path.dirname(self.path)
            os.makedirs(folder, mode=0o700, exist_ok=True)
            tmp = '%s.%d.tmp' % (self.path, os.getpid())
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, 'w') as f:
                    json.dump({'servers': servers}, f)
                    f.flush()
                    os.fsync(f.fileno())
                # Whole file or nothing: never half a key. And the FIRST key file is made only if none is there
                # (a hard link fails when the name exists), so two runs that both found no file cannot both
                # write one: the marker above is taken over when it looks left behind, and two runs can take it
                # over at once. The loser reads the winner's key below instead of keeping one nobody stored.
                # A file that IS there is replaced only if it still holds what this run read: another run's
                # key, written since, is never dropped by writing this run's older copy over it. (Between that
                # look and the replace there is still an instant; `hence wallet create` checks the key again
                # after the wallet is made, and shows no wallet for a key that is no longer the one kept.)
                if there:
                    if self._read() != before:
                        raise CliError('The wallet key file %s changed while a key was being made (another `hence wallet` command '
                                       'wrote to it). Nothing was done; run the command again.' % self.path)
                    os.replace(tmp, self.path)
                else:
                    try:
                        os.link(tmp, self.path)
                    except FileExistsError:
                        pass
                    except OSError:
                        os.replace(tmp, self.path)     # a disk with no hard links: as before
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            _sync_folder(folder)
            kept = self._read().get(server)
            if kept and kept['key'] != servers[server]['key'] and not there:
                return p256.from_hex(kept['key']), False       # another run made the file first: its key is the one kept
            if not kept or kept['key'] != servers[server]['key']:
                raise CliError('The wallet key could not be kept in %s. Nothing was done.' % self.path)
            return p256.from_hex(kept['key']), True


def _sync_folder(folder):
    """The folder's own record of the new file, pushed to disk where the system allows it: the key is on disk
    before a wallet is made for it, and that includes its name."""
    try:
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


# ── what is signed ───────────────────────────────────────────────────────────────────────────

def canonical(value):
    """RFC 8785 for what a request is made of: objects with plain ASCII keys, lists, text, whole numbers, true,
    false and null. A fraction is refused: its canonical spelling is JavaScript's, which Python does not share,
    and a signature over another spelling is a signature Privy refuses."""
    def check(v):
        if v is None or isinstance(v, bool):
            return
        if isinstance(v, int):
            if abs(v) >= 2 ** 53:
                raise ValueError
            return
        if isinstance(v, str):
            v.encode('utf-8')
            return
        if isinstance(v, list):
            for item in v:
                check(item)
            return
        if isinstance(v, dict):
            for k, item in v.items():
                if not isinstance(k, str) or not k.isascii():
                    raise ValueError
                check(item)
            return
        raise ValueError
    check(value)
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def _typed(kind, message):
    primary, fields = _SHAPES[kind]
    return {'types': {'EIP712Domain': _DOMAIN_FIELDS, primary: [{'name': n, 'type': t} for n, t in fields]}, 'primary_type': primary,
            'domain': {'name': 'HyperliquidSignTransaction', 'version': '1', 'chainId': 42161, 'verifyingContract': ZERO},
            'message': message}


def tag(address):
    return '%s-%s' % (address[:6], address[-4:])


def is_address(text):
    """A wallet's whole address (0x and 40 hex characters), as opposed to its short tag."""
    return isinstance(text, str) and bool(_ADDRESS.fullmatch(text.lower()))


def is_tag(text):
    return isinstance(text, str) and bool(_TAG.fullmatch(text.lower()))


def dollars(text):
    """A typed amount -> Decimal to the cent, rounded down, or a CliError. Never a float: this is money. Plain
    digits only (25, 25.5, $1,000.00): no exponent, no other script's digits, nothing Decimal would guess at.
    A comma is a thousands separator, in groups of three, or the amount is refused: "1,25" read with its comma
    dropped is $125, a hundred times what someone who writes decimals with a comma meant."""
    spelled = str(text).strip()
    if spelled.startswith('$'):
        spelled = spelled[1:]
    if ',' in spelled:
        if not _GROUPED_AMOUNT.fullmatch(spelled):
            raise CliError('The amount must be a number of US dollars, like 25 or 25.50. A comma only separates thousands (1,250.00); '
                           'cents follow a point.')
        spelled = spelled.replace(',', '')
    if not _TYPED_AMOUNT.fullmatch(spelled):
        raise CliError('The amount must be a number of US dollars, like 25 or 25.50.')
    try:
        value = Decimal(spelled).quantize(Decimal('0.01'), rounding=ROUND_DOWN)
    except (InvalidOperation, ValueError):
        raise CliError('The amount must be a number of US dollars, like 25 or 25.50.')
    if value <= 0:                                 # after rounding: half a cent is not "above 0", it is nothing to send
        raise CliError('The amount must be at least one cent.')
    return value


def read(kind, request, now_ms, amount=None, to=None):
    """What `request` would have the wallet do, as a few plain values, after checking that it is exactly one of
    the three things an agent wallet signs and nothing more. Raises NotSigned otherwise.

    `kind`: what was asked for. `amount` (Decimal) and `to` (an address, a tag, or None) are what a send was
    asked with: the request must send exactly that amount. `to` as a whole ADDRESS must be the destination,
    character for character: that is the check that counts. `to` as a short tag only says which of the person's
    wallets was meant (eight characters of forty, which an address can be made to match), and None checks
    nothing: the caller decides what to do with the destination this returns, before anything is signed."""
    def no(why):
        return NotSigned('Hence asked this wallet\'s key to sign something this command does not sign (%s). '
                         'Nothing was signed and nothing was sent.' % why)
    try:
        if kind not in KINDS or not isinstance(request, dict) or set(request) != {'url', 'body', 'headers'}:
            raise no('not a request to sign')
        url, body, headers = request['url'], request['body'], request['headers']
        if not isinstance(url, str) or not _URL.fullmatch(url):
            raise no('its address is not a Privy wallet\'s')
        if not isinstance(headers, dict) or set(headers) != set(_HEADERS) or not all(isinstance(v, str) and v for v in headers.values()):
            raise no('unexpected headers')
        expiry = headers['privy-request-expiry']
        if not _EXPIRY.fullmatch(expiry) or not now_ms < int(expiry) <= now_ms + CLOCK_SLACK_MS:
            raise no('it has expired, or would stay good for too long; check this machine\'s clock')
        if not isinstance(body, dict) or set(body) != {'method', 'params'} or body['method'] != 'eth_signTypedData_v4' \
                or not isinstance(body['params'], dict) or set(body['params']) != {'typed_data'}:
            raise no('not a request for a typed-data signature')
        typed = body['params']['typed_data']
        message = typed.get('message') if isinstance(typed, dict) else None
        primary, fields = _SHAPES[kind]
        if not isinstance(message, dict) or set(message) != {n for n, _ in fields} or message['hyperliquidChain'] != 'Mainnet':
            raise no('not the %s it was asked for' % kind.replace('_', ' '))
        when = message['time' if kind == 'send' else 'nonce']
        if not isinstance(when, int) or isinstance(when, bool) or abs(when - now_ms) > CLOCK_SLACK_MS:
            raise no('it is dated far from now; check this machine\'s clock')
        if kind == 'approve_key':
            said = {'agent_address': message['agentAddress'], 'agent_name': message['agentName']}
            if not isinstance(said['agent_address'], str) or not _ADDRESS.fullmatch(said['agent_address']) or said['agent_name'] != OWN_KEY_NAME:
                raise no('not Hence\'s trading key for an agent wallet')
        elif kind == 'approve_fee':
            said = {'rate': message['maxFeeRate'], 'builder': message['builder']}
            if not isinstance(said['rate'], str) or not _RATE.fullmatch(said['rate']) or Decimal(said['rate'][:-1]) > MAX_FEE_PCT \
                    or not isinstance(said['builder'], str) or not _ADDRESS.fullmatch(said['builder']):
                raise no('a fee above %s%% of an order, or not a fee approval' % MAX_FEE_PCT)
        else:
            said = {'destination': message['destination'], 'amount': message['amount']}
            if not isinstance(said['destination'], str) or not _ADDRESS.fullmatch(said['destination']) \
                    or not isinstance(said['amount'], str) or not _AMOUNT.fullmatch(said['amount']):
                raise no('not a transfer of US dollars to a wallet')
            if amount is None or Decimal(said['amount']) != amount:
                raise no('it sends $%s, not the amount asked for' % said['amount'])
            if to is not None and str(to).lower() != (said['destination'] if is_address(to) else tag(said['destination'])):
                raise no('it sends to %s, not the wallet asked for' % said['destination'])
        # everything that may vary has been read: the rest must be exactly what this command would have written
        if canonical(typed) != canonical(_typed(kind, message)):
            raise no('not the %s it was asked for' % kind.replace('_', ' '))
        canonical(request)
    except NotSigned:
        raise
    except Exception:
        raise no('it could not be read')
    return dict(said, kind=kind)


def authorize(key, request):
    """The key's signature over `request`, as Privy takes it. Only ever called on a request `read` passed."""
    return p256.sign(key, canonical({'version': 1, 'method': 'POST', 'url': request['url'], 'body': request['body'],
                                     'headers': request['headers']}))
