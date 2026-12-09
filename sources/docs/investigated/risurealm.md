# RisuRealm

- **Status:** investigated, rejected
- **Site:** <https://realm.risuai.net> (the card hub of RisuAI)
- **Last checked:** 2026-12-09
- **Verdict:** rejected on two counts.
  - **Signals:** the only engagement figure is a download count, and it
    comes pre-rounded as a display string ("20.9k"). There are no
    favorites, chats or messages, so there is nothing for depth or
    conversion.
  - **Permission:** the terms prohibit crawling or scraping except through
    the documented API, and the only documented endpoint is a single-card
    download. There is no documented listing.

## Permission

[verified 2026-12-09]

- **robots.txt** is Cloudflare's content-signals preamble only: no
  `Content-Signal:` line and no rules.
- **Terms of service** (<https://sv.risuai.xyz/hub/tos>, in effect since
  2024-12-11; they cover RisuAI, RisuRealm and Risu Account). Article 8.2
  forbids:

  > 8. Crawling, scraping, or otherwise obtaining data from the Services
  > 'without permission' or 'without through the Services's documented
  > APIs', without being search engines.
  >
  > 9. Using the RisuRealm's data and contents for training AI models unless
  > the data and contents are created by the User.

- **API documentation** (<https://realm.risuai.net/help/api/>):
  - It says "We recommend using the API in client-side with cors option,
    as it is has rate limiting and is not designed for server-side use. We
    do not allow usage of non-documentated endpoints."
  - The one documented endpoint is
    `GET /api/v1/download/:format/:id`, which downloads one card. Its
    `non_commercial` flag unlocks cards whose licence restricts API use.
- **The "search engine" exception:** Gems arguably is a search engine for
  cards. It builds an index and returns links. Even so, the listing it would
  need is an undocumented endpoint, which the API page forbids outright. It
  is not a basis to build on.
- **Contact:** <support@risuai.net> and the Risu Discord, linked from
  <https://realm.risuai.net/help>.

## Access (for the record; undocumented, do not use)

[verified 2026-12-09] RisuRealm is a SvelteKit app. Its pages load
devalue-encoded page data:

```
GET https://realm.risuai.net/__data.json?sort=&page=1&x-sveltekit-invalidated=01
GET https://realm.risuai.net/character/<id>/__data.json?x-sveltekit-invalidated=01
```

- The list page holds `cards` (60 per page), plus `page`, `sort`, `nsfw`,
  `mode` and `search`. There is no total count.
- **Sorts:** the UI offers "Recommended" (the default) and "Latest" (`sort=`
  empty).
- **Modes:** Character, Preset, Module & Lorebook.
- **The card page adds nothing** beyond the rendered description and the
  author's username.
- **Card fields:** `name`, `desc`, `download`, `id`, `img`, `tags`,
  `authorname`, `creator`, `license` (for example "CC BY-NC 4.0"), `date`,
  `type`, `haslore`, `hasEmotion`, `hasAsset`, `hidden`, `original`.
  - `download` is a display string such as `"20.9k"` or `"72k"`.
  - `date` is in minutes since the Unix epoch: 28264889 is September 2023.
- **Images:** `https://sv.risuai.xyz/resource/<img>`.

The search syntax (<https://realm.risuai.net/help/search>) is rich:
`tag:`, `author:`, `name:`, `desc:` and `!exclude`, at most 10 terms and 200
characters.

## Signals

| Gems field | RisuRealm field |
|---|---|
| downloads | `download`, rounded to 3 significant figures and formatted ("20.9k") |
| favorites | none |
| chats | none |
| messages | none |

With downloads alone, the Gem Score reduces to popularity, which is the
opposite of what Gems is for.

## What would change this

All of these:

- a documented listing or search endpoint;
- exact counts;
- at least one engagement signal beyond downloads, such as likes or
  favorites;
- and either server-side use being allowed, or Gems running the adapter in
  the visitor's browser.

The last is an unusual shape for Gems, but it fits the "client-side with
cors" guidance.

RisuRealm is a large hub with many Korean-language cards, so it would add
real coverage if those conditions were ever met.
