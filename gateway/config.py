"""Settings, read from the environment on every call, so a changed setting needs no restart
logic of its own and a test can set one without reloading anything."""
import os

VERSION = '0.1.0'
SERVER_NAME = 'hence'
SERVER_TITLE = 'Hence'


def _env(name, default=''):
    return (os.environ.get(name) or default).strip()


def active():
    """The kill switch. Strictly '1' opens the tools; anything else answers every MCP request
    with "not open yet" while /healthz stays green, so the container can run dark."""
    return _env('HENCE_MCP_ACTIVE', '0') == '1'


def app_base():
    """Where the Hence app is read from: its public address by default. A deployment that
    sits beside the app can point this at the app's private address instead; a developer can
    point it at a local app."""
    return _env('HENCE_APP_BASE', 'https://app.hence.markets').rstrip('/')


def public_base():
    """The address a person opens. Every link a tool returns starts here."""
    return _env('HENCE_PUBLIC_BASE', 'https://app.hence.markets').rstrip('/')


def host():
    return _env('HENCE_MCP_HOST', '0.0.0.0')


def port():
    return int(_env('HENCE_MCP_PORT', '4340'))


def rate_per_minute():
    """Requests per client address per minute. Hosted assistants call from a few shared
    addresses, so this is a flood guard, not a per-person quota: per-person limits need the
    identity layer and belong to the app."""
    return max(1, int(_env('HENCE_MCP_RATE_PER_MIN', '300')))


def allowed_origins():
    """Browser origins that may call the endpoint. Server-side clients (Claude, ChatGPT, Grok,
    coding agents) send no Origin and are not affected. Localhost is always allowed so a
    developer's inspector works."""
    raw = _env('HENCE_MCP_ALLOWED_ORIGINS', public_base())
    return {o.strip().rstrip('/').lower() for o in raw.split(',') if o.strip()}


def gateway_secret():
    """The secret this server signs its calls to the Hence app with (the app holds the same
    value). Shorter than 32 characters = not configured."""
    s = _env('HENCE_MCP_GATEWAY_SECRET')
    return s if len(s) >= 32 else ''


def accounts_active():
    """Whether signed-in tools exist. Needs the switch AND the secret: with either missing the
    account tools are not listed and no sign-in is advertised, so a half-configured server is
    a public read-only server, never one that asks people to sign in and then fails."""
    return _env('HENCE_MCP_ACCOUNTS', '0') == '1' and bool(gateway_secret())


def sign_in_first():
    """Whether a person must connect their Hence account before this server answers anything:
    the hello, the tool list and the tools that read public data included. Strictly '1', and
    only with sign-in on and configured, so a half-configured server never asks people for a
    sign-in it cannot complete.

    Why (decided 2026-11-23): this server is added by pasting its address, so whoever adds it
    already wants it, and a sign-in asked once, when it is added, is the step every client
    handles. A sign-in asked in the middle of a chat is not: Claude Code and Codex show the
    model an error and no button. Signed out, Hence also cannot tell one person's use from
    another's. It must be switched on only once the app lets every account connect
    (AGENT_CONNECT_PUBLIC=1 there): before that it would lock out everyone who is not on the team."""
    return accounts_active() and _env('HENCE_MCP_SIGN_IN_FIRST', '0') == '1'


def research_active():
    """Whether the tool that starts Hence research is offered. Its own switch, because it is the
    one tool that spends Hence's money; it must match the app's AGENT_RESEARCH_ACTIVE, or the
    server would ask people for a permission the app will not give."""
    return accounts_active() and _env('HENCE_MCP_RESEARCH', '0') == '1'


def spot_figures():
    """Whether a spot token's price, 24 hour change, volume, liquidity and market cap are passed
    on. They come from Hence's market snapshot, which Hence buys from a data vendor; the owner
    decided (2026-11-14) that Hence's data is served to people's agents as it is to people. On
    unless set to '0', so the figures can be withdrawn without a release if a vendor objects."""
    return _env('HENCE_MCP_SPOT_FIGURES', '1') != '0'


def trades_active():
    """Whether the tools that prepare a trade for the person are offered. Its own switch; it must
    match the app's AGENT_TRADES_ACTIVE, or the server would ask people for a permission the
    app will not give. Preparing is all there is: no tool here places an order."""
    return accounts_active() and _env('HENCE_MCP_TRADES', '0') == '1'


def trading_active():
    """Whether the tools that let a connected agent PLACE orders itself are offered: real
    Hyperliquid perpetual orders with the person's money, within the limits the person set in
    Hence. Its own switch, apart from preparing trades, because it is the one thing here that
    moves money; it must match the app's agent trading switch, or the server would ask people
    for a permission (trades:place) the app will not give. Even on, the app decides every order:
    whether this connection may trade at all, the limits, the market and the fee."""
    return accounts_active() and _env('HENCE_MCP_TRADING', '0') == '1'


def wallets_active():
    """Whether an agent can make and use a wallet of its own: a Hyperliquid account it trades
    instead of its person's, holding only what was sent to it. Needs agent trading on (the
    same trading key places its orders) and its own switch, which must match the app's
    (AGENT_WALLETS_ACTIVE there). Its tools are answered but never LISTED (tools.WALLET_TOOLS):
    each needs a signature by a key the agent keeps in a file, which the `hence` command line
    can do and an assistant in a chat cannot."""
    return trading_active() and _env('HENCE_MCP_WALLETS', '0') == '1'


def wallets_run_by_hence():
    """Whether a chat agent is offered a wallet that Hence runs for it: the second kind of agent wallet.
    The agent holds no key; Hence's server signs for the wallet inside rules its wallet provider
    enforces (approve Hence's trading key and fee, set the account mode, send money only to the
    person's own wallets on Hence). With nothing for the agent to sign, its tools can be LISTED
    (tools.OWN_WALLET_TOOLS). Strictly '1', and only on top of agent wallets (HENCE_MCP_WALLETS=1),
    so it never opens more than that switch already does; it must match the app's own switch for
    these wallets. Off, everything lists and answers as before."""
    return wallets_active() and _env('HENCE_MCP_WALLETS_RUN_BY_HENCE', '0') == '1'


def resource():
    """This server's own canonical address. A person's credential is issued for exactly this
    address, and a credential issued for any other is refused."""
    return _env('HENCE_MCP_RESOURCE', 'https://mcp.hence.markets/mcp').rstrip('/')


def auth_issuer():
    """Who signs people in: the Hence app."""
    return _env('HENCE_AUTH_ISSUER', 'https://app.hence.markets').rstrip('/')


def trusted_client_header():
    """The header a trusted proxy in front of this server uses to state the real caller, e.g.
    CF-Connecting-IP behind Cloudflare. Empty (the default) = trust nothing and use the
    connection's own address: a header anyone can send must not pick the rate-limit key."""
    return _env('HENCE_MCP_CLIENT_IP_HEADER')


def data_dir():
    """Where data/market-display.json lives (display names only)."""
    explicit = _env('HENCE_MCP_DATA_DIR')
    if explicit:
        return explicit
    return os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'data'))


MAX_BODY_BYTES = 256 * 1024
UPSTREAM_TIMEOUT_S = 20
# The server is bound to every interface and answers the internet (through a tunnel, but nothing here relies on that):
SOCKET_TIMEOUT_S = 30                  # a connection that stops sending is dropped; without it each one holds a thread for ever
MAX_CONNECTIONS = 256                  # connections served at once; past this a new one is closed, never queued without bound
MAX_UPSTREAM_BYTES = 8 * 1024 * 1024   # the largest answer read from the app (its Solana catalog is about 1.2 MB)
