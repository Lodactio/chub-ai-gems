# Botbooru

- **Status:** investigated, candidate (send the admin a courtesy note first)
- **Site:** <https://botbooru.com>
- **Last checked:** 2026-12-09
- **Verdict:**
  - The only site so far whose terms do not forbid automated access, and
    whose robots.txt leaves the endpoint we need open.
  - One anonymous JSON list endpoint returns every count we would use, so a
    live adapter like Chub's works: no crawl, and no card pages.
  - The catch is scoring: there are no chat or message counts, so there is
    no depth signal.
  - It is an archive with many re-uploads from Chub and Janitor, but it tags
    their origin.

## Permission

### Terms of service

[verified 2026-12-09, also pasted by the maintainer] The terms of service
are at <https://botbooru.com/tos>.

- **Automated access:** not mentioned. There is no clause on bots,
  scraping, crawling or automated access.
- **What does apply:**
  - §3: anonymous visitors may browse "a limited, SFW-only view".
  - §9: the admins may "block IP addresses or other access patterns that
    appear abusive".
  - §10: user-agent strings and IP addresses are logged for abuse
    prevention and analytics.
  - §9: it is "a personal project, not a commercial service".
  - §13: the administrator can be reached through the site's contact
    options.
- **Content (§8):** "Much of Botbooru is an archive". Cards are attributed
  to their original creator where known, and creators can claim them.

### robots.txt

[verified 2026-12-09]

```
User-agent: *
Allow: /$
Disallow: /post/
Disallow: /character/
Disallow: /q/
Disallow: /images/
Disallow: /api/
```

- The list endpoint `/posts/` is not disallowed: `/post/` does not prefix
  `/posts/`.
- The adapter would request only `/posts/`. It would never fetch card
  pages, `/api/` or images.
- Preview images under `/images/` are loaded by the visitor's own browser
  when the gallery shows them, as on the site itself.
- The disallowed paths are what a search-engine crawler would follow.
  Leaving the listing open reads as deliberate, but it is still worth
  confirming with the admin.

## Access

[verified 2026-12-09] Anonymous `GET`, JSON:

```
GET https://botbooru.com/posts/?sort=favorites&sfw_only=true&limit=40&offset=0
```

The response is `{"total": 6119, "total_is_capped": false, "posts": [...]}`.
`total` is the SFW total at the time.

## Enumeration

[extension; `sort=favorites` verified]

| Setting | Value |
|---|---|
| Sorts | `latest`, `favorites`, `views`, `downloads`; each takes an optional `time_window` of day, week or month. Also `curated` and `random`. |
| Page size | 40 by the extension (`limit`); the maximum is untested |
| Paging | `offset` |
| Total | `total` (with `total_is_capped`) |
| Other filters | `q` (search), `min_tokens` |

## Signals

[verified 2026-12-09] Fields on each post:

| Gems field | Botbooru field |
|---|---|
| favorites | `favorite_count` |
| downloads | `downloads` |
| chats | none (Botbooru hosts no chat) |
| messages | none |

- Also available: `views`, `comments_count`, `token_count`, `fork_count`.
- Example: "real.apk" has 11,580 views, 3,220 downloads and 237 favorites.
- **No depth signal.** With the current formula, every card gets the
  prior depth, so the Gem Score reduces to conversion × ln(favorites), and
  Sapphire can never trigger.
- **Conversion:** better as favorites / views, or
  favorites / (downloads + views), than as favorites / downloads.
  `views` is the closest thing to exposure. Declare it with
  `exposure = ("views",)`; see the [index](../README.md#scoring-across-sources).

## Card mapping

[verified 2026-12-09 unless marked]

| Gems key | Source |
|---|---|
| `author_path` | `botbooru/<id>` (stable post id) |
| `name` | `character_name`, falling back to `meta_name` |
| `author` | The first tag with `category: "Writer"`: the creator credit. `uploader_id` is often a re-uploader, and the list gives only the id. [extension] |
| `url` | `https://botbooru.com/post/<id>` [extension, unverified as a human-facing page] |
| `avatar_url` | `https://botbooru.com/images/preview/480/<filename>?v=<card_image_revision>` [extension] |
| `tagline` | `tagline`, falling back to `creator_notes_excerpt` |
| `created_at` | `created_at`: the upload time, not when the card was written |
| `topics` | tag names, minus system tags (`sfw`, `nsfw`, `nsfl`, `multiple_greetings`, `is_fork`, `origin_*`, ...) |
| `nsfw` | From the `sfw`, `nsfw` and `nsfl` system tags. It is `False` throughout in anonymous mode. |
| `is_fork` | `is_fork` |

The `origin_chub` and `origin_janitor` tags [extension] mark re-uploads.
They could be shown as "also on Chub", or filtered out, once Gems searches
more than one source.

## Load

- A discovery pass of 4 sorts × 5 pages × 40 cards is 20 requests.
- At most that, at the default 500 ms spacing, behind the source's own
  `UpstreamGate`.
- Send an honest User-Agent; §10 says they log it, which is the point.

## Plan

1. Send the admin a short note through the site's contact options. Describe
   Gems as in the [index](../README.md#asking-for-permission), and say the
   adapter only reads `/posts/`.
2. Done: per-source signal declarations. Declare
   `counts = ("favorites", "downloads")` and `exposure = ("views",)`, put
   `views` on each card, and set `rose_conversion` from real data. Gems then
   scores on conversion alone, with no flat prior depth.
3. Write `sources/botbooru.py`:
   - It is a live adapter: `fetch` maps `Query` to `sort`, `q`, `sfw_only`,
     `limit` and `offset`, and returns `(posts, total)`.
   - Tags in the query need checking: either `q` takes tag syntax, or tags
     go somewhere else.
   - `card()` follows the mapping above.
4. Tests: a fixture list response, mapping tests, and an end-to-end test
   through `execute`.

## Open questions

- Does `q` accept tag syntax (include, exclude, match all), as on boorus?
- What is the maximum `limit`?
- Is `https://botbooru.com/post/<id>` the page a person should be sent to?
- Does `sfw_only=true` also exclude NSFL? Presumably yes.
- Should Gems drop `origin_chub` re-uploads when the user already searches
  Chub?
