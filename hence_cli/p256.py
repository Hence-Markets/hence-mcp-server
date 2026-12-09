"""ECDSA over P-256 with SHA-256, in plain Python: the key an agent wallet is owned by.

Why it is written here and not imported: this command installs with no dependencies (a person
pastes one line and has it), and Python's standard library has no elliptic-curve signer. What
is needed is small and fixed: make a key, say its public half the way Privy registers it, and
sign a short text. Nothing else is here.

  * The nonce is RFC 6979's: made from the key and the message, never from a random source. A
    repeated or guessable nonce gives the key away, and this cannot repeat one for two messages.
  * Every signature is verified against the public key before it is returned (`sign`). A fault
    in the arithmetic then shows as a refusal here, never as a wrong signature sent to Privy,
    which would keep the refusal under that request.
  * This arithmetic takes a different time for different keys. That matters where an attacker
    can time many signatures closely; this signs a handful of requests on its owner's machine,
    each followed by network calls far longer than the signature. It is not a signer for a
    server that signs on demand for strangers.

Tests pin RFC 6979's own vectors for this curve, and the public key's encoding.
"""
import base64
import hashlib
import hmac
import secrets

P = 0xffffffff00000001000000000000000000000000ffffffffffffffffffffffff
A = P - 3
B = 0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b
N = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551
G = (0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296,
     0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5)
# DER SubjectPublicKeyInfo for an uncompressed P-256 point: everything before the 0x04 and the two coordinates
_SPKI = bytes.fromhex('3059301306072a8648ce3d020106082a8648ce3d030107034200')


class BadKey(ValueError):
    pass


def _add(p, q):
    """p + q on the curve. None is the point at infinity."""
    if p is None:
        return q
    if q is None:
        return p
    (x1, y1), (x2, y2) = p, q
    if x1 == x2:
        if (y1 + y2) % P == 0:
            return None
        m = (3 * x1 * x1 + A) * pow(2 * y1, -1, P) % P
    else:
        m = (y2 - y1) * pow(x2 - x1, -1, P) % P
    x3 = (m * m - x1 - x2) % P
    return x3, (m * (x1 - x3) - y1) % P


def _times(k, p):
    out = None
    while k:
        if k & 1:
            out = _add(out, p)
        p = _add(p, p)
        k >>= 1
    return out


def _on_curve(p):
    return p is not None and 0 <= p[0] < P and 0 <= p[1] < P and (p[1] * p[1] - (p[0] ** 3 + A * p[0] + B)) % P == 0


def new_key():
    """A new private key: a number from 1 to N-1, from the system's own random source."""
    return secrets.randbelow(N - 1) + 1


def check_key(d):
    if not isinstance(d, int) or isinstance(d, bool) or not 1 <= d < N:
        raise BadKey('not a P-256 private key')
    return d


def to_hex(d):
    return '%064x' % check_key(d)


def from_hex(text):
    if not isinstance(text, str) or len(text) != 64:
        raise BadKey('not a P-256 private key')
    try:
        return check_key(int(text, 16))
    except ValueError:
        raise BadKey('not a P-256 private key')


def public_point(d):
    return _times(check_key(d), G)


def public_key(d):
    """The public key as Privy registers it and Hence finds a wallet by: base64 of the DER
    SubjectPublicKeyInfo."""
    x, y = public_point(d)
    return base64.b64encode(_SPKI + b'\x04' + x.to_bytes(32, 'big') + y.to_bytes(32, 'big')).decode()


def _nonce(d, digest):
    """RFC 6979, section 3.2, for SHA-256 and a 256-bit curve (so no bits are cut from either)."""
    x, h1 = d.to_bytes(32, 'big'), (int.from_bytes(digest, 'big') % N).to_bytes(32, 'big')
    v, k = b'\x01' * 32, b'\x00' * 32
    k = hmac.new(k, v + b'\x00' + x + h1, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b'\x01' + x + h1, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        candidate = int.from_bytes(v, 'big')
        if 1 <= candidate < N:
            yield candidate
        k = hmac.new(k, v + b'\x00', hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def sign_numbers(d, message):
    """-> (r, s) over SHA-256 of `message` (bytes)."""
    check_key(d)
    digest = hashlib.sha256(message).digest()
    e = int.from_bytes(digest, 'big')
    for k in _nonce(d, digest):
        r = _times(k, G)[0] % N
        s = pow(k, -1, N) * (e + r * d) % N
        if r and s:
            return r, s


def verify_numbers(point, message, r, s):
    if not _on_curve(point) or not (1 <= r < N and 1 <= s < N):
        return False
    e = int.from_bytes(hashlib.sha256(message).digest(), 'big')
    w = pow(s, -1, N)
    found = _add(_times(e * w % N, G), _times(r * w % N, point))
    return found is not None and found[0] % N == r


def _der_integer(n):
    raw = n.to_bytes(32, 'big').lstrip(b'\x00') or b'\x00'
    if raw[0] & 0x80:
        raw = b'\x00' + raw                         # DER integers are signed: a leading zero keeps it positive
    return b'\x02' + bytes([len(raw)]) + raw


def der(r, s):
    body = _der_integer(r) + _der_integer(s)        # at most 70 bytes, so one length byte
    return b'\x30' + bytes([len(body)]) + body


def sign(d, text):
    """The signature Privy takes as `privy-authorization-signature`: base64 of the DER signature over the
    UTF-8 of `text`. Checked against the public key before it is returned."""
    message = text.encode('utf-8')
    r, s = sign_numbers(d, message)
    if not verify_numbers(public_point(d), message, r, s):
        raise BadKey('the signature did not verify')
    return base64.b64encode(der(r, s)).decode()
