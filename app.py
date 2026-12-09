#!/usr/bin/env python3
"""nyaa-shim: a Torznab API front-end for Nyaa.

Prowlarr's built-in Nyaa indexer reads Nyaa's RSS feed, which returns at
most 75 results and ignores the page parameter, so searches can never page.
Nyaa's HTML listing does paginate (75/page), so this shim translates
Torznab offset/limit into HTML page fetches and emits Torznab RSS.
"""

import base64
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from email.utils import formatdate
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape, quoteattr

NYAA = "https://nyaa.si"
PAGE_SIZE = 75
CACHE_TTL = 60
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

# Nyaa category prefix -> Torznab categories reported per item.
NYAA_PREFIX_CATS = {
    "1": [5000, 5070],  # Anime
    "4": [5000],        # Live Action
    "2": [3000],        # Audio
    "3": [7000],        # Literature
    "5": [8000],        # Pictures
    "6": [4000],        # Software
}

CAPS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<caps>
  <server version="1.0" title="Nyaa Shim"/>
  <limits max="500" default="100"/>
  <searching>
    <search available="yes" supportedParams="q"/>
    <tv-search available="yes" supportedParams="q,season,ep"/>
    <movie-search available="yes" supportedParams="q"/>
  </searching>
  <categories>
    <category id="2000" name="Movies">
      <subcat id="2010" name="Movies/Foreign"/>
      <subcat id="2020" name="Movies/Other"/>
      <subcat id="2030" name="Movies/SD"/>
      <subcat id="2040" name="Movies/HD"/>
      <subcat id="2045" name="Movies/UHD"/>
      <subcat id="2050" name="Movies/BluRay"/>
      <subcat id="2060" name="Movies/3D"/>
      <subcat id="2070" name="Movies/DVD"/>
      <subcat id="2080" name="Movies/WEB-DL"/>
      <subcat id="2090" name="Movies/x265"/>
    </category>
    <category id="3000" name="Audio"/>
    <category id="4000" name="PC"/>
    <category id="5000" name="TV">
      <subcat id="5070" name="TV/Anime"/>
    </category>
    <category id="7000" name="Books"/>
    <category id="8000" name="Other"/>
  </categories>
</caps>
"""


def nyaa_category(torznab_cats):
    """Pick the single Nyaa category for a fetch from requested Torznab cats."""
    if 5070 in torznab_cats:
        return "1_0"
    return "0_0"


_SIZE_RE = re.compile(r"([\d.]+)\s*(Bytes|KiB|MiB|GiB|TiB)")
_SIZE_MULT = {"Bytes": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3, "TiB": 1024**4}


def parse_size(text):
    m = _SIZE_RE.search(text or "")
    if not m:
        return 0
    return int(float(m.group(1)) * _SIZE_MULT[m.group(2)])


def infohash_from_magnet(magnet):
    if not magnet:
        return ""
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(magnet).query)
    for xt in qs.get("xt", []):
        if xt.startswith("urn:btih:"):
            h = xt[len("urn:btih:"):]
            if len(h) == 40:
                return h.lower()
            if len(h) == 32:  # base32 form
                try:
                    return base64.b32decode(h.upper()).hex()
                except Exception:
                    return ""
    return ""


class _RowParser(HTMLParser):
    """Collects table rows (lists of cells) from the torrent-list table.

    Each cell is a dict: text (str), links (list of (href, title)), timestamp.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self._in_table = False
        self._row = None
        self._cell = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "table" and "torrent-list" in attrs.get("class", ""):
            self._in_table = True
        elif self._in_table and tag == "tr":
            self._row = []
        elif self._in_table and self._row is not None and tag == "td":
            self._cell = {"text": [], "links": [], "timestamp": attrs.get("data-timestamp")}
        elif self._cell is not None and tag == "a":
            self._cell["links"].append((attrs.get("href", ""), attrs.get("title", "")))

    def handle_endtag(self, tag):
        if tag == "table":
            self._in_table = False
        elif self._in_table and tag == "td" and self._cell is not None:
            self._cell["text"] = "".join(self._cell["text"]).strip()
            self._row.append(self._cell)
            self._cell = None
        elif self._in_table and tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell["text"].append(data)


_VIEW_RE = re.compile(r"^/view/(\d+)$")
_CAT_RE = re.compile(r"[?&]c=(\d+_\d+)")


def parse_rows(html_text):
    """Parse Nyaa listing HTML into a list of release dicts."""
    parser = _RowParser()
    parser.feed(html_text)
    items = []
    for cells in parser.rows:
        if len(cells) < 8:
            continue
        view_id, title = None, ""
        for href, link_title in cells[1]["links"]:
            m = _VIEW_RE.match(href)
            if m:
                view_id = m.group(1)
                title = link_title
                break
        if view_id is None:
            continue
        if not title:
            title = cells[1]["text"]
        nyaa_cat = ""
        for href, _t in cells[0]["links"]:
            m = _CAT_RE.search(href)
            if m:
                nyaa_cat = m.group(1)
                break
        download_url = ""
        magnet = ""
        for href, _t in cells[2]["links"]:
            if href.endswith(".torrent"):
                download_url = urllib.parse.urljoin(NYAA, href)
            elif href.startswith("magnet:"):
                magnet = href
        try:
            timestamp = int(cells[4]["timestamp"] or 0)
        except ValueError:
            timestamp = 0

        def _int(text):
            try:
                return int(re.sub(r"[^\d]", "", text) or 0)
            except ValueError:
                return 0

        items.append({
            "id": view_id,
            "title": title,
            "nyaa_cat": nyaa_cat,
            "size": parse_size(cells[3]["text"]),
            "timestamp": timestamp,
            "seeders": _int(cells[5]["text"]),
            "leechers": _int(cells[6]["text"]),
            "downloads": _int(cells[7]["text"]),
            "download_url": download_url or f"{NYAA}/download/{view_id}.torrent",
            "magnet": magnet,
            "infohash": infohash_from_magnet(magnet),
        })
    return items


_fetch_lock = threading.Lock()
_cache = {}


def fetch_page(query, nyaa_cat, page):
    """Fetch and parse one Nyaa listing page (1-based). Cached 60s; serialized."""
    key = (query, nyaa_cat, page)
    with _fetch_lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL:
            return hit[1]
        url = NYAA + "/?" + urllib.parse.urlencode(
            {"q": query, "c": nyaa_cat, "f": 0, "p": page})
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8", "replace")
        rows = parse_rows(body)
        _cache[key] = (time.time(), rows)
        return rows


def search(query, torznab_cats, limit, offset):
    """Return (items, total) covering [offset, offset+limit) across Nyaa pages."""
    ncat = nyaa_category(torznab_cats)
    first = offset // PAGE_SIZE
    last = (offset + limit - 1) // PAGE_SIZE
    rows = []
    for page in range(first, last + 1):
        rows.extend(fetch_page(query, ncat, page + 1))
    start = offset - first * PAGE_SIZE
    items = rows[start:start + limit]
    fetched_end = first * PAGE_SIZE + len(rows)
    total = fetched_end
    if rows and len(rows) % PAGE_SIZE == 0:
        total = fetched_end + PAGE_SIZE  # last page full: assume at least one more
    return items, total


def item_xml(item, extra_cats=()):
    view_url = f"{NYAA}/view/{item['id']}"
    cats = NYAA_PREFIX_CATS.get(item["nyaa_cat"].split("_")[0], [5000])
    for c in extra_cats:
        if c not in cats:
            cats.append(c)
    attrs = [("category", str(c)) for c in cats]
    attrs += [
        ("size", str(item["size"])),
        ("seeders", str(item["seeders"])),
        ("peers", str(item["seeders"] + item["leechers"])),
        ("leechers", str(item["leechers"])),
        ("downloads", str(item["downloads"])),
    ]
    if item["infohash"]:
        attrs.append(("infohash", item["infohash"]))
    if item["magnet"]:
        attrs.append(("magneturl", item["magnet"]))
    attr_xml = "".join(
        f'\n      <torznab:attr name="{name}" value={quoteattr(value)}/>'
        for name, value in attrs)
    return f"""    <item>
      <title>{escape(item['title'])}</title>
      <guid isPermaLink="true">{view_url}</guid>
      <link>{escape(item['download_url'])}</link>
      <pubDate>{formatdate(item['timestamp'], usegmt=True)}</pubDate>
      <size>{item['size']}</size>
      <enclosure url={quoteattr(item['download_url'])} length="{item['size']}" type="application/x-bittorrent"/>{attr_xml}
    </item>"""


def feed_xml(items, offset, total, extra_cats=()):
    body = "\n".join(item_xml(i, extra_cats) for i in items)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <atom:link rel="self" type="application/rss+xml"/>
    <title>Nyaa Shim</title>
    <torznab:response offset="{offset}" total="{total}"/>
{body}
  </channel>
</rss>
"""


def error_xml(code, description):
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<error code="{code}" description={quoteattr(description)}/>')


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, body, content_type="text/xml; charset=utf-8", status=200):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        if parsed.path == "/":
            self._send("nyaa-shim ok\n", "text/plain; charset=utf-8")
            return
        if parsed.path != "/api":
            self._send(error_xml(404, "not found"), status=404)
            return
        t = params.get("t", "")
        if t == "caps":
            self._send(CAPS_XML)
            return
        if t not in ("search", "tvsearch", "movie"):
            self._send(error_xml(203, f"unsupported function: {t or 'missing'}"))
            return
        query = params.get("q", "")
        if t == "tvsearch":
            season, ep = params.get("season"), params.get("ep")
            if season and ep and not re.search(r"S\d{1,2}E\d{1,3}", query, re.I):
                try:
                    query = f"{query} S{int(season):02d}E{int(ep):02d}".strip()
                except ValueError:
                    pass
        cats = set()
        for part in params.get("cat", "").split(","):
            try:
                cats.add(int(part))
            except ValueError:
                pass
        try:
            limit = min(max(int(params.get("limit", "100")), 1), 500)
            offset = max(int(params.get("offset", "0")), 0)
        except ValueError:
            self._send(error_xml(201, "invalid limit/offset"))
            return
        try:
            items, total = search(query, cats, limit, offset)
        except Exception as exc:
            self._send(error_xml(900, f"nyaa fetch failed: {exc}"))
            return
        # Nyaa categories don't distinguish movies, so under a movie search
        # tag items with the requested context (the *arr apps validate that
        # returned items carry a configured category).
        extra = [2000] if any(2000 <= c < 3000 for c in cats) else []
        self._send(feed_xml(items, offset, total, extra))


def main():
    port = int(os.environ.get("PORT", "8080"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
