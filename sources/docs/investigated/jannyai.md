# JannyAI

- **Status:** investigated, rejected
- **Site:** <https://jannyai.com>
- **Last checked:** 2026-12-09
- **Verdict:** rejected. The index carries no engagement statistics, so
  there is nothing to score, and its access needs a key scraped from the
  client.

## Permission

[verified 2026-12-09] `jannyai.com/robots.txt` returns 403 to plain
clients.

## Access

[extension] A Meilisearch multi-search:

```
POST https://search.jannyai.com/multi-search
Authorization: Bearer <public search key read from the site's client config>
{"queries": [{"indexUid": "janny-characters", "q": "...", ...}]}
```

## Signals

[extension]

- **Fields:** `name`, `description`, `creatorUsername`, `tagIds`,
  `totalToken`, `createdAt`.
- **Counts:** none for chats, messages, favorites or downloads.

## What would change this

Engagement counts in the index. Even then, check the site's stance on using
its search key outside the site.
