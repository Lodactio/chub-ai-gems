# Character Tavern

- **Status:** investigated, blocked by the terms of service pending
  permission
- **Site:** <https://character-tavern.com>
- **Last checked:** 2026-12-09
- **Verdict:**
  - Do not build without written permission. The terms of service prohibit
    automated access.
  - Technically it is the best fit found after Chub: it exposes both chats
    and messages per card, so depth works as on Chub.
  - The build plan below is ready if Character Tavern agrees.

## Permission

[verified 2026-12-09] robots.txt:

```
Allow: /api/account/avatar/
Disallow: /api/
Disallow: /chat/
Sitemap: https://character-tavern.com/sitemap.xml
```

- Card pages (`/character/...`) and search pages (`/search/...`) are allowed.
  Their SvelteKit `__data.json` endpoints are the page data those pages load.
- `/api/` is off limits. That rules out `/api/search/cards`, which the
  SillyTavern extension uses; it also returned a 404 HTML page to us.
[verified 2026-12-09] The terms of service at
<https://character-tavern.com/legal/tos> say, in section 4, "Technical
Ground Rules":

> **No bots.** Fair use applies to everything. Automated access is
> prohibited, abuse determination is at administrator discretion, and
> violations result in immediate access termination.

Section 5, "Don't Do This", lists "Automate access without permission".

robots.txt allowing a path does not override this. Any adapter, live or
crawling, is automated access. The phrase "without permission" leaves the
door open: ask first. Contact points are the Discord
(<https://link.character-tavern.com/discord>) and r/charactertavern.

## Access

All endpoints are anonymous `GET`, with no token and no cookies.

### Card page

```
https://character-tavern.com/character/{author}/{slug}/__data.json
```

[verified 2026-12-09] About 21 KB, devalue-encoded (see the parser notes).

- **Card fields:** `id`, `name`, `path`, `tagline`, `description`,
  `isNSFW`, `createdAt`, `lastUpdatedAt`, `visibility`, `tokenTotal`,
  `analytics_chats`, `analytics_messages`, `isOC`, and the card definitions.
  The card object is in node 2.
- **Rating fields:** `likeCount` and `dislikeCount` are in a separate object.
- **Missing:** there is no download count.

[user] The card page shows the same numbers, for example 77 chats,
2.1K messages, 27.7 messages per chat.

### Search page

```
https://character-tavern.com/search/cards/__data.json?tags=female&x-sveltekit-invalidated=001
```

[verified 2026-12-09]

- **Parameters:** `query`, `tags`, `exclude_tags`, `page`,
  `minimum_tokens`, `maximum_tokens`, `hasLorebook`, `isOC`.
- **Response:** `totalHits`, `hitsPerPage` (30), `totalPages`, `sort`
  (default `best`). For `tags=female`: 2,418 hits over 81 pages.
- **Hit fields:** only `id`, `name`, `tagline`, `path`, `author`,
  `contentWarnings` and `permanentTokens`. There are no counts, so every hit
  needs its card page fetched before it can be scored.

### Sitemap

[verified 2026-12-09] `sitemap.xml` is 1.45 MB and lists 4,415
`/character/{author}/{slug}` URLs, each with a `<lastmod>`.

### Site totals

[verified 2026-12-09] The home page reports about 19,873 characters,
211,207 users and 627,073 messages a day.

The sitemap covers only part of the catalogue; search fills the gap.

## Signals

| Gems field | Character Tavern field | Notes |
|---|---|---|
| chats | `analytics_chats` | |
| messages | `analytics_messages` | |
| favorites | `likeCount` | Treat likes as favorites. Keep `dislikeCount` for later. |
| downloads | none | Set to 0 and list it in `_missing_counts`. |

- Depth = messages / chats, as on Chub.
- Conversion = likes / chats. With no downloads, the exposure is chats alone.
  That makes ratios higher than Chub's, so the Rose threshold needs checking
  against real data before it applies here.

## Why crawl instead of live search

Search hits carry no counts. A live search of one page would cost 1 search
request plus 30 card requests. At the shared 500 ms pace that is about 15 s
per page. Discovery walks many sorts and pages, so it would hammer the site
on every query.

The adapter keeps a local index instead, filled slowly in the background,
and answers `fetch()` from it. The `Source` contract does not change: the
app sees `fetch()` returning cards with counts, as it does for Chub.

## Plan, if permission is granted

What to ask for: permission for a read-only, rate-limited client that
fetches public card pages (or, better, an export or an official endpoint
with counts), named in its User-Agent, linking every card back to
Character Tavern.


1. **Parser.** Write a small devalue decoder for `__data.json`.
   - Each object maps keys to indices into a flat data array.
   - Parse the first line only; later lines are streamed chunks.
   - Locate the card object by its keys (`analytics_chats`, `path`), not by
     a fixed node index.
   - Fail loudly, with a logged excerpt, if an expected field is missing, so a
     site change shows up instead of producing zeros.
2. **Enumerate.** Build the card list from two sources.
   - **Sitemap:** read the paths and their `lastmod`.
   - **Search:** walk the search pages. All cards at 30 per page is about
     660 pages, run once at the start and then only the newest pages.
   - Store the result in a per-source SQLite file,
     `data/discovery-charactertavern.sqlite3`. The `.gitignore` already
     covers it.
3. **Fetch card pages slowly.**
   - Pace: one request about every 2 s, through the source's own
     `UpstreamGate`, so 403s and challenges trigger the usual cooldown.
   - The first full pass over about 20k cards takes about 11 hours. It is
     resumable, and the store is usable while it fills.
4. **Refresh incrementally.**
   - Refetch a card when its sitemap `lastmod` changes.
   - Fetch new paths as they appear.
   - Refetch cards with recent activity every few days, and the rest rarely.
   - Record the time each count was observed.
5. **`fetch(query, sort, page, deadline, limit)`.**
   - Filter the local store by text, tags, the `isNSFW` flag and dates.
   - Sort locally. Supported sorts: messages, chats, likes, newest, recently
     updated.
   - Page the result and return `(cards, count)`.
6. **`card(raw, query)`.** Map stored rows to `REQUIRED_KEYS`.
   - **URL:** `https://character-tavern.com/character/{path}`.
   - **Author:** the first path segment.
   - **Avatar:** check the card JSON for the image path.
   - **`is_fork`:** always `False`.
   - **`_missing_counts`:** `["downloads"]`.
7. **Etiquette.**
   - Send an honest User-Agent naming Gems and the repository URL.
   - Never fetch `/api/` or `/chat/`.
   - Skip anything that needs a login, such as unlisted or private cards.
8. **NSFW.**
   - Respect the card's `isNSFW` flag. Safe mode excludes flagged and
     unknown cards.
   - Do not log in to see more.
9. **Tests.**
   - Fixture `__data.json` files for a card and a search page.
   - Decoder tests.
   - A ToySource-style end-to-end test through `execute`.

## Open questions

- Will Character Tavern permit a read-only client at all? If so, would
  they prefer an export or an official endpoint with counts, so we don't
  need a crawl?
- The search `sort` options other than `best` have not been listed yet.
  Newest first would make step 2 cheaper.
- Does the sitemap leave out NSFW cards, which would explain 4,415 against
  about 19,873?
- Where is the avatar image URL in the card data, and is it under
  `/api/account/avatar/`? That path is explicitly allowed.
- Should dislikes feed the score, for example as a penalty in conversion?
