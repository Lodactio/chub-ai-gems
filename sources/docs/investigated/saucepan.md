# Saucepan

- **Status:** investigated, strong candidate
- **Site:** <https://saucepan.ai>
- **Last checked:** 2026-12-09
- **Verdict:**
  - It has the best signal set after Chub: chats, messages and favorites,
    with a server-side total count.
  - Its search API is anonymous, but browser-scoped: it expects the site's
    own `Origin`.
  - Read its terms (behind an age gate) and ask Saucepan before building it.

## Permission

- [verified 2026-12-09] `saucepan.ai/robots.txt` returns 404. There are no
  stated rules either way.
- Not yet read: the terms of service. [verified 2026-12-09] `/terms` is a
  JavaScript page behind an 18+ age confirmation, so a plain fetch gets no
  text. Read it in a browser before anything else.
  - Character Tavern, Pygmalion and Wyvern all turned out to prohibit
    automated access in their terms, so assume Saucepan might too.
- The API expects `Origin: https://saucepan.ai`. The SillyTavern extension
  routes it through its own `cl-helper` proxy for that reason [extension].
- Setting that header from a server works technically. It is still a
  first-party API, so the polite path is to contact the site and ask.

## Access

[extension]

```
POST https://saucepan.ai/api/v1/search
Origin: https://saucepan.ai
Content-Type: application/json

{"text_search": "...", "tags": [], "excluded_tags": [], "fandom_tags": [],
 "limit": 96, "offset": 0, "sus": false, "order_by": "popularity",
 "asc": false, "open_definition_only": false}
```

- **Body fields:** `sus` is the NSFW switch; `order_by` is one of
  `created`, `trending` or `popularity`.
- **Authentication:** none for search. A token is needed only for card
  definitions, which Gems does not need.

## Enumeration

| Setting | Value |
|---|---|
| Sorts | `created`, `trending`, `popularity` |
| Page size | 96 (`limit`) |
| Paging | `offset` |
| Total | `total_count` in the response, so `more_pages` can stop exactly |

## Signals

[extension]

| Gems field | Saucepan field |
|---|---|
| chats | `chat_count` |
| messages | `interaction_count` |
| favorites | `favorite_count` |
| downloads | none |

- Depth = messages / chats.
- Conversion = favorites / chats.
- As with Character Tavern, there are no downloads, so conversion
  thresholds need re-tuning.

## Filtering

| Gems filter | Saucepan field |
|---|---|
| text | `text_search` |
| tags | `tags`, plus `fandom_tags` |
| excluded tags | `excluded_tags` |
| NSFW | `sus` |
| author | not seen |
| date | not seen |

## Plan, if the site agrees

1. Write a live adapter, like Chub's. No crawl is needed, because hits
   already carry counts.
2. Walk three sorts, about 5 pages of 96 each.
3. Use the source's own gate at the default pace.
4. Send an honest User-Agent. Send the `Origin` header only if the site
   says to.

## Open questions

- What do the terms of service say about automated access?

- Verify the request and response directly. Everything above is from the
  extension's code.
- Does `interaction_count` count messages, or something broader?
- Which fields give the card URL and avatar URL?
- Is there an author filter?
