# 💎 Chub AI Gems

A discovery engine for [Chub.ai](https://chub.ai) character cards that surfaces hidden gems using engagement-quality scoring instead of raw popularity.

![Discovery home with a sample catalog](docs/previews/1440-home.webp)

## The Problem

Chub's default search ranks by popularity — favorites, downloads, clicks. This creates a rich-get-richer effect where viral cards with shallow engagement dominate, while deeply engaging cards with smaller audiences get buried.

## The Solution

Gems scores every card using two behavioral signals:

- **🔵 Depth** — average messages per chat (do people actually talk to this character?)
- **🩷 Conversion** — favorite-to-exposure ratio (do people who try it love it enough to come back?)

These are combined into a single **Gem Score**:

$$\text{Gem} = \left(\frac{\text{depth}}{\text{median depth}} + \frac{\text{conversion}}{\text{median conversion}}\right) \times \ln(\text{favorites} + 1)$$

The log-scaled favorites act as a confidence weight — a card needs *some* audience to rank, but doubling from 5,000 to 10,000 favorites matters far less than the quality signals.

Both signals use Bayesian smoothing to prevent small-sample cards from gaming the rankings:

$$\text{smoothed depth} = \frac{\text{messages} + C \times \text{prior}}{\text{chats} + C}$$

## Features

- **6 Discovery Pools** — queries Chub's API across 6 different sort strategies (messages, downloads, default/favorites, last activity, trending, newest) to build a diverse candidate pool
- **Shiny Cards** — exceptional cards get visual indicators:
  - ⭐ Gold — high gem score
  - 💠 Blue — unusually deep conversations
  - 💗 Pink — exceptional conversion rate
  - 🌟 Rainbow — multiple signals firing at once
- **Discovery rows** — browse each eligible showcase category, seasonal picks and engagement leaders
- **Tag discovery** — browse the catalog by its most frequent eligible tags
- **Authors row** — authors with at least 4 catalog cards (Anonymous excluded), rated by summing their cards' favorites, chats, messages and downloads and scoring the totals like one card against the other authors; a tile opens a full Chub search for that author (`/search?username=…`); See all lists every qualifying author, with the usual sort and filters
- **Smart Caching** — search results cached 24h, showcase cached 24h; discovery rows re-run their searches as that cache expires
- **Production Ready** — rate limiting, input validation, security headers, WSGI server

## Quick Start

### Requirements
- Python 3.8+

### Run

**Linux / Mac:**
```bash
bash run.sh
```

**Windows:**
```
Double-click run.bat
```

This will:
1. Create a virtual environment
2. Install dependencies
3. Start the server at `http://localhost:5123`

### Manual Setup

```bash
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

## Usage

Type a name or keyword in the search bar and pick a sort. Everything else is under **Filters**.

| Field | Default | What it does |
|---|---|---|
| **Search** | blank (global top) | Keyword search against Chub's API |
| **Sort** | 💎 Gem Score | How results are ranked: Gem Score, Depth, Conversion, Favorites, Downloads, Chats or Messages |
| **Include tags** | none | Comma-separated tags (e.g. `fantasy, magic`), sent to Chub so the whole pool is drawn from them |
| **Tag matching** | Any included tag | **Any**: a card needs one of the included tags. **All**: it needs every one |
| **Exclude tags** | none | Comma-separated tags; cards carrying any of them are dropped from the results |
| **Minimum favorites** | 0 | Minimum favorites threshold |
| **Minimum chats** | 0 | Minimum chat count |
| **Minimum messages** | 0 | Minimum message count |
| **Minimum age (days)** | any | Only cards at least N days old |
| **Maximum age (days)** | any | Only cards at most N days old (e.g. `7` = last week's releases) |
| **Content** | All eligible cards | Switch to **Safe for work only** to leave out NSFW cards |

The age filters work on card **creation date** and are applied server-side by the Chub API, so the whole discovery pool respects the range. Combine both for a window (e.g. minimum 30 + maximum 90 = cards created 1–3 months ago). Each card shows its age (🗓️) in the stats row.

- Click the **Chub AI Gems** title to return to the discovery page
- Choose **See all** on a discovery row to browse its full catalog ranking
- Choose a **tag** beneath the hero to browse matching catalog cards
- Choose an **author** in the Authors row to search only their cards (`/search?username=…`)

## How Scoring Works

### Depth Signal
A card with 100 chats and 5,000 messages has a depth of 50 messages/chat. That means people are having real conversations, not just sending "hi" and leaving.

### Conversion Signal
Conversion = favorites / exposure, where **exposure = chats + downloads**. Every chat and every download is a chance to favorite, so both count, and a card downloaded far more than it is chatted with does not look like a runaway hit. For example, a card with 1,000 chats, 200 downloads, and 200 favorites has a 16.7% conversion rate (200 / (1000 + 200)). One in six people who try it love it enough to favorite — that's a strong signal regardless of total popularity.

### Why Not Just Favorites?
A card with 10,000 favorites but 200,000 chats and 400,000 messages has:
- Depth: 2 msgs/chat (people bail immediately)
- Conversion: 5% (95% of people don't come back)

That's thumbnail bait. Gems ranks it lower than a card with 500 favorites, 2,000 chats, and 100,000 messages (depth 50, conversion 25%).

### Sources that don't report every count
Not every card site counts what Chub counts: Botbooru has no chats, for example, and some sites have views instead. An adapter declares the counts its site reports (see [Card sources](#card-sources)), and Gems scores with what is there:

- **No chats or messages:** there is no depth. Cards show no Depth figure, the Gem Score uses conversion alone, Sapphire cannot occur, and Deep Discoveries, the Depth sort and the minimum chats and messages filters are hidden. Instant Favorites ranks on conversion alone.
- **Engagement is rescaled** to the weight of both signals, so a card at its pool's medians scores the same whether its source has one signal or two, and thresholds such as Gold stay comparable.
- **Exposure is per source:** conversion divides favorites by the source's exposure counts (chats + downloads on Chub; views on a site that has them).
- **Missing counts are hidden** in cards, sorts and filters rather than shown as 0.

On Chub, which reports everything, scores are unchanged.

## Card sources

Gems is built to run as your own little card search. Everything that talks to a card site lives in a **source adapter** in `sources/`; the rest — the queue, request pacing and ban cooldowns, merging sort orders, Gem scoring, the discovery catalog and the gallery — works the same for any site. Chub (`sources/chub.py`) is the default and only built-in source.

To search another site, write an adapter:

1. Copy `sources/template.py`. It is a commented, working skeleton for a JSON API.
2. Fill in the class attributes (`name`, `label`, the site's `sorts`, `page_size`, `max_pages`) and two methods:
   - `fetch(query, sort, page, deadline, limit=None)` returns one page of raw cards and the site's total match count (or `None`). Send every request through `self.gate.request(...)`, and raise on any failure rather than returning an empty page.
   - `card(raw, query)` turns one raw card into a Gems card with the keys in `sources.REQUIRED_KEYS`. Report counts the site does not have as 0 and list them in `_missing_counts`.
3. Declare what the site reports, if it is not everything Chub has:
   - `counts`: which of favorites, chats, messages and downloads the site has at all.
   - `exposure`: the card keys summed as conversion exposure. The default is chats + downloads; a site with view counts can use `("views",)` and put `views` on its cards.
   - `rose_conversion`: the conversion a card needs for Rose. 0.15 is tuned on Chub's exposure.

   Gems needs a favorites (or likes) count plus at least one signal: depth (chats and messages) or conversion (an exposure count). A signal the site cannot support is left out rather than scored as zero; see [Sources that don't report every count](#sources-that-dont-report-every-count).
4. Run with `GEMS_SOURCE=package.module:ClassName`, or register the class in `sources/__init__.py` and use its `name`.

Notes on the sites we have looked at, with their endpoints, the signals they expose, their crawl rules and our verdicts, are in [`sources/docs/`](sources/docs/). Start a new investigation from [`sources/docs/TEMPLATE.md`](sources/docs/TEMPLATE.md).

Each source keeps its own catalog file, request pacing and ban cooldown, and the gallery's links and labels follow the adapter's `label` and each card's `url`. A search queries every sort in `sorts`, walks pages until results run out (see Discovery below), and merges the pools before scoring, so scores stay relative to the search that produced them. The rarity thresholds are tuned for Chub; a site that reports no downloads will show higher conversion, so expect to adjust `SHINY_*` for it. One process searches one source.

Only point an adapter at listings the site allows automated access to, and that work without your login: never put a personal session token or browser cookie (such as Cloudflare's `cf_clearance`) into a server.

## Discovery and deployment

Run the existing launcher with a single threaded WSGI process. The built-in Gunicorn and Waitress launch configurations use one process. Multiple WSGI processes or replicas have separate queues and must not share an upstream request budget. Worker recycling is disabled so polling traffic cannot interrupt long searches.

Open `/` for discovery or `/search` for upstream search. Each landing-page discovery item is a full search: one catalog-wide search seeds the engagement rows (Crown Jewels, Fresh, Buried Treasure…), the same search in safe mode marks which cards Chub considers safe, and every topic row, including the seasonal one, runs its own search with its query, tags, exclusions and minimums. At server launch these searches go through the shared queue one at a time, so user searches keep their FIFO place. Each is queued again when its search cache entry expires (`SEARCH_CACHE_TTL`, 24 hours), or when its parameters change, such as a new season. Searches are spaced `GEMS_DISCOVERY_SPACING` seconds apart rather than run back to back. A failed refresh is retried after `GEMS_DISCOVERY_RETRY` seconds, doubling on each consecutive failure up to `GEMS_DISCOVERY_RETRY_MAX`. Nothing is queued while Chub requests are paused. A topic row shows the catalog cards its latest search returned. Until a row's first search completes, it falls back to matching catalog records locally. Results are recorded in SQLite, so after a restart only expired searches run again. User searches still add catalog records. Page requests never wait on Chub. Scores are always pool-relative to the search that produced them: the catalog keeps each card's score from the latest search that observed it, and a topic row shows the scores its own search gave its cards, so a card on the landing page matches the search it came from. Records without a stored score are scored together as one pool. Instant Favorites keeps cards whose depth is at least the lowest median depth among the searches that returned them, and ranks them by a 95% lower confidence bound on favorite conversion, using the same prior as smoothed conversion, so a high ratio from a handful of chats does not outrank a proven card. Chub's search results carry no per-card NSFW flag, so a card counts as NSFW when it has an adult tag (`GEMS_NSFW_TAGS`), and as safe once Chub's own safe-mode search has returned it without one. A safe mark is kept when an all-content search sees the card again. Unknown content classification is excluded in safe mode. Topic keywords match the available name, author path, tagline and tags. Chub’s private full-text index is unavailable locally.

SQLite initializes the schema on first read or write. Mount the directory containing `GEMS_CATALOG_PATH` on persistent storage, including SQLite’s WAL sidecars. The initial schema needs no manual migration. Upserts reconcile stable IDs with canonical paths, preserving metadata across renames. Search results populate the projection in batches of 128. An ingestion failure is logged and leaves the completed search usable. The search cache, queue and opaque status subscriptions live in memory. After a restart, submit interrupted searches again. Persistent catalog rows remain available.

| Environment setting | Default | Purpose |
|---|---:|---|
| GEMS_SOURCE | chub | Card source adapter: a registered name or `package.module:ClassName` (see [Card sources](#card-sources)) |
| GEMS_CATALOG_PATH | data/discovery.sqlite3 | SQLite file (`data/discovery-<source>.sqlite3` for sources other than Chub) |
| GEMS_RETENTION_DAYS | 365 | Retention since last observation |
| GEMS_ROTATION_SECONDS | 21600 | Stable preview rotation interval |
| GEMS_BURIED_AUDIENCE | 500 | Maximum chats or downloads for Buried Treasure |
| GEMS_OPTIONAL_ROWS | empty | Comma-separated experimental,hall |
| GEMS_DISABLED_ROWS | empty | Comma-separated row IDs |
| GEMS_ACTIVE_SEARCHES / GEMS_UPSTREAM_WORKERS | 1 / 8 | Concurrent searches and aggregate Chub requests |
| GEMS_QUEUE_CAPACITY / GEMS_MAX_SUBSCRIPTIONS | 16 / 1024 | Waiting jobs and retained subscriptions |
| GEMS_QUEUE_TTL / GEMS_JOB_TIMEOUT / GEMS_STATUS_TTL | 300 / 240 / 120 | Waiting, dispatch and result lifetimes in seconds |
| GEMS_RETRIES / GEMS_BACKOFF_MAX | 2 / 30 | Retries per throttled page and fallback backoff limit in seconds |
| GEMS_DISCOVERY_REFRESH | true | Run the discovery searches at launch and on cache expiry |
| GEMS_UPSTREAM_INTERVAL_MS | 500 | Minimum gap between any two Chub requests (global rate cap) |
| GEMS_BAN_COOLDOWN / GEMS_BAN_COOLDOWN_MAX | 900 / 14400 | Seconds all Chub requests pause after a 403 or Cloudflare challenge, doubling on repeat blocks up to the max |
| GEMS_DISCOVERY_RETRY | 300 | Seconds before a failed discovery search is queued again (doubles per consecutive failure) |
| GEMS_DISCOVERY_RETRY_MAX | 21600 | Upper bound on the discovery retry delay |
| GEMS_DISCOVERY_SPACING | 240 | Seconds between consecutive discovery searches |
| GEMS_NSFW_TAGS | nsfw, nsfl, ntr, netori, nsfw <-> sfw, sfw <-> nsfw, smut, hentai, breeding, porn, bbc | Comma-separated tags that mark a Chub card NSFW (compared on letters and digits, case-insensitive) |
| GEMS_SNAPSHOTS_KEPT | 2 | Catalog snapshots kept per content setting (each is a full catalog copy) |

The asynchronous UI submits `POST /api/search`, polls its returned bearer token at `GET /api/search/<token>`, and detaches with DELETE. Fresh hits bypass scheduling. Equivalent misses share one job and can use different display sorts. Legacy `GET /api/query` waits on the same scheduler. `GET /api/queue` exposes aggregate counts and each discovery search's refresh and expiry times. A 429 pauses upstream dispatch across jobs and legacy showcase requests. On a page failure, a previous complete result within the stale window may be returned with `stale: true`. No partial search enters the cache. RSS and showcase endpoints remain available.

A search walks each sort's pages in order and stops when the results run out: an empty page ends a sort, and so does a short page when Chub's match count (`data.count`) agrees it was the last. A search matching 250 cards sends about 12 requests instead of 72. When Chub refuses a request (403, a Cloudflare challenge, 429 or another error), the `gems.upstream` logger writes a warning with the status, the `server`, `cf-mitigated`, `cf-ray`, `retry-after` and `content-type` headers, a 200-character body excerpt and the number of Chub requests started in the last 60 seconds, so a block can be told apart from a rate limit or an origin error. The legacy `/api/showcase` and `/rss` data does not cache failed topics for 24 hours: if any topic fails it retries in 5 minutes, and if every topic fails the previous data is kept.

Catalog snapshots refresh after writes on a bounded cadence, at most one rebuild every 30 seconds. Building one reads and ranks the whole catalog, which takes seconds for a large one, so it happens in a background thread. Both snapshots are built at startup, and after a change the current snapshot keeps being served until the new one is ready, so page loads never wait for a rebuild. An unchanged snapshot is kept for as long as nothing changes. Only the newest `GEMS_SNAPSHOTS_KEPT` per content setting are kept, and a superseded one for at most 15 minutes. Scrolling past an evicted snapshot continues from the current one. Old shared row URLs can open the current snapshot. `/api/discovery` returns bounded previews. `/api/catalog` accepts a row, filters, snapshot version and offset. Each page returns at most 60 cards.

Run `python -m unittest discover -s tests -v` for the offline regression suite. For browser checks, install Playwright and Pillow, run `python -m playwright install chromium`, then `python tests/check_layout.py`. Set `CHROMIUM_PATH` to use a system Chromium. Pass `--capture` to regenerate the review images. Desktop and phone screenshots in [docs/previews](docs/previews) use synthetic records and image crops from the existing project screenshot.

### Basic Auth (optional)

Protect the whole app (UI, API, RSS) behind HTTP Basic Auth via environment variables:

```bash
GEMS_AUTH_ENABLED=true \
GEMS_AUTH_USERNAME=me \
GEMS_AUTH_PASSWORD=secret \
bash run.sh
```

| Variable | Default | Description |
|---|---|---|
| `GEMS_AUTH_ENABLED` | `false` | Set to `true`/`1`/`yes`/`on` to require login |
| `GEMS_AUTH_USERNAME` | `admin` | Login username |
| `GEMS_AUTH_PASSWORD` | *(empty)* | Login password — must be set when auth is enabled, otherwise all requests are rejected |

When disabled (the default), the app behaves exactly as before.

