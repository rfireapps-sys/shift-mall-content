import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import new_product as np_


def page(*jsonld, meta="", title=""):
    scripts = "".join('<script type="application/ld+json">%s</script>' % json.dumps(j, ensure_ascii=False)
                      for j in jsonld)
    return "<html><head><title>%s</title>%s%s</head><body></body></html>" % (title, meta, scripts)


class ExtractTest(unittest.TestCase):
    def test_jsonld_product_with_offer(self):
        info = np_.extract_from_page(page({
            "@context": "https://schema.org", "@type": "Product", "name": "ワイヤレスイヤホン",
            "image": "https://shop.example/a.jpg", "description": "説明",
            "offers": {"@type": "Offer", "price": "2480", "priceCurrency": "JPY"}}))
        self.assertEqual(info["name"], "ワイヤレスイヤホン")
        self.assertEqual(info["price"], 2480)
        self.assertEqual(info["currency"], "JPY")
        # 画像はページから取らない
        self.assertIsNone(info["imageUrl"])

    def test_graph_and_aggregate_offer_takes_lowest(self):
        info = np_.extract_from_page(page({"@context": "https://schema.org", "@graph": [
            {"@type": "WebPage", "name": "ページ"},
            {"@type": ["Product"], "name": "マグカップ",
             "offers": [{"@type": "AggregateOffer", "lowPrice": 1200, "highPrice": 1800, "priceCurrency": "JPY"},
                        {"@type": "Offer", "price": "1,500", "priceCurrency": "JPY"}]}]}))
        self.assertEqual(info["name"], "マグカップ")
        self.assertEqual(info["price"], 1200)

    def test_broken_jsonld_is_skipped(self):
        html = ('<script type="application/ld+json">{ broken</script>'
                + page({"@type": "Product", "name": "ペン", "offers": {"price": 300, "priceCurrency": "JPY"}}))
        self.assertEqual(np_.extract_from_page(html)["name"], "ペン")

    def test_falls_back_to_open_graph(self):
        meta = ('<meta property="og:title" content="トートバッグ">'
                '<meta property="product:price:amount" content="3,980">'
                '<meta property="product:price:currency" content="JPY">')
        info = np_.extract_from_page(page(meta=meta, title="ショップ名"))
        self.assertEqual(info["name"], "トートバッグ")
        self.assertEqual(info["price"], 3980)

    def test_nothing_found(self):
        info = np_.extract_from_page("<html><head><title> 何かのページ </title></head></html>")
        self.assertEqual(info["name"], "何かのページ")
        self.assertIsNone(info["price"])

    def test_zero_and_nan_prices_are_ignored(self):
        info = np_.extract_from_page(page({"@type": "Product", "name": "x",
                                           "offers": [{"price": 0}, {"price": "NaN"}]}))
        self.assertIsNone(info["price"])


    def test_two_products_are_not_mixed(self):
        info = np_.extract_from_page(page(
            {"@type": "Product", "name": "本体"},
            {"@type": "Product", "name": "付属品", "offers": {"price": 500, "priceCurrency": "JPY"}}))
        self.assertTrue(info["ambiguous"])
        self.assertIsNone(info["name"])
        self.assertIsNone(info["price"])

    def test_recommendation_list_is_ignored(self):
        info = np_.extract_from_page(page(
            {"@type": "ItemList", "itemListElement": [
                {"@type": "Product", "name": "おすすめ", "offers": {"price": 100, "priceCurrency": "JPY"}}]},
            {"@type": "Product", "name": "本体", "offers": {"price": 5000, "priceCurrency": "JPY"}}))
        self.assertEqual((info["name"], info["price"]), ("本体", 5000))

    def test_same_product_written_twice_is_merged(self):
        info = np_.extract_from_page(page(
            {"@type": "Product", "name": "ペン"},
            {"@type": "Product", "name": "ペン", "offers": {"price": 300, "priceCurrency": "JPY"}}))
        self.assertFalse(info["ambiguous"])
        self.assertEqual((info["name"], info["price"]), ("ペン", 300))

    def test_entities_in_jsonld_name(self):
        self.assertEqual(np_.extract_from_page(page({"@type": "Product", "name": "A &amp; B"}))["name"], "A & B")


class FetchTest(unittest.TestCase):
    def test_charset_from_meta(self):
        for charset, codec in (("EUC-JP", "euc_jp"), ("Shift_JIS", "cp932")):
            body = ('<meta charset="%s"><title>ドライヤー①</title>' % charset if codec == "cp932"
                    else '<meta http-equiv="Content-Type" content="text/html; charset=%s">'
                         '<title>ドライヤー</title>' % charset).encode(codec)
            self.assertIn("ドライヤー", np_.decode_page(body, None), charset)

    def test_header_charset_wins(self):
        self.assertEqual(np_.decode_page("あ".encode("euc_jp"), "euc-jp"), "あ")

    def test_garbled_name_is_rejected(self):
        text = np_.decode_page("<title>ドライヤー</title>".encode("euc_jp"), None)
        info = np_.extract_from_page(text)
        info.update(price=100, currency="JPY")
        with self.assertRaises(ValueError):
            np_.build_product(info, "p001", "c", "e")

    def fake_fetch(self, body):
        res = mock.MagicMock()
        res.__enter__.return_value = res
        res.read.return_value = body
        res.headers.get_content_charset.return_value = None
        with mock.patch.object(np_.urllib.request, "build_opener") as build:
            build.return_value.open.return_value = res
            text = np_.fetch_html("https://shift-mall.com/a", ["shift-mall.com"])
        self.assertIsInstance(build.call_args[0][0], np_._CheckedRedirect)
        return text

    def test_fetch_uses_redirect_check_and_decodes(self):
        self.assertIn("ペン", self.fake_fetch('<meta charset="euc-jp"><title>ペン</title>'.encode("euc_jp")))

    def test_fetch_rejects_too_large_page(self):
        with self.assertRaises(ValueError):
            self.fake_fetch(b"x" * (np_.MAX_BYTES + 1))

    def test_redirect_is_checked(self):
        handler = np_._CheckedRedirect(["shift-mall.com"])
        req = np_.urllib.request.Request("https://shift-mall.com/a")
        ok = handler.redirect_request(req, None, 302, "Found", {}, "https://shift-mall.com/b")
        self.assertEqual(ok.full_url, "https://shift-mall.com/b")
        for url in ("https://example.com/b", "http://shift-mall.com/b"):
            with self.assertRaises(ValueError):
                handler.redirect_request(req, None, 302, "Found", {}, url)


class PriceTest(unittest.TestCase):
    def test_round_up(self):
        cases = {2500: 3000, 2400: 3000, 3000: 3000, 12800: 13000, 1000: 1000, 1001: 2000,
                 350: 400, 300: 300, 999: 1000, 1: 100, 98000: 98000}
        for real, shop in cases.items():
            self.assertEqual(np_.round_up_price(real), shop, real)


class BuildTest(unittest.TestCase):
    def info(self, **over):
        d = {"name": "ペン", "price": 2480, "currency": "JPY", "imageUrl": None,
             "externalUrl": "https://shift-mall.com/p"}
        d.update(over)
        return d

    def test_build(self):
        p = np_.build_product(self.info(), "p022", "文房具", "🖊️")
        self.assertEqual(p, {"id": "p022", "name": "ペン", "category": "文房具", "price": 3000,
                             "emoji": "🖊️", "externalUrl": "https://shift-mall.com/p"})
        self.assertNotIn("originalPrice", p)
        self.assertNotIn("badge", p)

    def test_missing_name_or_price(self):
        with self.assertRaises(ValueError):
            np_.build_product(self.info(name=None), "p022", "c", "e")
        with self.assertRaises(ValueError):
            np_.build_product(self.info(price=None), "p022", "c", "e")

    def test_non_jpy_is_rejected(self):
        with self.assertRaises(ValueError):
            np_.build_product(self.info(currency="usd"), "p022", "c", "e")

    def test_missing_currency_is_rejected(self):
        with self.assertRaises(ValueError):
            np_.build_product(self.info(currency=None), "p022", "c", "e")

    def test_next_id(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(np_.next_product_id(d), "p001")
            for name in ("p001.json", "p021.json", "x.json", "p9a.json"):
                (Path(d) / name).write_text("{}", encoding="utf-8")
            self.assertEqual(np_.next_product_id(d), "p022")


class MainTest(unittest.TestCase):
    URL = "https://shift-mall.com/item"

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        (self.root / "products").mkdir()
        (self.root / "allowed_hosts.txt").write_text("shift-mall.com\n", encoding="utf-8")
        patch = mock.patch.object(np_, "ROOT", self.root)
        patch.start()
        self.addCleanup(patch.stop)

    def run_main(self, html_or_error, *extra):
        kw = ({"side_effect": html_or_error} if isinstance(html_or_error, Exception)
              else {"return_value": html_or_error})
        err = io.StringIO()
        with mock.patch.object(np_, "fetch_html", **kw), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = np_.main([self.URL, "--category", "c", "--emoji", "e", *extra])
        return code, err.getvalue()

    def read(self, pid="p001"):
        return json.loads((self.root / "products" / (pid + ".json")).read_text(encoding="utf-8"))

    GOOD = page({"@type": "Product", "name": "ペン", "offers": {"price": 2480, "priceCurrency": "JPY"}})

    def test_writes_file(self):
        self.assertEqual(self.run_main(self.GOOD)[0], 0)
        self.assertEqual(self.read(), {"id": "p001", "name": "ペン", "category": "c", "price": 3000,
                                       "emoji": "e", "externalUrl": self.URL})

    def test_does_not_overwrite(self):
        out = self.root / "products" / "p001.json"
        out.write_text("{}", encoding="utf-8")
        self.assertEqual(self.run_main(self.GOOD, "--id", "p001")[0], 1)
        self.assertEqual(out.read_text(encoding="utf-8"), "{}")

    def test_hand_given_values_win(self):
        self.assertEqual(self.run_main(self.GOOD, "--name", "万年筆", "--price", "9800")[0], 0)
        self.assertEqual((self.read()["name"], self.read()["price"]), ("万年筆", 10000))

    def test_fetch_failure_can_be_filled_by_hand(self):
        code, err = self.run_main(OSError("timeout"), "--name", "ペン", "--price", "300")
        self.assertEqual(code, 0)
        self.assertIn("手で渡せます", err)

    def test_ambiguous_page_needs_both(self):
        two = page({"@type": "Product", "name": "a"}, {"@type": "Product", "name": "b"})
        self.assertEqual(self.run_main(two, "--price", "300")[0], 1)
        self.assertEqual(list((self.root / "products").iterdir()), [])
        self.assertEqual(self.run_main(two, "--name", "a", "--price", "300")[0], 0)

    def test_bad_price_argument(self):
        for v in ("inf", "1e400", "nan", "0", "-5"):
            code, err = self.run_main(self.GOOD, "--price=" + v)
            self.assertEqual(code, 1, v)
            self.assertIn("--price は", err, v)
        self.assertEqual(list((self.root / "products").iterdir()), [])

    def test_disallowed_host_stops_before_fetch(self):
        with mock.patch.object(np_, "fetch_html") as fetch, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(np_.main(["https://example.com/item", "--category", "c", "--emoji", "e",
                                       "--dry-run"]), 1)
        fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
