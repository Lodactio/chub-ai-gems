# Pygmalion

- **Status:** investigated, possible
- **Site:** <https://pygmalion.chat>
- **Last checked:** 2026-12-09
- **Verdict:**
  - It has a public, anonymous, structured API, but it serves only SFW cards
    without a login.
  - It has no message counts, so there is no depth signal. It would need a
    score variant that works without depth.

## Permission

- [verified 2026-12-09] Both `pygmalion.chat/robots.txt` and
  `server.pygmalion.chat/robots.txt` contain only Cloudflare's
  content-signals preamble.
  - The file has no `Content-Signal:` line and no `Disallow` rules, so
    nothing is restricted.
  - The preamble says signals, where present, are binding.
- Not yet read: the terms of service.

## Access

[extension] Connect-RPC over GET:

```
GET https://server.pygmalion.chat/galatea.v1.PublicCharacterService/CharacterSearch
    ?connect=v1&encoding=json&message=<url-encoded JSON request>
```

- **Anonymous:** SFW only.
- **NSFW:** `includeSensitive` needs a Bearer token, which Gems will not
  use.

## Enumeration

| Setting | Value |
|---|---|
| Sorts (`orderBy`) | `downloads`, `stars`, `views`, `approved_at`, `token_count` |
| Page size | 24 (`pageSize`) |
| Paging | `page`, counted from 0 |
| Total | `totalItems` |

## Signals

[extension]

| Gems field | Pygmalion field |
|---|---|
| favorites | `stars` |
| downloads | `downloads` |
| chats | `chatCount` |
| messages | none |

- No depth signal.
- Conversion could be stars / (chats + downloads), or stars / views.

## Plan, if pursued

1. First give the scoring a per-source signal declaration, so a missing
   depth signal drops out of the score instead of counting as zero.
2. Write a live adapter in safe mode only. In safe mode the API returns only
   SFW cards, so `nsfw` is `False`.
3. Discovery: about 5 sorts, a few pages of 24 each.

## Open questions

- Verify the request format and response fields directly.
- Is there a tag filter, and an author filter?
- What is the card URL pattern?
- Is `views` a better exposure than chats for conversion?
