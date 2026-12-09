# Wyvern

- **Status:** investigated, blocked by the terms of service pending
  permission
- **Site:** <https://app.wyvern.chat>
- **Last checked:** 2026-12-09
- **Verdict:**
  - The terms of service prohibit automated access without prior written
    permission, and warn of legal action. Do not build without permission.
  - Technically the API is usable: public, anonymous for SFW, with good
    sorts.
  - There is no chat count, so depth has to come from messages / views.

## Permission

[verified 2026-12-09] robots.txt includes:

```
Content-Signal: search=yes, ai-train=no, use=reference
Allow: /
```

- It also disallows named AI crawlers, ClaudeBot among them.
- `search=yes` and `use=reference` fit a search and discovery tool that
  links back to the card. `ai-train=no` does not apply to Gems.
- The crawler blocks are aimed at AI agents.

[verified 2026-12-09] The terms at <https://app.wyvern.chat/policy>,
section 3A, "Automated Access & Scraping", define automated access as any
software that "issue[s] requests to WyvernChat without a live user manually
initiating each action in real time".

- Automated access is prohibited "except where we have granted prior
  written permission". That explicitly includes using a crawler to "access,
  query, copy, or monitor ... character cards" and harvesting content
  programmatically.
- The only exceptions are standard search-engine indexing and
  accessibility tools.
- Violations may lead to "rate limiting, IP blocking, account suspension,
  and/or legal action under applicable computer-misuse laws".

## Access

[extension]

```
GET https://api.wyvern.chat/exploreSearch/characters
    ?limit=48&page=1&tags=&q=&sort=popular&order=DESC&rating=none
```

- **Anonymous:** SFW cards. The `nsfw-popular` sort also works without a
  login.
- **Other NSFW listings:** need a Firebase login. The Firebase key in the
  extension is a public web client key, not a secret, but Gems will not log
  in.

## Enumeration

| Setting | Value |
|---|---|
| Sorts | `popular`, `nsfw-popular`, `recommended`, `created_at`, `votes`, `messages` |
| Page size | 48 |
| Paging | `page` |

## Signals

[extension] From `statistics_record` / `entity_statistics`:

| Gems field | Wyvern field |
|---|---|
| favorites | `likes` |
| messages | `messages` |
| chats | none |
| downloads | none |

- There is also `views`.
- Without chats, depth could be approximated as messages / views. That is
  a different quantity from Chub's depth, so it needs its own thresholds.

## Open questions

- Ask Wyvern for written permission for a read-only discovery client.
- What is the total-count field, and what does it give for paging?
- What is the card URL pattern?
