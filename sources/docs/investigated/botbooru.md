# Botbooru

- **Status:** investigated, on hold
- **Site:** <https://botbooru.com>
- **Last checked:** 2026-12-09
- **Verdict:**
  - The listing endpoint is anonymous and has useful sorts.
  - robots.txt disallows the paths where cards and the API live.
  - It has no chat or message counts, so no depth signal.
  - On hold unless the site permits it.

## Permission

[verified 2026-12-09] robots.txt:

```
Allow: /$
Disallow: /post/
Disallow: /character/
Disallow: /q/
Disallow: /images/
Disallow: /api/
```

- Only the home page is allowed. Card pages, images and the API are all
  disallowed.
- The `/posts/` list endpoint is not literally covered, because `/post/`
  does not prefix `/posts/`. Using it would still go against the file's
  evident intent.

[verified 2026-12-09] The terms at <https://botbooru.com/tos> say nothing
about automated access, scraping or bots.

- They do reserve the right to "block IP addresses or other access
  patterns that appear abusive".
- They describe the site as largely an archive of other creators' cards.
- Anonymous visitors get a limited, SFW-only view.
- So robots.txt is the binding signal here.

## Access

[extension]

```
GET https://botbooru.com/posts/?sort=favorites&q=&sfw_only=true&min_tokens=&time_window=week&limit=40&offset=0
```

Anonymous for SFW cards.

## Enumeration

| Setting | Value |
|---|---|
| Sorts | `latest`, `favorites`, `views`, `downloads` (each with an optional `time_window`: day, week or month), `curated`, `random` |
| Page size | 40 |
| Paging | `offset` |

## Signals

[extension]

| Gems field | Botbooru field |
|---|---|
| favorites | `favorite_count` |
| downloads | `downloads` |
| chats | none |
| messages | none |

- `views` and `token_count` are also available.
- Conversion could be favorites / (downloads + views). There is no depth
  signal.

## Open questions

- Ask the site whether listing access is acceptable.
- Botbooru hosts uploaded card files, some of them re-uploads from other
  sites. How are duplicates and provenance handled?
