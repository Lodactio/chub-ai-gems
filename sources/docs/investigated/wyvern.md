# Wyvern

- **Status:** investigated, on hold
- **Site:** <https://app.wyvern.chat>
- **Last checked:** 2026-12-09
- **Verdict:**
  - The API itself is usable: public, anonymous for SFW, with good sorts.
  - The site's content signals forbid AI training and block AI crawlers.
    Gems is not an AI crawler and does not train on cards. Even so, the
    site's intent is restrictive enough that we should ask before building.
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
- The crawler blocks are aimed at AI agents. That makes building this from
  an AI-assisted workflow awkward. Ask the site.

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

- Ask Wyvern whether a non-training discovery index is welcome.
- What is the total-count field, and what does it give for paging?
- What is the card URL pattern?
