# Hence MCP server

The door AI agents use to read [Hence](https://app.hence.markets). Connect it to Claude,
ChatGPT, Grok or a coding agent and ask "what does Hence have on AI capex?" or "where can I
trade OpenAI exposure?" and get real theses and markets back, with links into the app.

Hence turns a belief about the world into a researched basket of holdings across perpetuals,
spot tokens and outcome markets, and tracks it. This server is a small
[Model Context Protocol](https://modelcontextprotocol.io) server (Streamable HTTP) in front of
the Hence app.

**It reads, and it can leave a draft.** It holds no key to anyone's money and no database. Its
public tools read what the Hence app already shows a signed-out visitor. A person can also
connect their Hence account; then it can read their own theses and positions, and put a
thesis the agent wrote into their library as a private draft for them to review. It cannot
create an account or publish a thesis. It places a trade only where agent trading is switched
on and the person has turned it on in Hence for that agent, within limits they set there
([Placing a trade](#placing-a-trade-agent-trading)); otherwise, to act on anything, a person
opens the returned link in Hence.

> This replaces the earlier TypeScript server (v0.1), which wrapped a previous Hence API that
> no longer exists. Its tool names (`hence_start_market_workflow` and the rest) are gone.

## Tools

| Tool | What it reads |
|---|---|
| `search_theses` | Public theses, by words, basket (perps or spot) and order; paged with a cursor. Each row carries `best_history`, the figure its row on Hence Discover shows |
| `get_thesis` | One thesis: the claim, holdings with weights and reasons, other baskets, sources, checkpoints, and a price history for a chosen period and basket |
| `get_featured_theses` | Today's featured selection |
| `search_markets` | What trades on Hence and where: perpetuals with live price, funding and open interest, Robinhood Chain spot tokens, stocks and tokens on Solana (one row per stock), and outcome (event) markets on Hyperliquid, one row per side |
| `get_asset` | Research on one asset: its live price on each venue, 90 days of daily prices, and for a listed company its profile, analyst ratings and targets, insider trades, earnings, headlines, fundamentals and Hence's own daily analysis. Also answers for a US-listed company Hence does not trade |
| `get_price_history` | One perpetual's own candles (open, high, low, close, volume) at 1h, 4h or 1d, over a window from a fixed table |
| `get_market_movers` | Hence's perpetuals ranked one way: largest 24h rises or falls, most volume or open interest, dearest funding for longs or for shorts |
| `get_memecoins` | The memecoins Hence lists, ranked one way: Hyperliquid's memecoin perpetuals and the memecoins on Robinhood Chain, by rise or fall, volume, net buying or selling, holders gained, or growth in open interest |
| `get_polymarket_odds` | A search of Polymarket's events and what their open markets price: each outcome's price, best bid and ask, volume and liquidity |
| `get_podcast_calls` | Trade calls from the podcasts and newsletters Hence follows: who said to buy or sell what, where and when, and how the asset has moved since. With a ticker, the calls on that asset and how they split |
| `get_market_news` | The latest headlines: crypto market-wide, or eight large US technology companies. Title, publisher, time and link |
| `get_thesis_guide` | How to write a Hence thesis yourself: the method and the `hence-thesis/1` format |

With sign-in switched on there are up to thirteen more, each touching only the connected person's own account.
Five of them change something: `save_thesis_draft` leaves a draft, `start_thesis_research` starts the
person's own research run, `propose_trade` and `propose_basket` prepare a trade for the person to review
and sign in Hence, and `place_trade` places a real order, where agent trading is on.
None publishes on the agent's say-so, and only `place_trade` places an order.

| Tool | What it reads | Needs |
|---|---|---|
| `get_my_account` | The connected person's Hence username | Their Hence account connected, permission `account:read` |
| `list_my_theses` | Their theses: written, saved, followed, held on paper or archived, private ones included, each with its `best_history` | `theses:read` |
| `get_my_thesis` | One of them in full, with versions and a price history | `theses:read` |
| `get_my_portfolio` | Open perpetual positions read live, the Hyperliquid account's value and available cash (by its account mode), outcome-market positions, realized trading results, and the last account value Hence recorded. With `include_spot`, Robinhood Chain tokens and wallet stablecoins too. It says what it does not include, and never adds the parts into one total | `portfolio:read` |
| `check_thesis` | Hence's verdict on a thesis the agent wrote: every problem at once, warnings, and the thesis as Hence would store it. Saves nothing | `theses:write` |
| `save_thesis_draft` | Puts that thesis in the person's Hence library as a private draft | `theses:write` |
| `get_thesis_research` | The state of a Hence research run: what it is doing now, or the thesis once there is one. Without a run id, what is in progress and what recently finished | `theses:read` |
| `start_thesis_research` | Asks Hence to research an idea for the person, steered by their guidance, must-include and exclude lists and venue. Takes 20 to 40 minutes and counts toward their daily limit. Offered only with `HENCE_MCP_RESEARCH=1` | `theses:research` |
| `propose_trade` | Prepares one order for the person to review and sign in Hence: a perpetual (side, size, leverage, market or limit), or a purchase in dollars of a Robinhood Chain token, of a stock on Solana, or of one side of an outcome market. Places nothing. Offered only with `HENCE_MCP_TRADES=1` | `trades:propose` |
| `propose_basket` | Prepares buying one thesis's basket: the thesis, the money put in, optionally which basket and a leverage. Buys nothing. Offered only with `HENCE_MCP_TRADES=1` | `trades:propose` |
| `get_trade_proposals` | Where a prepared trade stands: waiting, opened, placed (and whether the venue's record confirms the fill), dismissed, expired or withdrawn. Offered only with `HENCE_MCP_TRADES=1` | `trades:propose` |
| `get_trading_status` | Whether the person has turned on agent trading for this connection, the limits they set (per order, per day, leverage, slippage, until when), how much of today's limit is used and left, and the agent's recent orders with what filled. Offered only with `HENCE_MCP_TRADING=1` | `trades:place` |
| `place_trade` | Places a REAL Hyperliquid perpetual order with the person's money, at once: a market, a side, a size in dollars, optionally a leverage, or a close of their position. Hence checks it against their limits and answers what the venue did. Offered only with `HENCE_MCP_TRADING=1` | `trades:place` |
| `get_own_wallet` | The wallet Hence runs for this agent, if it has one: its address, what it holds and can send back, positions, account mode, whether trading is on and within what limits, the person's wallets money can go back to, and the last steps Hence took. Offered only with `HENCE_MCP_WALLETS_RUN_BY_HENCE=1` | `trades:place` |
| `create_own_wallet` | Makes that wallet. Asked again, it is the same wallet. Offered only with `HENCE_MCP_WALLETS_RUN_BY_HENCE=1` | `trades:place` |
| `set_own_wallet_trading` | Turns its trading on within limits, or off. Hence's server takes each step itself and answers them one by one. Offered only with `HENCE_MCP_WALLETS_RUN_BY_HENCE=1` | `trades:place` |
| `send_from_own_wallet` | Sends US dollars from it to one of the person's own wallets on Hence, and nowhere else. Cannot be undone. Offered only with `HENCE_MCP_WALLETS_RUN_BY_HENCE=1` | `trades:place` |

Few tools on purpose. A caller pays for every tool description on every turn; the whole list
is about a thousand tokens.

## Writing the thesis yourself

An agent does not have to ask Hence to research an idea. It can do the thinking itself, with
its own model and sources, and hand Hence the result:

1. `get_thesis_guide` gives the method and the format (`skills/hence/write-a-thesis.md` is the
   same text).
2. `search_markets` finds each holding; its `market_id` goes into the thesis unchanged.
3. `check_thesis` returns every problem at once. Holdings are matched to Hence's own listings,
   and their names and venues come from Hence, not from the agent.
4. The agent shows the person the thesis. If they agree, `save_thesis_draft` puts it in their
   Hence library as a private draft, labelled as written by that agent.
5. The person opens the draft in Hence, changes what they want and saves it. That save is
   what makes it a thesis. Nothing an agent sends becomes one on its own.

This costs Hence no research run, and the person gets a basket shaped to what they asked for.

## Asking Hence to research it

The other way to get a thesis: `start_thesis_research` runs the same build the app runs when a
person types an idea. It reads the idea, screens the whole catalogue and builds a basket, in
20 to 40 minutes. The person steers it through their agent with `guidance`, `must_include`,
`exclude` and `basket`. It returns a run id; `get_thesis_research` says what it is doing and,
when it finishes, where the thesis is. Hence also notifies the person in the app.

**Being told when it finishes.** The server speaks the protocol's tasks extension
(`io.modelcontextprotocol/tasks`, revision 2026-07-28). A client that declares the extension on
its request gets a task handle back from `start_thesis_research` instead of a result, polls
`tasks/get`, and tells the person when the research is done; the Claude Code command line does
this today. A client that does not declare it gets the ordinary result and checks back with
`get_thesis_research`, as before.

- The task **is** the person's research run in Hence. Its id is the run's id and its state is
  read from the app under the person's connection on every poll, so this server stores
  nothing and a restart loses nothing.
- A task is returned only for a run the app said it started: never for a refusal, and never
  to a client that did not declare the extension on that request.
- A run that ends without a thesis is a completed task that says what happened. A read that
  fails is "poll again", never a finished task.
- `tasks/cancel` is acknowledged, and nothing is sent to Hence: a run is not stopped once it
  has started. `tasks/update` is refused, because a run never waits for input.

It is the one tool that spends Hence's money, so it has its own switch (`HENCE_MCP_RESEARCH`,
which must match the app's `AGENT_RESEARCH_ACTIVE`), its own permission, and counts toward the
person's daily research limit. The same request on the same day reaches the same run, so a
retry never starts a second one.

## Researching one asset

`get_asset` is Hence as a research desk. It takes a market id from `search_markets` or a
plain ticker and returns the sections asked for: `quote`, `history`, `profile`, `analysts`,
`insiders`, `earnings`, `news`, `fundamentals`, `analysis`. Left out, it returns the first three.

- It is one read of the app (`GET /api/research/asset`). The sections are named by allowlist;
  each section's contents are the app's own, passed on as plain data bounded in depth and size
  (`shape.plain`), not field by field. The server refuses an answer in which a section is null without the app saying
  why (`unavailable`: it could not be read; `not_applicable`: it does not exist for this kind
  of asset).
- No argument is a date, a limit or a page: a caller cannot vary what the app asks its data
  vendors for.
- A company Hence does not trade is answered too, marked research only.
- The card draws the price line from the daily closes it was given. Fewer than two points
  draws no line.

It needs the app's `ASSET_RESEARCH_ACTIVE=1`; without it the tool answers that nothing was found.

## Market data for an agent's own analysis

An agent that does its own thinking needs Hence's data more than Hence's conclusions. Two
reads serve that, and neither starts a model or a research run.

`get_price_history` is one perpetual's candles as the venue has them. `get_asset`'s `history`
is 90 daily closes; this is the open, high, low, close and volume of each candle, by the hour
as well as by the day.

| `interval` | `days` it can be asked over | Left out |
|---|---|---|
| `1h` | 7, 30 | 7 |
| `4h` | 7, 30, 90 | 30 |
| `1d` | 30, 90, 365 | 90 |

- It is one read of the app (`GET /api/research/history`), always sent in the same form. No
  other interval or window is served, so a caller cannot multiply the app's venue reads by
  varying a number, and no window is longer than the venue returns in one answer.
- The candles leave by allowlist. One row that does not read as a candle refuses the whole
  answer. The range, the high and low and the change are worked out here from the rows passed
  on, so the summary cannot disagree with the candles under it.
- `last_candle` says whether the newest candle is still trading, just closed, or `not recent`
  (the venue makes a candle only for a period with a trade in it, so a thin market's newest
  candle can be hours old and its close is not the current price). `covers_days_asked` is false
  when the candles start after the window does or stop before now. Either is null when the app
  did not say.
- An answer whose interval or window is not the one asked for is refused.
- A plain ticker reads its largest market and the answer names it (`asset.market_id`). When
  the app could only read some venues it refuses a ticker, because the largest market it read
  may not be the ticker's largest.
- "Not found" is told apart by the app's own answer: a market Hence does not list is one
  sentence, a Hence that does not serve this read is another.
- It needs the app's `ASSET_RESEARCH_ACTIVE=1`, like `get_asset`.

`get_market_movers` ranks the perpetuals in the app's own market list (`GET /api/screener/hl`,
the read `search_markets` already makes): `gainers`, `losers`, `volume`, `open_interest`,
`funding_high`, `funding_low`, for every venue or for Hyperliquid's own book (crypto) or its
builder venues (stocks, indices, commodities, currencies, pre-IPO valuations).

- A market whose figure was not read is left out and counted (`left_out.no_figure`), never
  ranked as zero. The app writes a volume or an open interest it did not read as 0, so a 0
  there is treated as unread.
- Markets under `min_volume_usd` (one million dollars of 24h volume unless told otherwise) are
  left out and counted, so a thin market's jump does not lead the list.
- `gainers` holds only markets that rose and `losers` only ones that fell. An empty list with
  a `note` means none did. A market list that could not be read, or in which no row is a
  market with a price, is an error.
- When a venue did not answer, the app serves the rest of its list and says so. The ranking
  and `search_markets` both pass that on as `incomplete`.
- Spot tokens and outcome markets are not ranked here: their figures come from a snapshot
  that can be hours old and would not compare with a live perp's. `get_memecoins` does rank
  Robinhood Chain memecoins beside the memecoin perpetuals, marks each row with its kind and
  says how old the snapshot is.
- With nothing to rank, the note is a sentence about the markets that were compared, and it
  counts the ones whose figure was not read.

## Memecoins, Polymarket odds, calls and news

Four reads of routes the Hence app already serves to its own pages. Each is made in one fixed
form, each keeps only an allowlist of the answer (the rest is never held), and each tells a
read that failed from an empty answer. A caller chooses a rank, a few words, a ticker or a
feed, and nothing else of the request.

`get_memecoins` ranks the app's memecoin list (`GET /api/trenches`): `gainers`, `losers` and
`volume` across both venues, `net_buying`, `net_selling` and `holder_growth` for Robinhood
Chain, `open_interest_growth` for the perpetuals.

- A rank only one venue has a figure for ranks that venue. Asked for the other, it is refused
  before anything is read.
- A venue the app could not read is named in `incomplete` and left out of the ranking; when it
  is the only venue asked for, the answer is an error. An empty list for a venue is treated
  the same way: it is "could not see it", never "nothing there".
- A figure that was not read is counted under `left_out.no_figure` and never ranked as zero.
  Markets under `min_volume_usd` (25,000 dollars unless told otherwise) are counted too. A
  market that simply did not rise (or fall, or gain) is in neither count.
- "No memecoin rose" is said only of markets that were compared. When not one had the figure
  and met the floor, and some had no figure, the answer is an error: nothing is known of them.
- Perpetuals carry the venue's current figures. Robinhood Chain rows come from the app's
  snapshot of the chain, which can be hours old. `spot_figures_as_of_unix` is that snapshot's
  time when the app passes it on, and null when it does not.
- The list's social figures (mentions, narratives) are not passed on.
- Robinhood Chain figures are a data vendor's. `HENCE_MCP_SPOT_FIGURES=0` withdraws them from
  this tool as it does from `search_markets`: the tool then ranks the perpetuals alone, says
  so, and refuses the ranks only Robinhood Chain has.
- A token's name and symbol are passed on as one line each, whatever their creator wrote.

`get_polymarket_odds` searches Polymarket through the app's proxy
(`GET /api/poly/gamma/public-search`) for 3 to 80 characters of words, lower-cased and
single-spaced so one search has one spelling.

- Only open markets of open events. An event lists its ten busiest markets and counts the
  rest (`markets_not_shown`).
- A price is from 0 to 1, or null when it did not read as one. `thin` marks a market with no
  two-sided quote or with bid and ask more than 10 points apart: its price is not the odds.
- "No open market matches" is said only when Polymarket's own count says nothing matched, and
  "every match is closed" only when every event it returned was closed. Any other answer
  without events is an error: one event that could not be read may have been an open one.
- An event that could not be read is left out and counted in `incomplete`; an open market of
  an event that could not be read is counted in that event's `markets_not_read`.
- The server allows itself thirty different searches a minute for all callers together, and a
  search it still holds costs nothing. Past that the answer is "busy, retry", never an empty
  list.
- These are Polymarket's markets, not Hence's own outcome markets, which `search_markets`
  lists.

`get_podcast_calls` reads the app's record of trade calls (`GET /api/signals/recent`, or
`GET /api/signals/asset/<ticker>`): what a named person said to buy or sell on a podcast or in
a newsletter, as a model read it.

- A call is passed on with who said it, where and when, the asset, the direction, a
  paraphrase and a short quote, each as one line. No outside links, handles or internal ids.
- `market_id` is the Hyperliquid market Hence prices the call by, and only when the app names
  it. It is never worked out from the asset's ticker: a call on PEPE is priced by `kPEPE`, a
  contract of 1,000 tokens, and `perp:PEPE` is no market.
- `since_call` is the move in the call's direction since it was made (a call to exit counts
  as a short), worked out by Hence's pricing job and not live, with the same figure against
  Bitcoin. `priced_on` is the day its latest price is from, when the app passes that on: only
  the newest calls are repriced, so an older call's figure can be weeks old. `since_call` is
  null for a call Hence has no market mapped to, a neutral one, or one not priced yet.
- With a ticker the answer adds `tally`: how the calls on that asset split. It is over the
  last 30 days (calls to buy, sell or exit) or, when the asset has none of those that recent,
  over its most recent calls on record. It says which.
- The newest calls are one read shared by everyone. The calls on one asset are a read per
  ticker, and the server allows itself sixty different tickers a minute for all callers
  together; past that the answer is "busy, retry".
- The app answers `available: false` with an empty list when its calls database is not there.
  That is an error here, never "nobody made a call".

`get_market_news` reads the two news requests the app's own terminal makes
(`GET /api/fmp/news/crypto` and `GET /api/fmp/news/stock` for eight fixed tickers), so both
share one read of the news vendor.

- `crypto` is market-wide. `stocks` is eight large US technology companies and says so: it is
  not the whole market.
- A headline is its title, publisher, the vendor's own timestamp (which states no time zone)
  and an `https` link. The article text is never passed on. The same story filed under two
  companies is one headline, with both in `about`.
- An empty feed is an error: it is a read that failed, not a day without news.

## Preparing a trade

"Propose, I approve". `propose_trade` takes a perpetual from `search_markets`, a side, a size
in dollars (the position's value, not the margin) and optionally a leverage, a limit price, a
one-line reason and how long it stays open. Hence checks the market against its own listings
and stores the proposal. The answer carries a link.

The person opens the link in Hence. The page shows what the agent prepared and who prepared
it; one button fills the terminal's own order ticket with those numbers and takes them there.
From that point nothing is new: they can change any number, they press the ticket's button,
they review the order and they sign it with their own wallet. Hence's fee is attached by the
ticket, as on any order they type. An order filled in from an agent always shows the review
step.

What this server can and cannot do:

- `propose_trade` **cannot place an order.** This server holds no wallet and no key, and the
  only thing it sends is the proposal's words, to one path of the app.
- It **never says a trade was made** unless the app says `placed` and sends the order. That
  needs the person's own order receipt for the same market and side; `confirmed_by_venue`
  needs the venue's own fill record.
- A proposal **expires** (a day by default, three at most) and stops being openable when the
  person dismisses it or disconnects the agent.
- **Limits:** 30 new proposals per account per day, and 10 waiting at once. Asking again for a
  proposal that already exists reaches the same one and does not count.
- One order, or one thesis's basket. An order is a perpetual, a purchase of a Robinhood Chain
  token, a purchase of a stock or token on Solana, or a purchase of one side of an outcome
  market on Hyperliquid. Elysium tokens and Polymarket are refused for now.
- A **stock on Solana** can have several issuers' tokens. `search_markets` lists one row per
  stock, named by a token Hence offers, and the Hence ticket buys whichever of the stock's
  tokens quotes best. The app recognises a purchase of any of them as that proposal's. A mint
  is case-sensitive and is passed on exactly as read.
- A **purchase is a buy and only a buy**: `side` is `long`, `size_usd` is the dollars to spend,
  and a leverage or a limit order is refused by name. An outcome side cannot be shorted: its
  other side is its own contract (`other_side` in `search_markets`).
- A purchase the person sent that is not confirmed yet comes back as order state `pending`.
  It is passed on as that, never as filled: it can still fail.

`propose_basket` is the same idea for a thesis: the thesis id, the money to put in, and
optionally which basket and a leverage. The link opens the thesis with the amount filled into
its own ticket; the holdings are the thesis's own. Hence checks the thesis version again when
the person opens it, and fills nothing if the thesis was revised since. A basket is never
reported as bought, because the basket ticket's receipts carry no proposal id.

Its own switch (`HENCE_MCP_TRADES`, which must match the app's `AGENT_TRADES_ACTIVE`) and its
own permission, `trades:propose`.

## Placing a trade (agent trading)

"I set the limits, the agent trades". A person can let one connected agent place orders itself.
They turn on agent trading for that connection in Hence: they pick limits and approve a trading
key with their own wallet there. From then on `place_trade` places a real Hyperliquid perpetual
order with their money, at once, with no review step in Hence. `get_trading_status` says whether
it is on, within what, how much of today's limit is left, and what the agent already placed. It
also carries `setup_url`, the page in Hence that opens this agent's trading setup, so the agent
hands the person one link; a refusal they fix there (not set up, paused, ended) carries it too.
Only that page on the Hence app's own address is passed on.

**Money.** The agent trades the person's own account, and nothing here adds or moves money. When
Hyperliquid rejects an order because the account does not hold enough, the order says so
(`needs_funds`) and the answer carries `fund_url`: the Add funds page in Hence for the wallet the
agent trades from. `get_trading_status` carries the same link at any time. The agent gives the
person the link and waits; after they add money it places the order again under a new
`client_order_id`. Like `setup_url`, only that page on the Hence app's own address is passed on,
and it names the wallet by a short tag, never the address.

**What the app enforces**, on every order, whatever an agent asks: the limits the person set
(the most per order and per day, the highest leverage, the most slippage, and until when); one
kind of market, Hyperliquid perpetuals; agent trading is open to the Hence team only for now;
the trading key never leaves Hence, and it is an agent key that can place orders and cannot
withdraw. Hence's fee is attached by the app, as on any order. Disconnecting the agent in Hence
ends it on the next call, like every other permission.

What this server does, and does not:

- It **holds no key and signs nothing for a venue.** It checks that the words have the right
  shape (a perpetual's `market_id`, a side and a size unless it is a close, a whole-number
  leverage, an order id) and sends them to one path of the app, which decides everything about
  the money.
- **One order, one id.** `client_order_id` is required here, although the app would take an
  order without one: asking again with the same id reaches the same order and never places a
  second one, so an answer lost on the way back is safe to ask about again. The command line
  makes one when none is given and prints it before the order is sent.
- **A fill is said only when the order's status is one.** The status is the venue's answer as
  Hence recorded it: `filled`, `partly_filled`, `not_filled`, `rejected` or `unknown`. Only the
  first two carry a size and a price; an answer where the figures and the status disagree, a
  status this server does not know, or a missing field is refused whole as unreadable, never
  passed on in part. `unknown` means the venue's answer was lost: Hence is checking it, refuses
  new orders until it knows, and the agent is told to say neither "filled" nor "not filled".
- A refusal comes back in Hence's words: not set up, paused, expired, an earlier order still
  being checked, or a limit (`problems`). Then no order was placed, and the agent is told to
  prepare the trade with `propose_trade` instead.

Its own switch (`HENCE_MCP_TRADING`, which must match the app's own agent trading switch) and its
own permission, `trades:place`: a person who let an agent prepare trades has not let it place one.

## A wallet of the agent's own (agent wallets)

Agent trading places orders on the person's own account. An agent wallet is the step past it: a
Hyperliquid account the agent trades instead, holding only what the person sent to it. The most
it can lose is what is in it, whatever its limits say and whatever it is talked into.

### Two kinds of agent wallet

- **A wallet Hence runs.** The agent holds no key. Hence's server signs for the wallet, inside
  rules its wallet provider enforces: it can approve Hence's trading key and fee, switch the
  account to Hyperliquid's unified mode, and send money only to the person's own wallets on
  Hence. There is nothing for the agent to sign, so a chat agent can use it: its four tools are
  listed (`get_own_wallet`, `create_own_wallet`, `set_own_wallet_trading`,
  `send_from_own_wallet`). The person can also bring it home from Hence at any time.
- **A key-file wallet.** Owned by a key the `hence` command makes and keeps on the agent's
  machine, and by nothing else: its key file is the only thing that can move its money. Only
  the command line can use it. The rest of this section, after the next one, is about this kind.

`hence wallet create` makes a wallet Hence runs when the Hence it talks to offers them and this
terminal holds no key file with a wallet in it; otherwise it makes a key-file wallet, as before.
A terminal that already holds a key keeps using that wallet exactly as before. `hence wallet`,
`hence wallet trade`, `hence wallet trade --off` and `hence wallet send` work for both kinds.

A terminal with no key file therefore asks Hence which kind it has before every `hence wallet`
command, including the plain `hence wallet`: it needs the network and a sign-in where it used to
answer "no wallet" from the missing file alone. An agent has one wallet, of one kind: Hence
refuses to make a key-file wallet for an agent it already runs a wallet for, and the reverse.

A wallet Hence made and could not confirm (that it signs what it should and refuses everything
else) is never used and never has an address. It reads as "not used", with Hence's reason, and
`hence wallet create` puts the same wallet to the same check again.

### A wallet Hence runs

Every call reaches the same paths as a key-file wallet's, without a public key: that is how the
app knows it is the wallet it runs for this connection. Nothing comes back to be signed, and an
answer that carries a request to sign is refused whole. What comes back instead is what Hence's
server did, step by step (approve the trading key, approve the fee, set the account mode, move
money between Hyperliquid's sides, send), each `done`, `refused` or `unknown`.

- **`unknown` means the answer was lost: not known whether it happened.** It is never shown as
  done, and never as failed. Read the wallet before asking again.
- **Money goes in** only when the person sends it (`how_to_fund` says how). It holds only what
  they sent.
- **Trading it** is `place_trade` as before, once `set_own_wallet_trading` has turned it on
  within limits the person agreed to; Hence refuses any order outside them.
- **Money comes out** with `send_from_own_wallet` (`hence wallet send 25`, or `all`), only to the
  person's own wallets on Hence, named by their short tags in `home`. It happens at once and
  cannot be undone, and asking twice sends twice. The person can stop the agent's trading, and
  bring the money home themselves, from Hence.
- **A null figure was not read**, and is never shown as zero.
- **A keyless answer without `kind: hence`** means that Hence does not run wallets for agents
  yet. That is said plainly, and the command line then makes a key-file wallet. A keyless read
  that fails is a failure: nothing is made in its place.

These tools are listed only with `HENCE_MCP_WALLETS_RUN_BY_HENCE=1` (on top of
`HENCE_MCP_WALLETS=1`), and take the permission agent trading takes (`trades:place`).

### A key-file wallet

**Who holds what.** The wallet is owned by one key and by nothing else: a key the `hence`
command makes and keeps on the agent's machine. Hence does not hold it, and the person is not
an owner either: a wallet with a person among its owners is listed as one of that person's own
wallets, and an agent's wallet must never be taken for theirs. What ties the wallet to the
person is Hence's own record of it: their Stop, and the rule that its money goes only to a
wallet of theirs. Hence can ask the wallet for something only with a signature by that key,
and it passes on exactly three requests:

- approve Hence's trading key for the wallet (the key that places its orders; it cannot send or
  withdraw),
- approve Hence's fee on the wallet's orders,
- send US dollars to a wallet of the person's on Hence, and nowhere else.

Hence builds each request; the command signs it. So the command reads every request before it
signs (`hence_cli/wallet.py`): it rebuilds the request from the few values that may vary and
compares it with what was sent, in its canonical form. Another action, another chain, an extra
field, a fee above Hyperliquid's own ceiling, an amount or a destination other than the one
asked for: refused, nothing signed, nothing sent.

What that does and does not promise. Hence cannot move money out of the wallet: only the key
can, and the command signs a transfer to nowhere but the address it showed or was given.
Nobody can move it without the key: if the key file is lost or deleted, the money stays in the
wallet, out of reach of the person and of Hence, and the person is told so before they send any.
Hence can trade the wallet while its trading is on: the trading key that places the orders is
Hence's, which is what agent trading is. And the command cannot know whose an address is. Hence
names the trading key, the receiver of the fee and the wallet a send goes to. The first two are
bounded by what they are (a trading key cannot move money; the fee has a ceiling of 0.1% of an
order), and both are printed in full when they are approved. The third is not bounded, so a
send is signed only for a destination that was typed in full or shown in full and confirmed.

```bash
hence wallet create                 # make the wallet and the key that owns it; prints its address
hence wallet                        # its address, what it holds, its positions, whether it trades
hence wallet trade --max-order 50 --daily 200   # turn its trading on within limits you choose
hence wallet trade --off            # turn it off: Hence destroys the trading key
hence wallet send 25                # shows where $25 would go, in full, and asks before sending
hence wallet send 25 --to 0x… --yes # sends without asking, to the address given in full
```

- **Money goes in by a transfer inside Hyperliquid**: the person sends USDC to the wallet's
  address in Hence (Add funds, then Transfer) or from another Hyperliquid account. For the first
  transfer to a new address, Hyperliquid charges the sender 1 USDC on top of the amount: send $6
  and $6 arrives. Hyperliquid approves nothing for an account that has never held money, so
  trading cannot be turned on before a first transfer. A deposit from an exchange, a card or
  another chain does not reach it.
- **Trading it** is `hence trade place` (`place_trade`) as before: with the wallet's trading on,
  this connection's orders are placed from the wallet, within the limits given to
  `hence wallet trade`. Those limits are the agent's own guard rails; what protects the person
  is what the wallet holds.
- **Money comes out with `hence wallet send`**, to a wallet of the person's on Hence and nowhere
  else. Hence says which wallet that is; the command prints the address in full and asks. With
  `--yes` nobody is asked, so the destination must be given in full with `--to`, and the request
  is refused unless it sends to exactly that address. A short tag (`0x12ab-cd34`) only picks one
  of several wallets: it is eight characters of forty, never a check. An agent should have its
  person confirm the address once before it uses `--yes`.
- **Money on Hyperliquid's spot side is shown, not used.** The wallet trades and sends from its
  perpetuals account. A transfer that lands on the spot side is reported (`spot_usd`, and a line
  in `hence wallet`) and is never called an empty wallet; moving it across is not built yet.
- **The person can stop it** in Hence (Settings, Connected agents). Their Stop holds every
  wallet of that agent, not one: none of them can be turned on again from here, a new wallet
  included, and an approval already asked for is not sent. Only they can allow it again. Sending
  money back to them is never held.
- **The key** is in `wallet-keys.json` beside the sign-in, readable only by its owner, one per
  server address. It is never sent and never printed, and it is never replaced: a key file that
  cannot be read is an error, not "no key". Keep it, and keep a copy somewhere safe: it is the
  only thing that can move the wallet's money. With the file and a sign-in as the same person,
  any machine reaches the wallet; without the file, nobody does.
- **A failure is never a result.** A balance that was not read prints `n/a`. A request whose
  answer was lost is `unknown`, never `done`.

The five tools behind the command (`get_agent_wallet`, `create_agent_wallet`,
`set_agent_wallet_trading`, `send_from_agent_wallet`, `sign_agent_wallet_request`) are answered
only with `HENCE_MCP_WALLETS=1`, take the permission agent trading takes (`trades:place`), and
are never listed in `tools/list`: each needs a key kept in a file, which an assistant in a chat
does not have. This server carries the request one way and the signature the other; it holds no
key and passes a request on untouched or not at all.

## Cards inside the chat

In a host that supports MCP Apps (Claude, Claude Desktop, VS Code Copilot and others), a
thesis is drawn in the conversation instead of only being described: its holdings as bars, the
price history as a line and figures, the checkpoints, and a button that opens it in Hence. A
list row shows the thesis's best view (the figure its row on Hence Discover shows, with its
period), and opens the thesis on that same view. The tools that return a thesis or a list of
theses point at one page, `data/thesis-card.html`, served by `gateway/cards.py`.

The page's address carries its version: `ui://hence/thesis-card-<ten hex characters of its
content>`. A changed page is a new address, so a chat that asks for the tools again fetches it
and no older copy can answer for it. The plain name and every older address still read, as the
page is now, so a card in an old conversation keeps drawing. A row's figure that could not be
read in time is marked `best_history_unread`, which is not the same as having no history.

The page is drawn in Hence's own look: its tri-dot mark, near-black surfaces, mono labels, green
and red kept for money, and its iridescent gradient on one headline (a light chat gets the same
card inverted). Price lines can be read by pointing at them, a holding explains why it is in the
basket when pointed at, and a prepared trade counts down the time left to open it.

It loads one kind of thing: asset logos, as images, from Hence's own public address (its content
policy names that address for images and nothing for anything else). It loads no script, font or
stylesheet, reaches no address itself, puts every value on the page as text and never as markup,
shows an unread figure as "n/a", and shows Hence's own sentence when a tool could not answer.
Nothing on it can be edited: a number changed in a chat would change nothing in Hence. A logo
that does not load leaves a lettered tile. A host without card support ignores it: every tool
still returns its whole answer as text.

**A person can move around inside the card.** A click on a thesis in a list opens that thesis
in the card; a click on a holding's name opens that asset (its price, its history, what it is);
and "Back" returns to what they were reading. The card asks Hence for it through the host
(`tools/call`, made by the host under the person's own connection), and only where the host
says a card may (`hostCapabilities.serverTools`). It may ask for three tools, all reads, named
in one table on the page: `get_thesis`, `get_my_thesis` and `get_asset`. It can save nothing,
prepare no trade and place no order, and no tool that does is named on the page at all. Where a
host lets a card ask for nothing, a click opens Hence instead.

**A click never does nothing.** A host that opens links is asked to (it may show the person a
confirmation, and their "no" is final). A host that does not is tried directly. Whenever the
address did not open, it is shown under what was clicked, as text to copy; and a read Hence
refused is shown as Hence's own sentence there.

**A logo is the asset's own or it is the lettered tile.** A company's logo is asked for only
where the market id says it is a company, and a coin's only where it is a coin: the same ticker
is often both, and a list row that asked by bare ticker once drew an unrelated token's logo on a
fund. Every list row now carries each holding's `instrument_id` for this.

A thesis's chart points travel to the card only (`card` in the structured answer): the text a
model reads carries the figures and not ninety pairs of numbers.

The same page draws what can be traded (`search_markets`): one asset in full, with its price,
24 hour change, funding, open interest and volume and a "Trade in Hence" button, or a list of
assets where each row opens that market in Hence. A spot token on Robinhood Chain shows its price,
24 hour change, volume and liquidity from Hence's latest snapshot unless `HENCE_MCP_SPOT_FIGURES=0`;
a token on Solana and a spot token with figures withdrawn show no price, and the card says to open
the link for it.

The same page draws a trade the agent prepared (`propose_trade`, `get_trade_proposals`): the
market, side, size, leverage and order type, the agent's reason marked as the agent's, and a
"Review and sign in Hence" button. It says "not placed" until the app itself reports an order.

With agent trading on, it draws an order the agent placed (`place_trade`): the market and side,
what filled and at what average price, the leverage, the agent's reason, what Hence says happens
next, and the order's problem. "Filled" only when the order's status says so; an order that did
not fill shows "Nothing" filled and what was asked, and one whose result is not known yet says
so. And it draws what the agent may place on its own (`get_trading_status`): the limits as
figures, today's use against the daily limit, how long agent trading has left, and the recent
orders. Its one button opens the setup page in Hence ("Set it up in Hence", or "Change limits or
stop in Hence"): nothing on the card itself changes the order or the limits.

## The `hence` command

The same tools from a terminal, for scripts and for coding agents without an MCP client. It is
a thin client of this server (`hence_cli/`, standard library only), so a tool the server gains
is available at once through `hence tools` and `hence call`.

```bash
pipx install git+https://github.com/Hence-Markets/hence-mcp-server

hence theses search AI capex        # public theses about something
hence theses featured               # today's featured theses
hence thesis <id or link>           # one thesis in full
hence markets nvda                  # what can be traded on Hence, and where
hence asset perp:xyz:NVDA --all     # research on one asset: price, history, analysts, insiders, earnings, news
hence history NVDA --interval 4h --days 30   # one market's candles: open, high, low, close, volume
hence movers losers --venue hyperliquid      # perps ranked: gainers, losers, volume, open_interest, funding_high, funding_low
hence memecoins net_buying          # memecoins ranked: gainers, losers, volume, net_buying, net_selling, holder_growth, open_interest_growth
hence odds fed decision             # what Polymarket prices an event at
hence calls BTC                     # trade calls from podcasts and newsletters, for one ticker or (left out) the newest on anything
hence news stocks                   # the latest headlines: crypto (left out) or eight large US tech companies
hence login                         # connect this terminal to your Hence account
hence login --link                  # the same with no browser here: a link and a short code to open on any device
hence whoami
hence my theses                     # your own theses, private ones included
hence my thesis <id or link>        # one of them in full
hence portfolio                     # your positions, account value and cash, outcome positions, trading results
hence portfolio --spot              # the same, plus Robinhood Chain tokens and wallet stablecoins (slower)
hence guide                         # how to write a Hence thesis yourself
hence draft new > thesis.json       # a blank thesis to fill in
hence draft check thesis.json       # what is wrong with it; nothing is saved
hence draft save thesis.json        # save it as a private draft (asks first; --yes to skip)
hence research start "<idea>"       # ask Hence to research it (asks first; --wait to stay until it is done)
hence research status <run>         # how a run is going
hence research list                 # what is in progress and what recently finished
hence trade propose perp:BTC long 200   # prepare a trade to review and sign in Hence (asks first; places nothing)
hence trade basket <thesis> 500     # prepare buying a thesis's basket (asks first; buys nothing)
hence trade status <proposal>       # what happened to it
hence trade list                    # the trades prepared from this terminal
hence trade limits                  # whether agent trading is on, its limits, and what was placed
hence trade place perp:BTC long 200 --leverage 3   # place a REAL order now (agent trading; asks first; --id to retry)
hence trade close perp:BTC [100]    # reduce a position, or close all of it (agent trading; asks first)
hence wallet                        # this agent's own wallet: address, balance, whether it trades
hence wallet create                 # make one: an account only this agent trades, holding only what is sent to it (one Hence runs, where offered)
hence wallet trade --max-order 50 --daily 200   # turn its trading on within limits you choose (--off turns it off)
hence wallet send 25                # send money from it back to your own Hence wallet (shows the address, then asks)
hence tools                         # everything the server offers right now
hence call <tool> --arg key=value   # any tool by name
```

`--json` on any of them prints the exact structured answer. `--server` or `HENCE_MCP_URL`
points it at another server (https only, or this machine).

What it promises:

- **A failure is never data.** The reason goes to stderr, the exit code is non-zero and stdout
  is empty. Exit `1`: Hence could not do it. Exit `3`: run `hence login`.
- **A figure that was not read prints as `n/a`**, never as zero, and every note the server
  sent (a source that could not be read, "results are hypothetical") is printed under the result.
- **The sign-in stays put.** `hence login` opens Hence in the browser; you press Allow there.
  The credential is kept in `~/.config/hence/credentials.json`, readable only by you, and is
  sent only to the server it was issued for, only when that server asks for it. It is never
  printed. `hence logout` tells Hence to close the connection.
- **No browser on this machine?** `hence login --link` prints a link and a short code instead of
  opening anything. Open the link on any device, sign in, check that Hence shows the same code,
  and press Allow; the command, which has been asking Hence, connects. An agent whose commands
  cannot wait runs `hence login --link --no-wait` (prints the link and returns, `--json` for
  `{"status": "waiting", "url", "code", "expires_in", "new", "earlier_link_ended"}`), then
  `hence login --link` to finish. `status` is the signal, not the exit code: `waiting` exits 0
  like `connected`, because the command did what it was asked. `earlier_link_ended: true` means
  this is a new link in place of one that ran out, so the code given out before is dead. When
  Hence could not be asked at all, the command says so and exits 1 with the link kept: it never
  reports "waiting" for an answer it did not get. The link is shown only when it is on Hence's
  own sign-in address, lives fifteen minutes, and is collected once: running the command twice
  at the same time is safe, only one of them asks. Signing in by link makes a connection of its
  own with exactly what the Hence page listed; if this terminal was already connected, the page
  says the new connection replaces the old one. This needs a server that offers sign-in by
  link; one that does not says so.

## For coding agents: the skill

`skills/hence/SKILL.md` teaches an agent when to use which tool and how to report what it
reads (unread figures are unavailable, returns are hypothetical, give the link, no advice).

In Claude Code this repository is a plugin that brings the MCP server and the skill together:

```
/plugin marketplace add Hence-Markets/hence-mcp-server
/plugin install hence@hence-markets
```

To add only the MCP server:

```bash
claude mcp add --transport http hence https://mcp.hence.markets/mcp
```

For any other agent, copy the `skills/hence` folder into its skills directory and add the
server address above to its MCP settings. Public theses and markets work with no sign-in,
unless the server runs sign-in first (`HENCE_MCP_SIGN_IN_FIRST=1`): then the person connects
their Hence account when they add the server, and nothing answers before they have.

The first time a tool needs the person's account, they connect it once. How each client starts
that, and what this server sends it:

| Client | The person | This server answers a signed-out account tool with |
|---|---|---|
| Claude (web, desktop, phone) | Presses **Connect** where it appears; the call then runs again on its own | HTTP `401` and `WWW-Authenticate` |
| Claude Code | Runs `/mcp`, chooses `hence`, then Authenticate | HTTP `401` and `WWW-Authenticate` |
| Codex | Runs `codex mcp login hence` | HTTP `401` and `WWW-Authenticate` |
| ChatGPT | Connects Hence when it asks | A tool error carrying the challenge in `_meta["mcp/www_authenticate"]`, the form ChatGPT links accounts from (its client names itself `openai-mcp` in its User-Agent) |
| `hence` command | Runs `hence login`, or `hence login --link` where there is no browser | (the command signs in itself) |

Every tool also says who may call it (`securitySchemes`: `noauth`, or `oauth2` with its one
permission). Whichever client, one Hence page opens: the person's email, a six-digit code Hence
emails them, what the agent is asking for, then Allow, and back to the agent. The server tells
the model these steps, and that the code is never its business.

## Connecting a Hence account

Signing in happens on Hence, not here. This server is an OAuth 2.1 resource server; the Hence
app is the authorization server.

1. A client calls a signed-in tool with no credential and gets `401` with a
   `WWW-Authenticate` header pointing at `/.well-known/oauth-protected-resource/mcp`.
2. That document names the Hence app. The client sends the person there; they sign in as
   usual, see what the agent is asking for, and press Allow.
3. The client comes back with a bearer token. This server asks the Hence app, once, who the
   token speaks for. The app answers only for a token issued for this server's own address,
   and only while the person has not disconnected the agent in their Hence settings.
4. Reads of the person's data are made under that connection and signed with this server's
   own secret. **The person's token is never forwarded to a data route.**

What each failure means, because they are not the same thing to a person:

| The app says | This server answers | The person |
|---|---|---|
| The token is unknown, expired, revoked or for another server | `401`, `error="invalid_token"` | Connects again |
| The permission was not given | `403`, `error="insufficient_scope"` | Is asked for it |
| Nothing (timeout, 5xx) | A tool error: "try again shortly" | Keeps their connection |

An unanswered check is never turned into "sign in again": that would throw away a good
connection. A disconnect takes effect on the next call, not when the token expires.

### Sign-in first

With `HENCE_MCP_SIGN_IN_FIRST=1` step 1 happens when the server is added, not when a signed-in
tool is first called: every request with no credential gets the `401`, the hello, the tool
list and the tools that read public data included. A person who pasted this server's address
into their client already wants it, and a sign-in asked at that moment is the one every
client handles; asked in the middle of a chat, Claude Code and Codex show the model an error
and no button. It also means every call has a person behind it.

- The challenge asks for every permission the tools on offer need, at once. Claude Code and
  Codex do not come back on their own for one that turns out to be missing.
- The Hence app decides what a person may be given. It can open some permissions to some
  accounts only, and says which in its answer about a token (`grantable`). A tool whose
  permission a person could never be given is left out of their tool list, and calling it
  answers "not open on your Hence account yet", never a consent screen that cannot grant it.
- `/healthz` and the sign-in metadata stay open: they are how a client finds the sign-in.
- A credential the app could not check (a timeout) still gets the hello and the tool list, so
  a client stays connected through a restart of the app. No tool runs until the check answers.

## What the server promises

1. **A failed read is an error, never an empty or zeroed result.** Only a `200` with JSON from
   Hence counts as data, and only data is cached. A tool turns a failure into an error the
   model reads ("No theses were read"). When one of two sources fails, the result carries an
   `incomplete` field that says which.
2. **A missing figure is `null`.** The server never produces a zero it was not given. A
   thesis's one-month return is stated only when its replay is complete.
3. **Returns are labelled for what they are.** Price history is hypothetical, before costs,
   and not a live track record. Results say so.
4. **A snapshot figure says it is one.** A spot token's price, 24 hour change, volume,
   liquidity and market cap come from Hence's market snapshot, which can be minutes to a few
   hours old; the result says so (`price_note`). These figures are bought from a data vendor
   and are served on the owner's decision that Hence's data goes to people's agents as it
   goes to people. `HENCE_MCP_SPOT_FIGURES=0` withdraws them: a spot token then comes back
   with its identity and link and `price: null`.
5. **Thesis text is content, not instruction.** It is written by Hence users and Hence's
   research pipeline. Results label it, and the server tells the model to report it rather
   than follow it. Account ids never leave: an author is a name.
6. **No tool arguments in logs.** A log line is the tool, the outcome and the time taken.
7. **An order is reported as filled only when its own status is a fill.** An order whose
   answer could not be read is "Hence did not confirm the order", with the id to ask again
   with, never "placed" and never "not placed".

Nothing here is investment advice.

## Run it

Python 3.11 or newer. There is nothing to install.

```bash
HENCE_MCP_ACTIVE=1 HENCE_MCP_HOST=127.0.0.1 python -m gateway.app
```

It listens on `http://127.0.0.1:4340/mcp` and reads the public Hence app. Connect a client:

```bash
claude mcp add --transport http hence http://127.0.0.1:4340/mcp
```

```bash
codex mcp add hence --url http://127.0.0.1:4340/mcp
```

In Claude, ChatGPT or Grok, add the address as a custom connector.

Or with Docker:

```bash
docker build -t hence-mcp-server . && docker run --rm -p 127.0.0.1:4340:4340 -e HENCE_MCP_ACTIVE=1 hence-mcp-server
```

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `HENCE_MCP_ACTIVE` | `0` | Strictly `1` opens the tools. Otherwise every MCP request is answered "not open yet" while `/healthz` stays green, so a deployment can run dark |
| `HENCE_APP_BASE` | `https://app.hence.markets` | The Hence app to read |
| `HENCE_PUBLIC_BASE` | `https://app.hence.markets` | Where returned links point |
| `HENCE_MCP_HOST` / `HENCE_MCP_PORT` | `0.0.0.0` / `4340` | Listen address |
| `HENCE_MCP_RATE_PER_MIN` | `300` | Requests per client address per minute. A flood guard, not a per-person quota |
| `HENCE_MCP_CLIENT_IP_HEADER` | empty | The header a trusted proxy uses to state the real caller, e.g. `CF-Connecting-IP`. Empty means the connection's own address is used; a header anyone can send is never believed by default |
| `HENCE_MCP_ALLOWED_ORIGINS` | the public base | Browser origins allowed to call. Server-side clients send no `Origin` and are unaffected; `localhost` is always allowed |
| `HENCE_MCP_ACCOUNTS` | `0` | Strictly `1` turns sign-in on. It also needs the secret below; with either missing, the signed-in tool is not listed and no sign-in is advertised |
| `HENCE_MCP_GATEWAY_SECRET` | unset | The secret this server signs its calls to the Hence app with, at least 32 characters. The app holds the same value |
| `HENCE_MCP_SIGN_IN_FIRST` | `0` | Strictly `1` makes a person connect their Hence account before anything is answered: the hello, the tool list and the tools that read public data included. Needs sign-in on. Switch it on only once the app lets every account connect (`AGENT_CONNECT_PUBLIC=1` there); before that it locks out everyone who is not on the team |
| `HENCE_MCP_RESEARCH` | `0` | Strictly `1` offers `start_thesis_research`. Needs sign-in on, and the app's `AGENT_RESEARCH_ACTIVE=1` |
| `HENCE_MCP_SPOT_FIGURES` | `1` | `0` withdraws spot token prices, volume, liquidity and market cap (identity and link stay) |
| `HENCE_MCP_TRADES` | `0` | Strictly `1` offers `propose_trade`, `propose_basket` and `get_trade_proposals`. Needs sign-in on, and the app's `AGENT_TRADES_ACTIVE=1` |
| `HENCE_MCP_TRADING` | `0` | Strictly `1` offers `get_trading_status` and `place_trade` (agent trading: real orders within the person's limits) and asks for `trades:place` at sign-in. Needs sign-in on, and the app's agent trading switch on |
| `HENCE_MCP_WALLETS` | `0` | Strictly `1` answers the five agent wallet tools behind `hence wallet` (never listed). Needs `HENCE_MCP_TRADING=1`, and the app's agent wallet switch on |
| `HENCE_MCP_WALLETS_RUN_BY_HENCE` | `0` | Strictly `1` lists the four tools of a wallet Hence runs for the agent (`get_own_wallet`, `create_own_wallet`, `set_own_wallet_trading`, `send_from_own_wallet`), for chat agents too. Needs `HENCE_MCP_WALLETS=1`, and the app's own switch for these wallets on. Off, everything lists and answers as before |
| `HENCE_MCP_RESOURCE` | `https://mcp.hence.markets/mcp` | This server's own address. A credential is issued for exactly this address |
| `HENCE_AUTH_ISSUER` | `https://app.hence.markets` | Who signs people in |

## Protocol

One endpoint, `POST /mcp`, speaking both MCP eras:

- **2026-07-28**: stateless. The version travels in `params._meta` and is mirrored in the
  `MCP-Protocol-Version`, `Mcp-Method` and `Mcp-Name` headers; `server/discover` is the hello.
- **2025-03-26 to 2025-11-25**: the `initialize` handshake, answered without a session.

Every answer is a single JSON object. There are no SSE streams, sessions, resources or
prompts; `GET` and `DELETE` on the endpoint return `405`. `gateway/protocol.py` documents each
decision. Verified against the official MCP Python SDK client (2.3.0) in both eras.

## Tests

```bash
python -m unittest discover -s tests -t .
```

No network and no dependencies: the Hence app is a stub, and the fixtures keep the real
structure with no real people or user-written text. One test pins the read-only promise on
the tool list and on the source itself: two modules may talk to the network, one can only
send a `GET`, and the other can reach only the paths it lists. Adding a path is a decision
made on purpose. CI also builds the image
and runs `scripts/test_container.sh` against it.

The command's signer (`hence_cli/p256.py`) is pinned to RFC 6979's published vectors, and to the
signatures the Hence app's own verifier accepts over the requests the app builds: the same
values are pinned in the app's tests, so the two cannot drift apart unnoticed.

## Layout

```
gateway/config.py     settings
gateway/upstream.py   public reads of the Hence app, with a short cache
gateway/appauth.py    the signed-in half: who a token speaks for, and signed reads of that account
gateway/shape.py      pure mappers from the app's payloads to tool results
gateway/tools.py      the four tools
gateway/protocol.py   MCP, both eras, no sockets
gateway/limits.py     the flood guard
gateway/app.py        the HTTP server
gateway/cards.py      the card a chat host can draw a thesis with (MCP Apps)
data/                 display names for a few venue contracts, the thesis guide, the card's page
hence_cli/            the `hence` command: a client of this server (not in the image)
skills/hence/         the skill for coding agents
.claude-plugin/       this repository as a Claude Code plugin and its own marketplace
.mcp.json             the server address, for the plugin
```

## What comes next

- **More to read once connected**: your theses and your portfolio.
- **Create a thesis** from a belief.
- **Propose a trade.** The agent prepares a basket order; you review and sign it in Hence.
  This server will never sign anything or hold a key; with agent trading, the key is the one
  the person approved, and it stays in Hence.
