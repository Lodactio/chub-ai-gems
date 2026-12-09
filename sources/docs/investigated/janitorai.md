# JanitorAI

- **Status:** investigated, rejected
- **Site:** <https://janitorai.com>
- **Last checked:** 2026-12-09
- **Verdict:**
  - Rejected. Every non-browser client gets a Cloudflare challenge.
  - The only way in is to automate a real browser to pass it, which is
    circumventing bot protection.

## Permission

[verified 2026-12-09] `janitorai.com/robots.txt` returns 403 to plain
clients, so even the crawl rules are behind the challenge.

## Access

[extension]

```
GET https://janitorai.com/hampter/characters?page=1&sort=popular&mode=all&search=&tag_id[]=
```

- The extension runs a headless browser to get past the challenge.
- Pages after the first need a login.

## Enumeration and signals

[extension]

- **Sorts:** `latest`, `trending`, `trending24`, `popular`, `relevance`.
- **Page size:** 34.
- **Counts:** `chat` and `message`. Depth would work, but there is no
  favorite count.

## What would change this

An official API, or the site allowing a declared, rate-limited client.
