"""Reads of the Hence app, with a short cache.

The one rule: a read that did not answer is an error the caller must surface, never an empty
list or a zero. So nothing here returns a default. `Unavailable` means "Hence did not answer";
`NotFound` means "Hence answered that there is no such thing". Only a 200 with a JSON body is
cached, so a failure is retried on the next call instead of being replayed as if it were data.
"""
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config


class Unavailable(Exception):
    """The app did not give a usable answer (down, slow, 5xx, not JSON)."""

    def __init__(self, what, status=None):
        super().__init__(what)
        self.status = status


class NotFound(Exception):
    """The app answered, and the answer is that this does not exist or is not public. `said` is
    the app's own answer when it was a JSON object, else None. One caller needs it: a read the
    app does not serve at all is a bare 404, and "that market is not listed" is a 404 that says
    so, and the two are different things to tell a person."""

    def __init__(self, what, said=None):
        super().__init__(what)
        self.said = said


class Expired(Exception):
    """The app answered 409: a saved selection (a results page) is no longer valid."""


def _fetch(url, timeout):
    """-> (status, bytes). Raises OSError family on transport failure."""
    req = urllib.request.Request(url, headers={
        'Accept': 'application/json',
        # a plain, honest agent string; some edges refuse the default Python one
        'User-Agent': 'Mozilla/5.0 (compatible; HenceMCP/%s)' % config.VERSION,
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            # one byte past the cap tells "too large" from "exactly the cap"; a larger body is not an answer
            raw = r.read(config.MAX_UPSTREAM_BYTES + 1)
            if len(raw) > config.MAX_UPSTREAM_BYTES:
                return 502, b''
            return r.status, raw
    except urllib.error.HTTPError as e:
        return e.code, e.read(64 * 1024) if hasattr(e, 'read') else b''


class Upstream:
    """`fetch` and `clock` are injectable so the tests need no network and no sleeping."""

    MAX_ENTRIES = 512

    def __init__(self, base=None, fetch=_fetch, clock=time.time):
        self._base = base
        self._fetch = fetch
        self._clock = clock
        self._cache = {}
        self._lock = threading.Lock()

    def base(self):
        return (self._base or config.app_base()).rstrip('/')

    def get_json(self, path, query=None, ttl=0, keep=None, timeout=None, before_read=None):
        """GET base+path?query as JSON. `path` is built by the caller from validated parts only.
        `timeout` (seconds) is for the one read that is known to be slow when the app has not
        worked it out yet; everything else waits config.UPSTREAM_TIMEOUT_S.

        `keep`, when given, is applied to the answer, and ITS result is what is returned and
        remembered for `ttl`: a caller that needs one figure out of a large answer (a list row's
        price history is a number; the app's answer carries a year of daily points) does not hold
        the whole answer in memory. What `keep` raises is the caller's, and nothing is remembered.

        `before_read`, when given, is called just before the app is asked, and only then: an answer
        still held is served without it. It is where a caller counts the reads it allows itself; what
        it raises is the caller's, and the app is not asked."""
        qs = urllib.parse.urlencode([(k, v) for k, v in (query or {}).items() if v not in (None, '')])
        url = self.base() + path + ('?' + qs if qs else '')
        held = url if keep is None else url + ' kept'       # a space is in no URL: the two can never be mistaken
        now = self._clock()
        if ttl:
            with self._lock:
                hit = self._cache.get(held)
                if hit and hit[0] > now:
                    return hit[1]
        if before_read is not None:
            before_read()
        try:
            status, raw = self._fetch(url, timeout or config.UPSTREAM_TIMEOUT_S)
        except Exception as e:  # transport: DNS, refused, timeout, TLS
            raise Unavailable('Hence could not be reached (%s)' % e.__class__.__name__)
        if status == 404:
            try:
                said = json.loads(raw.decode('utf-8'))
            except Exception:
                said = None
            raise NotFound(path, said if isinstance(said, dict) else None)
        if status == 409:
            raise Expired(path)
        if status != 200:
            raise Unavailable('Hence answered %s' % status, status)
        try:
            data = json.loads(raw.decode('utf-8'))
        except Exception:
            raise Unavailable('Hence gave an answer that could not be read')
        if keep is not None:
            data = keep(data)
        if ttl:
            with self._lock:
                if len(self._cache) >= self.MAX_ENTRIES:
                    # drop what has expired, then the oldest: bounded memory under any traffic
                    for k in [k for k, v in self._cache.items() if v[0] <= now]:
                        self._cache.pop(k, None)
                    # Oldest first, but an answer to a caller-chosen query goes before a whole list read
                    # (a screener, the Solana catalog: a URL with no query). Otherwise a caller spraying
                    # search words would push those large reads out and make every call re-read the app.
                    while len(self._cache) >= self.MAX_ENTRIES:
                        keyed = next((k for k in self._cache if '?' in k), None)
                        self._cache.pop(keyed if keyed is not None else next(iter(self._cache)))
                self._cache[held] = (now + ttl, data)
        return data
