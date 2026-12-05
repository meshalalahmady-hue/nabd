"""اختبارات وحدة لنبض v2. التشغيل: python3 -m unittest discover tests"""
import json, os, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE)); sys.path.insert(0, HERE)
import server as n
from fixture_fetch import fixture_fetch, fixture_api


def run(url, **kw):
    return n.summarize(n.scan(url, fetcher=fixture_fetch, api=fixture_api), use_ai=False, save_pulse=False, **kw)


class TestURL(unittest.TestCase):
    def test_keeps_salla_store_path(self):
        self.assertEqual(n.normalize_url("salla.sa/MaysAbaya.sa"), "https://salla.sa/MaysAbaya.sa")
        self.assertEqual(n.normalize_url("https://salla.sa/sara1.roaster/some-product/p123?x=1"), "https://salla.sa/sara1.roaster")

    def test_locale_and_product_links(self):
        self.assertEqual(n.normalize_url("https://mothhelah-store.com/ar/"), "https://mothhelah-store.com/ar")
        self.assertEqual(n.normalize_url("https://x.zid.store/products/abc"), "https://x.zid.store/")

    def test_rejects_internal_and_bare_salla(self):
        for bad in ("http://127.0.0.1/", "localhost", "http://192.168.1.5", "salla.sa", ""):
            with self.assertRaises(ValueError):
                n.normalize_url(bad)


class TestConfig(unittest.TestCase):
    def test_salla_payments_and_whatsapp(self):
        h, _ = fixture_fetch("https://salla.sa/sara1.roaster")
        c = n.platform_config(h, "salla")
        self.assertTrue({"tabby", "tamara"} <= c["payments"])
        self.assertTrue(c["whatsapp"])
        self.assertEqual(c["trust"].get("cr"), "7051392046")

    def test_salla_no_bnpl(self):
        h, _ = fixture_fetch("https://salla.sa/sky.roastery")
        self.assertFalse(n.BNPL & n.platform_config(h, "salla")["payments"])

    def test_zid_widgets(self):
        h, _ = fixture_fetch("https://sklxam.zid.store/")
        self.assertEqual(n.platform_config(h, "zid")["payments"], {"tabby", "tamara"})

    def test_whatsapp_share_link_is_not_contact(self):
        p = n.parse('<a href="https://api.whatsapp.com/send?text=hello">شارك</a>')
        self.assertFalse(n.extract_signals("<html></html>", p, "https://a.com/", "unknown")["whatsapp"])
        p = n.parse('<a href="https://wa.me/966500000000">تواصل</a>')
        self.assertTrue(n.extract_signals("<html></html>", p, "https://a.com/", "unknown")["whatsapp"])


class TestStatus(unittest.TestCase):
    def test_delivery_time_formats(self):
        for t in ("التوصيل من 2 إلى 4 أيام عمل", "مدة الشحن: 48 ساعة", "يصلك خلال 3 أيام", "الشحن 3-5 أيام", "توصيل نفس اليوم"):
            p = n.parse("<p>" + t + "</p>")
            self.assertTrue(n.extract_signals("<html></html>", p, "https://a.com/", "unknown")["delivery_time_text"], t)
        for t in ("خصم 20% على 3 منتجات", "اتركها ترتاح 7 إلى 14 أيام بعد التحميص"):
            p = n.parse("<p>" + t + "</p>")
            self.assertFalse(n.extract_signals("<html></html>", p, "https://a.com/", "unknown")["delivery_time_text"], t)
        p = n.parse("<p>خصم 20% على 3 منتجات</p>")
        self.assertFalse(n.extract_signals("<html></html>", p, "https://a.com/", "unknown")["delivery_time_text"])

    def test_parked(self):
        st = n.detect_status("https://x.com/", "https://x.com/", '<script>window._trfd.push({"ap":"parking"})</script>', "")
        self.assertEqual(st["kind"], "parked")

    def test_parked_lander_redirect(self):
        st = n.detect_status("https://x.com/", "https://x.com/", '<script>window.onload=function(){window.location.href="/lander"}</script>', "")
        self.assertEqual(st["kind"], "parked")

    def test_geo(self):
        st = n.detect_status("https://arabianoud.com/", "https://us.arabianoud.com/en", "x" * 5000, "متجر")
        self.assertEqual(st["kind"], "geo")

    def test_closed_store_gives_no_findings(self):
        s = run("https://salla.sa/qamra.sa")
        self.assertEqual(s["status"]["kind"], "closed")
        self.assertEqual(s["findings"], [])


class TestAnalysis(unittest.TestCase):
    def test_sector(self):
        self.assertEqual(run("https://salla.sa/MaysAbaya.sa")["sector"]["key"], "abaya")
        self.assertEqual(run("https://sklxam.zid.store/")["sector"]["key"], "electronics")

    def test_sector_dates_sweets_beauty(self):
        d = n.detect_sector
        self.assertEqual(d("MARIVA", "متجر متخصص في تقديم المعمول الفاخر والتمور المحشوة", "")["key"], "sweets_dates")
        self.assertEqual(d("الأمان للتمور", "متجر متخصص في تجارة التمور", "العودة للرئيسية " * 8)["key"], "sweets_dates")
        self.assertEqual(d("كاندي زون", "حلويات مستوردة", "")["key"], "sweets_dates")
        self.assertEqual(d("متجر زورا", "تسوقي مكياج وعطور ومنتجات العناية بالبشرة", "عطور " * 100)["key"], "beauty")
        self.assertEqual(d("طفلي الصغير", "ملابس وألعاب أطفال", "")["key"], "kids")
        self.assertEqual(d("x", "y", "ابن العودة مختصة")["key"], "general")

    def test_not_seen_never_high_and_every_rule_has_fix(self):
        for u in ("https://salla.sa/al-ahoud-l", "https://skateingstore.zid.store/", "https://salla.sa/sky.roastery"):
            for f in run(u)["findings"]:
                self.assertFalse(f["confidence"] == "not_seen" and f["impact"] == "high", f["id"])
                self.assertTrue(f["fix"], f["id"])

    def test_out_of_stock_detected(self):
        ids = [f["id"] for f in run("https://salla.sa/sky.roastery")["findings"]]
        self.assertIn("out_of_stock", ids)

    def test_whatsapp_hidden_when_rendered(self):
        r = n.scan("https://salla.sa/alaman-lltmwr", fetcher=fixture_fetch, api=fixture_api, renderer=fixture_fetch)
        ids = [f["id"] for f in n.summarize(r, use_ai=False, save_pulse=False)["findings"]]
        self.assertIn("whatsapp_hidden", ids)
        raw = [f["id"] for f in run("https://salla.sa/alaman-lltmwr")["findings"]]
        self.assertNotIn("whatsapp_hidden", raw)  # بلا متصفح لا نجزم

    def test_zid_trust_hidden(self):
        ids = [f["id"] for f in run("https://sklxam.zid.store/")["findings"]]
        self.assertIn("trust_hidden", ids)

    def test_score_range(self):
        s = run("https://salla.sa/al-ahoud-l")["score"]["value"]
        self.assertTrue(0 <= s <= 100)


class TestAI(unittest.TestCase):
    def test_quotes_must_exist_in_page(self):
        r = n.scan("https://salla.sa/am.line.abaya", fetcher=fixture_fetch, api=fixture_api)
        real = n._norm(r["texts"][0])[100:160]
        fake = {"stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps({"findings": [
            {"title": "حقيقي", "detail": "د", "quote": real, "impact": "high", "fix": "ف"},
            {"title": "مختلق", "detail": "د", "quote": "هذا النص غير موجود في المتجر إطلاقًا", "impact": "low", "fix": "ف"}]},
            ensure_ascii=False)}]}
        s = n.summarize(r, ai_poster=lambda body: fake, save_pulse=False)
        ai = [f for f in s["findings"] if f["source"] == "ai"]
        self.assertEqual([f["title"] for f in ai], ["حقيقي"])
        self.assertEqual(ai[0]["impact"], "medium")  # الذكاء الاصطناعي لا يعطي أثرًا عاليًا

    def test_request_shape(self):
        seen = {}
        def poster(body):
            seen.update(body)
            return {"stop_reason": "refusal", "content": []}
        n.ai_findings(["نص"], [], {"label": "عام"}, poster=poster)
        self.assertEqual(seen["model"], "claude-opus-5-5")
        self.assertEqual(seen["output_config"]["format"]["type"], "json_schema")
        self.assertNotIn("thinking", seen)

    def test_no_key_no_call(self):
        os.environ.pop("ANTHROPIC_API_KEY", None)
        self.assertIsNone(n.ai_findings(["x"], [], {"label": "عام"}))


class TestPulseCompare(unittest.TestCase):
    def test_pulse_diff(self):
        n._DATA = tempfile.mkdtemp()
        sig = {"bnpl_enabled": [], "trust": [], "pixels": [], "whatsapp": False, "ratings": False, "free_shipping": False}
        self.assertTrue(n.pulse("https://a.sa/x", sig, [], {"value": 50})["first"])
        sig2 = dict(sig, bnpl_enabled=["tamara"], whatsapp=True)
        p = n.pulse("https://a.sa/x", sig2, [], {"value": 70})
        texts = " ".join(c["text"] for c in p["changes"])
        self.assertIn("تمارا", texts); self.assertIn("واتساب", texts)
        self.assertEqual(p["score_before"], 50)

    def test_compare_gaps(self):
        sc = lambda u: n.scan(u, fetcher=fixture_fetch, api=fixture_api)
        c = n.compare(["https://salla.sa/al-ahoud-l", "https://salla.sa/am.line.abaya", "https://salla.sa/tarhaa__"], scanner=sc)
        self.assertEqual(len(c["rows"]), 3)
        self.assertTrue(any("تقسيط" in g for g in c["gaps"]))

    def test_compare_needs_two(self):
        with self.assertRaises(ValueError):
            n.compare(["https://salla.sa/x"])


if __name__ == "__main__":
    unittest.main()
