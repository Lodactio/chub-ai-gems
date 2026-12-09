# Chub

- **Status:** implemented (`sources/chub.py`, `ChubSource`, the default)
- **Site:** <https://chub.ai>
- **Last checked:** 2026-12-09
- **Verdict:** the original source; every other source is measured against it.

## Permission

- Gems uses Chub's public search API, `api.chub.ai/search`, the same one
  Chub's own front end calls.
- Chub sits behind Cloudflare. Bursts of unpaced requests from older Gems
  versions led to 403 bans (issue #13, first seen 12/03). Since #30 every
  request goes through `UpstreamGate`:
  - at least 500 ms between requests;
  - a 900 s pause on a 403 or a challenge, doubling up to 4 h;
  - discovery searches spaced 240 s apart.
- [verified 2026-12-09] Both `chub.ai/robots.txt` and the API return 403 to
  this cloud container, so their current rules could not be read from here.
  Re-check from a residential connection.

## Access

`GET https://api.chub.ai/search` with no authentication. The adapter sends a
browser User-Agent; see open questions.

## Enumeration

| Setting | Value |
|---|---|
| Sorts walked | `msgs_user`, `download_count`, `default` (favorites), `last_activity_at`, `trending`, `created_at` |
| Page size | 200 (`first`) |
| Max pages per sort | 12 |
| Paging | `page` from 1; `data.count` gives the total, so paging stops on the last page |
| Showcase sort | `download_count` |

## Signals

| Gems field | Chub field |
|---|---|
| favorites | `n_favorites` |
| chats | `nChats` |
| messages | `nMessages` |
| downloads | `starCount` (the download count, despite the name) |

- Depth = messages / chats.
- Conversion = favorites / (chats + downloads).
- All three Gem signals are present; this is the only source so far with
  both chats and downloads.

## Filtering

| Gems filter | Chub parameter |
|---|---|
| text | `search` |
| tags | `topics`, with `inclusive_or` for any-versus-all |
| NSFW | `nsfw` (`venus=false` always) |
| creation date | `min_days_ago`, `max_days_ago` |
| author | `username` |
| forks | `include_forks=false` unless asked |

## Card mapping

- `author_path` is `fullPath`; `author` is its first segment.
- The card URL is `https://chub.ai/characters/<fullPath>`.
- `is_fork` is set from `forkedFrom` or `isFork`.
- A missing `nsfw` flag stays unknown, except in a safe-mode search.

## Open questions

- The adapter sends a Chrome User-Agent. An honest one naming the project
  would be more polite. Test whether Chub accepts it before switching.
- Re-read Chub's robots.txt and terms of service from an unblocked
  connection and record them here. Three of the four other candidate sites
  whose terms we could read prohibit automated access, so check that Chub's
  terms allow what Gems does.
