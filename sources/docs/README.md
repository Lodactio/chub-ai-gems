# Card source notes

Gems talks to card sites through the adapters in `sources/` (see the
"Card sources" section of the main README). This folder records what we
know about each site before and after an adapter exists, so nobody has to
re-run the same investigation.

| Folder | Meaning |
|---|---|
| [`implemented/`](implemented/) | Has an adapter in `sources/` and ships with Gems. |
| [`planned/`](planned/) | Investigated, passed the checklist, and has a concrete build plan. |
| [`investigated/`](investigated/) | Looked at; either still undecided, on hold, or rejected. The verdict says which. |

A note moves between folders as its status changes. Rejected notes stay so
the reasoning isn't lost.

No site is in `planned/` right now. Character Tavern was planned, until its
terms of service turned out to prohibit automated access. Its build plan
is kept in its note, for if permission is granted.

## Asking for permission

Most sites that allow anything at all only allow it "with permission".
When asking, describe Gems honestly:

- a small, self-hosted, read-only discovery tool;
- one request at a time, paced, with backoff on any refusal;
- an identifying User-Agent;
- no definitions stored, no chats, no login;
- every card links back to the site.

Ask whether they would prefer to offer an export or an endpoint with counts
instead. Record the answer, with its date and source, in the site's note.

## Summary

| Source | Status | Signals for the score | Access | Verdict |
|---|---|---|---|---|
| [Chub](implemented/chub.md) | Implemented | chats, messages, favorites, downloads | Public JSON search API | Default source |
| [Character Tavern](investigated/charactertavern.md) | Investigated | chats, messages, likes | Public SvelteKit page data | Blocked: terms prohibit automated access; ask permission |
| [Saucepan](investigated/saucepan.md) | Investigated | chats, messages, favorites | Public search POST, needs Origin header | Strong signals; terms unread (age-gated); ask first |
| [Pygmalion](investigated/pygmalion.md) | Investigated | chats, stars, downloads, views (no messages) | Public Connect-RPC, SFW only | Blocked: terms prohibit bots and scrapers; ask permission |
| [Wyvern](investigated/wyvern.md) | Investigated | messages, likes, views (no chats) | Public explore API | Blocked: terms prohibit automated access without written permission |
| [Botbooru](investigated/botbooru.md) | Investigated | downloads, favorites, views (no chats or messages) | Anonymous JSON list endpoint, not disallowed | Best candidate: terms allow it; needs depth-free scoring; courtesy note to admin |
| [Datacat](investigated/datacat.md) | Investigated | chats, messages, favorites | Anonymous session token, `/api/` disallowed | On hold, mirrors other sites' cards |
| [RisuRealm](investigated/risurealm.md) | Investigated | downloads only, rounded ("20.9k") | Undocumented page data; only download is documented | Rejected: nothing to score, terms allow documented APIs only |
| [JanitorAI](investigated/janitorai.md) | Investigated | chats, messages | Cloudflare challenge on every client | Rejected |
| [JannyAI](investigated/jannyai.md) | Investigated | none | Meilisearch with scraped key | Rejected |

## Evaluation checklist

Answer each of these in the source's note before writing an adapter.

1. **Permission.** What do robots.txt, the terms of service and any content
   signals say? Read the terms first: a robots.txt `Allow` does not
   override terms that prohibit automated access.
   Is there a documented or public API? We do not bypass bot protection
   (Cloudflare challenges, captchas), we do not use personal session tokens
   or `cf_clearance` cookies in a server, and we respect `Disallow`.
2. **Access.** Which endpoint, which method, what authentication? Does it
   work anonymously from a plain HTTP client?
3. **Enumeration.** Can we list cards by a useful sort, with paging and a
   total count? What page size and how many pages?
4. **Signals.** Which engagement counts are exposed per card? Gems needs a
   depth signal (messages per chat) and a conversion signal (favorites or
   likes per exposure). Note which ones are missing.
5. **Exposure.** What should the conversion denominator be on this site
   (chats, views, downloads)?
6. **Filtering.** Text search, tags (include, exclude, match all), NSFW,
   date range, author, forks.
7. **Card mapping.** How each field in `sources.base.REQUIRED_KEYS` is
   filled, and the canonical URL of a card.
8. **Load.** Requests needed for a full discovery pass, and the pace we'll
   use. Default: the shared `UpstreamGate`, 500 ms minimum spacing, ban
   cooldown on 403 or a challenge.
9. **Content.** Does the site host original cards, or copies of other
   sites' cards? Mirrors would create duplicates and can carry definitions
   their authors hid.

## Scoring across sources

The Gem Score's medians are taken per pool, so the score adapts to a new
source by itself. What a source lacks is declared on the adapter (`counts`,
`exposure` and `rose_conversion` in `sources/base.py`). Gems then leaves out
the signals it cannot compute, and does not score them as zero. See "Sources
that don't report every count" in the main README.

- **No chats or messages:** no depth. This applies to Botbooru (neither),
  Wyvern (no chats) and Pygmalion (no messages). The score uses
  conversion alone, rescaled to the same scale.
- **Exposure:** choose the count that best measures "saw the card" on that
  site: chats + downloads on Chub, views where a site has them.
- **Rose threshold:** 0.15 is tuned on Chub's exposure. Set
  `rose_conversion` from the site's own data, for example around its
  top 5-10% of conversion.

## Provenance

Each fact in a note is marked:

- **[verified]**: fetched directly by us, with the date.
- **[extension]**: read from the source code of
  [SillyTavern-CharacterLibrary](https://github.com/Sillyanonymous/SillyTavern-CharacterLibrary)
  v7.2.4 (2026-11-20), which talks to many of these sites. Treat as likely
  but unconfirmed: sites change.
- **[user]**: observed by the maintainer in a browser.

Use [`TEMPLATE.md`](TEMPLATE.md) for a new site.
