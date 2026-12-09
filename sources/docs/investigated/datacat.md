# Datacat

- **Status:** investigated, on hold
- **Site:** <https://datacat.run>
- **Last checked:** 2026-12-09
- **Verdict:** hold off.
  - The signals are good: chats, messages and favorites.
  - Much of its catalogue is extracted copies of JanitorAI and Saucepan
    cards, including definitions their authors chose to hide.
  - Its API is disallowed in robots.txt.
  - The SillyTavern extension has deprecated it.

## Permission

[verified 2026-12-09] robots.txt:

```
User-agent: *
Allow: /
Disallow: /api/
Sitemap: https://datacat.run/sitemap.xml
```

- Named search agents (OAI-SearchBot, Claude-User, Claude-SearchBot) are
  allowed everywhere.
- GPTBot and ClaudeBot are limited to `/about`, `/tags`, `/tagverse` and
  `/creatortools/policy`.
- Every data endpoint below is under `/api/`.

## Access

[extension] An anonymous session:

```
POST /api/liberator/identify   {"deviceToken": "<random uuid>"}
  -> {"sessionToken": "..."}
```

Later requests send `X-Session-Token` and `Origin`.

## Enumeration

[extension] Endpoints:

- `/api/characters/recent-public`
- `/api/characters/fresh`
- `/api/tags/faceted`
- `/api/creators/{id}`

Parameters:

- `limit`, `offset`, `summary`, `skipCount`, `tagIds`, `blockedTagIds`
- `sort`: one of `fresh`, `chat_count`, `messages_per_chat`,
  `first_published`, `score`

## Signals

| Gems field | Datacat field |
|---|---|
| chats | `chats` |
| messages | `messages` |
| favorites | `favoritesCount` |
| downloads | none |

## Why on hold

- **Duplicates and content.** Indexing mirrored cards would show
  duplicates of cards from their home sites. It would also send people to
  copies whose hidden definitions were extracted against their authors'
  wishes.
- **Permission.** `/api/` is disallowed for all agents.
- **Security note.** A local experiment (datacat-lean) has real session and
  `cf_clearance` values in its git history. Never reuse that history. Treat
  those tokens as compromised; logging out of Datacat rotates them.

## What would change this

Datacat would need to offer an official API, or restrict itself to cards
whose authors published them there. Even then, it would need dedupe against
the home sites.
