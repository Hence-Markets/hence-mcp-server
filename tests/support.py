"""Shared test helpers: fixtures and a stand-in for the app."""
import copy
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
T1 = '11111111-1111-4111-8111-111111111111'
T2 = '22222222-2222-4222-8222-222222222222'


def fixture(name):
    with open(os.path.join(HERE, 'fixtures', name + '.json'), encoding='utf-8') as f:
        return json.load(f)


class StubUpstream:
    """Answers get_json from a table of path -> payload | Exception. Records every call, so a
    test can assert what was (and was not) read."""

    def __init__(self, routes=None):
        self.routes = dict(routes or {})
        self.calls = []

    def get_json(self, path, query=None, ttl=0, keep=None, timeout=None, before_read=None):
        if before_read is not None:
            before_read()                                      # as Upstream does on a read it does not hold: this stub holds nothing
        self.calls.append((path, dict(query or {})))
        if path not in self.routes:
            raise AssertionError('unexpected upstream read: %s' % path)
        answer = self.routes[path]
        if isinstance(answer, BaseException):
            raise answer
        out = answer(dict(query or {})) if callable(answer) else copy.deepcopy(answer)
        return keep(out) if keep is not None else out          # as Upstream does: the caller keeps one figure of a large answer

    def read(self, path):
        """Every query this path was read with, in order."""
        return [q for p, q in self.calls if p == path]


def standard_routes():
    ws = '/api/thesis-workspace'
    return {
        ws + '/catalogue': fixture('catalogue'),
        ws + '/discovery/features': fixture('features'),
        ws + '/theses/' + T1: fixture('thesis'),
        ws + '/theses/' + T1 + '/performance': fixture('performance'),
        ws + '/theses/' + T1 + '/related': fixture('related'),
        # a list row's figure: the first thesis has a best view, the second has no view that counts
        ws + '/theses/' + T1 + '/best-view': fixture('best_view'),
        ws + '/theses/' + T2 + '/best-view': {'thesis_id': T2, 'version': 3, 'best': None},
        '/api/screener/hl': fixture('screener_hl'),
        '/api/screener/spot': fixture('screener_spot'),
        # outcome markets: one two-sided market, one question with two answers, one that has settled
        '/api/hip4/events': fixture('hip4_events'),
        # Hence's Solana catalog: a stock with two issuers' tokens, one whose first token is halted, one halted everywhere, one not offered
        '/api/solana/assets': fixture('solana_assets'),
        '/api/config': {'solanaSpot': True, 'solanaResearch': True},
    }
