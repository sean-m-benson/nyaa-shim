import base64
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import app

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "search.html")


class ParseRowsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(FIXTURE, encoding="utf-8") as fh:
            cls.items = app.parse_rows(fh.read())

    def test_row_count(self):
        self.assertEqual(len(self.items), 3)

    def test_first_row_fields(self):
        item = self.items[0]
        self.assertEqual(item["id"], "2188504")
        self.assertTrue(item["title"].startswith("[Yameii] Digimon Beatbreak"))
        self.assertEqual(item["nyaa_cat"], "1_2")
        self.assertEqual(item["download_url"], "https://nyaa.si/download/2188504.torrent")
        self.assertEqual(item["timestamp"], 1795249213)
        self.assertEqual(item["seeders"], 15)
        self.assertEqual(item["leechers"], 4)
        self.assertEqual(item["downloads"], 388)
        self.assertGreater(item["size"], 10**9)
        self.assertEqual(item["infohash"], "077247ce1d3d09480350142f50fd39ac66863964")


class HelpersTest(unittest.TestCase):
    def test_parse_size(self):
        self.assertEqual(app.parse_size("1.5 GiB"), int(1.5 * 1024**3))
        self.assertEqual(app.parse_size("850 MiB"), 850 * 1024**2)
        self.assertEqual(app.parse_size("123 Bytes"), 123)
        self.assertEqual(app.parse_size("junk"), 0)

    def test_infohash_base32(self):
        raw = bytes(range(20))
        b32 = base64.b32encode(raw).decode()
        magnet = f"magnet:?xt=urn:btih:{b32}&dn=x"
        self.assertEqual(app.infohash_from_magnet(magnet), raw.hex())

    def test_infohash_missing(self):
        self.assertEqual(app.infohash_from_magnet(""), "")
        self.assertEqual(app.infohash_from_magnet("magnet:?dn=x"), "")

    def test_nyaa_category(self):
        self.assertEqual(app.nyaa_category({5000, 5070}), "1_0")
        self.assertEqual(app.nyaa_category({5000}), "0_0")
        self.assertEqual(app.nyaa_category({2000}), "0_0")
        self.assertEqual(app.nyaa_category(set()), "0_0")


class FeedXmlTest(unittest.TestCase):
    def test_item_xml_escapes(self):
        item = {
            "id": "42", "title": "A & B <Test>", "nyaa_cat": "1_2",
            "size": 100, "timestamp": 1700000000, "seeders": 3,
            "leechers": 1, "downloads": 9,
            "download_url": "https://nyaa.si/download/42.torrent",
            "magnet": "magnet:?xt=urn:btih:abc&dn=x",
            "infohash": "abc",
        }
        xml = app.feed_xml([item], 0, 200)
        self.assertIn("A &amp; B &lt;Test&gt;", xml)
        self.assertIn('offset="0" total="200"', xml)
        self.assertIn('name="peers" value="4"', xml)
        self.assertIn('name="category" value="5070"', xml)
        self.assertNotIn('name="category" value="2000"', xml)

    def test_item_xml_extra_cats(self):
        item = {
            "id": "42", "title": "T", "nyaa_cat": "1_2",
            "size": 100, "timestamp": 1700000000, "seeders": 3,
            "leechers": 1, "downloads": 9,
            "download_url": "https://nyaa.si/download/42.torrent",
            "magnet": "", "infohash": "",
        }
        xml = app.feed_xml([item], 0, 200, extra_cats=[2000])
        self.assertIn('name="category" value="2000"', xml)


if __name__ == "__main__":
    unittest.main()
