# nyaa-shim

A Torznab API front-end for [Nyaa](https://nyaa.si) that can page through
**all** search results.

## Why

Prowlarr's built-in Nyaa.si indexer reads Nyaa's RSS feed
(`https://nyaa.si/?page=rss&q=...`). That feed returns at most 75 results
and ignores the `p` page parameter entirely (page 1 and page 2 return
identical output). So when Prowlarr's UI asks for the next chunk
(`Offset: 100`), the indexer returns the same 75 and Prowlarr slices past
the end: "No search results found". The built-in indexer can never page,
and Prowlarr's Cardigann engine exposes no page variable, so a custom
Cardigann definition can't fix it either.

Nyaa's HTML listing *does* paginate: `https://nyaa.si/?q=...&p=2` returns
the next 75 results. This shim bridges the two.

## How it works

- Implements the Torznab subset Prowlarr needs:
  - `GET /api?t=caps`
  - `GET /api?t=search|tvsearch|movie&q=...&cat=...&limit=...&offset=...`
- Translates `offset`/`limit` into the Nyaa HTML pages (75 per page) that
  cover the requested window, fetches them, parses the results table
  (title, view id, category, size, date, seeders, leechers, completed
  downloads, `.torrent` URL, magnet), concatenates, slices, and emits
  Torznab RSS with `size`, `seeders`, `peers`, `leechers`, `downloads`,
  `infohash`, and `magneturl` attrs.
- No explicit sort is requested, so ordering matches the RSS feed's
  behavior (Nyaa default, newest first).
- `tvsearch`: if `season` and `ep` are given and the query has no episode
  token yet, `S<season>E<ep>` (zero-padded) is appended to the query.
- `apikey` is accepted and ignored.
- Fetches to nyaa.si are serialized and cached for 60 seconds; a normal
  browser User-Agent is sent.
- Python 3 standard library only; single-file app (`app.py`).

## Category mapping

Nyaa accepts a single category per query, so the fetch category is chosen
from the requested Torznab categories:

| Torznab request | Nyaa fetch category |
| --- | --- |
| contains `5070` (TV/Anime) | `1_0` (Anime) |
| anything else | `0_0` (All) |

Per-item Torznab categories are derived from each result's Nyaa category:

| Nyaa category | Torznab categories |
| --- | --- |
| `1_x` Anime | `5000`, `5070` |
| `4_x` Live Action | `5000` |
| `2_x` Audio | `3000` |
| `3_x` Literature | `7000` |
| `5_x` Pictures | `8000` |
| `6_x` Software | `4000` |

## Run

```sh
docker build -t nyaa-shim .
docker run -p 8080:8080 nyaa-shim
# or: PORT=8080 python3 app.py
```

Then add it to Prowlarr as a **Generic Torznab** indexer with the base
URL of the service.

## Tests

```sh
python3 -m unittest discover -s tests
```

The parser tests run against a captured Nyaa listing page in
`tests/fixtures/search.html`.
