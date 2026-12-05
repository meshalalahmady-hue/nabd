"""نبض v2: يقرأ الصفحات العامة لمتجر زد أو سلة ويعطي ملاحظات بدليل. مكتبة بايثون القياسية فقط."""
import hashlib
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from html.parser import HTMLParser

VERSION = "2.0"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36 Nabd/2.0"
MAX_BYTES = 2_500_000
_HERE = os.path.dirname(os.path.abspath(__file__))


# ───────────────────────── قراءة الصفحة ─────────────────────────

class _Page(HTMLParser):
    """يجمع النص الظاهر والروابط والصور وJSON-LD والسكربتات."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text, self.links, self.imgs, self.scripts = [], [], [], []
        self.jsonld, self.meta, self.title = [], {}, ""
        self._skip = 0
        self._in_title = False
        self._in_ld = False
        self._ld_buf = []
        self.lang = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "html":
            self.lang = a.get("lang", "") or ""
        elif tag == "title":
            self._in_title = True
        elif tag == "meta":
            k = a.get("name") or a.get("property")
            if k:
                self.meta[k.lower()] = a.get("content", "") or ""
        elif tag == "a" and a.get("href"):
            self.links.append(a["href"])
        elif tag == "img":
            self.imgs.append((a.get("src") or a.get("data-src") or "", a.get("alt", "") or ""))
        elif tag == "script":
            if a.get("type") == "application/ld+json":
                self._in_ld = True
                self._ld_buf = []
            elif a.get("src"):
                self.scripts.append(a["src"])
            self._skip += 1
        elif tag in ("style", "noscript", "template"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "script":
            if self._in_ld:
                self._in_ld = False
                try:
                    self.jsonld.append(json.loads("".join(self._ld_buf).strip()))
                except ValueError:
                    pass
            self._skip = max(0, self._skip - 1)
        elif tag in ("style", "noscript", "template"):
            self._skip = max(0, self._skip - 1)

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        if self._in_ld:
            self._ld_buf.append(data)
            return
        if self._skip:
            if data.strip():
                self.scripts.append("inline:" + data[:6000])
            return
        t = data.strip()
        if t:
            self.text.append(t)


def parse(html):
    p = _Page()
    p.feed(html)
    return p


# ───────────────────────── الجلب والأمان ─────────────────────────

def _check_public(url):
    """يرفض أي عنوان يحل إلى شبكة داخلية، ويُستدعى لكل رابط وكل تحويل."""
    import ipaddress
    import socket
    host = urllib.parse.urlparse(url).hostname or ""
    for info in socket.getaddrinfo(host, None):
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise ValueError("عناوين الشبكة الداخلية غير مسموحة")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not re.match(r"^https?://", newurl, re.I):
            raise ValueError("تحويل غير مسموح")
        _check_public(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _safe_url(u):
    p = urllib.parse.urlsplit(u)
    host = p.netloc if p.netloc.isascii() else p.netloc.encode("idna").decode("ascii")
    path = urllib.parse.quote(p.path, safe="/%:@!$&'()*+,;=-._~")
    query = urllib.parse.quote(p.query, safe="=&%+-._~")
    return urllib.parse.urlunsplit((p.scheme, host, path, query, ""))


def fetch(url, timeout=12):
    url = _safe_url(url)
    _check_public(url)
    opener = urllib.request.build_opener(_SafeRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ar-SA,ar;q=0.9,en;q=0.6",
                                               "Accept": "text/html,application/xhtml+xml"})
    with opener.open(req, timeout=timeout) as r:
        raw = r.read(MAX_BYTES)
        ctype = r.headers.get_content_charset() or "utf-8"
        return raw.decode(ctype, errors="replace"), r.geturl()


def fetch_api(url, headers, timeout=12):
    """طلب JSON لواجهة متجر سلة العامة (نفس ما يطلبه متصفح الزائر)."""
    if not url.startswith("https://api.salla.dev/store/v1/"):
        raise ValueError("عنوان غير مسموح")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(MAX_BYTES))


def _strip_tags(h):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h or "")).strip()


def salla_catalog(html, api=fetch_api, n=30):
    """عينة من منتجات متجر سلة: التوفر والوصف والتقييمات. تعيد None إن تعذّر."""
    m = re.search(r'"store"\s*:\s*\{\s*"id"\s*:\s*(\d{4,})', html) or re.search(r"store:\$R\[\d+\]=\{id:(\d{4,})", html)
    if not m:
        return None
    try:
        data = api(f"https://api.salla.dev/store/v1/products?per_page={n}", {"Store-Identifier": m.group(1)})
    except Exception:
        return None
    items = [p for p in (data.get("data") or []) if isinstance(p, dict)]
    if not items:
        return {"n": 0, "urls": []}
    out = [p for p in items if p.get("is_available") is False or p.get("status") == "out" or p.get("is_out_of_stock")]
    def rated(p):
        r = p.get("rating")
        return isinstance(r, dict) and (r.get("count") or r.get("total") or r.get("stars"))
    avail = [p for p in items if p not in out and p.get("url")]
    return {"n": len(items), "out": len(out),
            "empty_desc": sum(1 for p in items if len(_strip_tags(p.get("description"))) < 30),
            "rated": sum(1 for p in items if rated(p)),
            "on_sale": sum(1 for p in items if p.get("is_on_sale")),
            "urls": [p["url"] for p in avail[:5]] + [p["url"] for p in out[:1] if p.get("url")],
            "more": bool((data.get("cursor") or {}).get("next"))}


def render_fetch(url, timeout=60):
    """متصفح حقيقي اختياري (NABD_RENDER=1): يحتاج node وplaywright على الخادم."""
    _check_public(_safe_url(url))
    out = subprocess.run(["node", os.path.join(_HERE, "render.js"), _safe_url(url)],
                         capture_output=True, timeout=timeout, text=True)
    if out.returncode != 0:
        raise RuntimeError("تعذّر فتح الصفحة في المتصفح")
    data = json.loads(out.stdout)
    return data["html"], data["final"]


def normalize_url(u):
    """يحافظ على مسار المتجر (salla.sa/اسم-المتجر أو /ar) ويحذف الاستعلام."""
    u = (u or "").strip()
    if not u:
        raise ValueError("الرابط فارغ")
    if len(u) > 500:
        raise ValueError("الرابط طويل جدًا")
    if not re.match(r"^https?://", u, re.I):
        u = "https://" + u
    pu = urllib.parse.urlparse(u)
    if not pu.hostname or "." not in pu.hostname:
        raise ValueError("الرابط غير صحيح")
    host = pu.hostname.lower()
    if re.match(r"^(localhost|127\.|10\.|192\.168\.|169\.254\.|172\.(1[6-9]|2\d|3[01])\.|0\.)", host) or host.endswith(".local"):
        raise ValueError("عناوين الشبكة الداخلية غير مسموحة")
    path = pu.path.rstrip("/")
    if host in ("salla.sa", "www.salla.sa"):
        seg = [s for s in path.split("/") if s]
        if not seg:
            raise ValueError("أرسل رابط المتجر نفسه، مثل salla.sa/اسم-المتجر")
        path = "/" + seg[0]
    elif re.search(r"/(products?|p\d+)(/|$)", path) or re.search(r"/p\d+$", path):
        path = ""  # رابط منتج: نبدأ من الرئيسية
    else:
        seg = [s for s in path.split("/") if s]
        path = "/" + seg[0] if seg and re.fullmatch(r"[a-z]{2}(-[a-z]{2})?", seg[0], re.I) else ""
    port = f":{pu.port}" if pu.port else ""
    return f"{pu.scheme.lower()}://{host}{port}{path}" + ("" if path else "/")


def store_root(url):
    """جذر المتجر لبناء روابط مثل خريطة الموقع وتمييز روابطه."""
    pu = urllib.parse.urlparse(url)
    seg = [s for s in pu.path.split("/") if s]
    host = pu.hostname or ""
    if host.endswith("salla.sa") and seg:
        return f"{pu.scheme}://{pu.netloc}/{seg[0]}"
    if seg and re.fullmatch(r"[a-z]{2}(-[a-z]{2})?", seg[0], re.I):
        return f"{pu.scheme}://{pu.netloc}/{seg[0]}"
    return f"{pu.scheme}://{pu.netloc}"


# ───────────────────────── المنصة وحالة المتجر ─────────────────────────

def detect_platform(html, page):
    h = html[:400000].lower()
    blob = " ".join(page.scripts[:200]).lower() + " " + h
    if "cdn.salla.sa" in blob or "salla.network" in blob or "salla-" in h or "window.salla" in blob:
        return "salla"
    if "zid.store" in blob or "zid-cdn" in blob or "cdn.zid" in blob or "zidapi" in blob:
        return "zid"
    return "unknown"


def _bare(host):
    return (host or "").lower().removeprefix("www.")


def detect_status(input_url, final_url, html, text):
    """parked | closed | geo | moved | ok"""
    h = html[:200000]
    if len(html) < 60000 and re.search(r"_trfd|parkingcrew|sedoparking|bodis\.com|domain (?:is|may be) for sale|"
                                        r"wsimg\.com/parking|\"ap\"\s*:\s*\"parking\"|ap:\s*\"parking\"|location\.href\s*=\s*[\"']/lander", h, re.I):
        return {"kind": "parked", "note": "الدومين معروض للبيع أو موقوف عند شركة الدومينات، ولا يوجد متجر عليه."}
    if re.search(r"المتجر مغلق|قيد الصيانة|المتجر غير متاح|المتجر غير موجود|store is (?:closed|unavailable)|under maintenance",
                 text[:3000], re.I):
        return {"kind": "closed", "note": "المتجر يعرض رسالة إغلاق أو صيانة الآن، فلا نستطيع تقييمه."}
    a, b = urllib.parse.urlparse(input_url), urllib.parse.urlparse(final_url)
    if _bare(a.hostname) != _bare(b.hostname):
        first = _bare(b.hostname).split(".")[0]
        if re.fullmatch(r"[a-z]{2}|uae|intl|global|world", first) and _bare(b.hostname).endswith(_bare(a.hostname)):
            return {"kind": "geo", "note": f"المتجر حوّلنا إلى نسخة دولية ({b.hostname}) لأن خادم الفحص خارج السعودية. "
                                           "ما نراه قد يختلف عمّا يراه عميلك في السعودية، خصوصًا وسائل الدفع."}
        return {"kind": "moved", "note": f"الرابط حوّلنا إلى {b.hostname}، وحللنا الصفحة التي وصلنا لها."}
    if re.search(r"/(en|en-us|us|intl)(/|$)", b.path, re.I) and not re.search(r"/(en|en-us|us|intl)(/|$)", a.path, re.I):
        return {"kind": "geo", "note": "المتجر حوّلنا إلى النسخة الإنجليزية/الدولية، وقد تختلف عن نسخة العميل السعودي."}
    return {"kind": "ok", "note": ""}


# ───────────────────────── إعدادات المنصة المضمنة ─────────────────────────

_SALLA_PAY = {"tabby_installment": "tabby", "tamara_installment": "tamara", "mispay_installment": "mispay",
              "madfu_installment": "madfu", "emkan_installment": "emkan", "apple_pay": "applepay", "mada": "mada",
              "stc_pay": "stcpay", "cod": "cod", "bank": "bank", "credit_card": "card"}
BNPL = {"tabby", "tamara", "mispay", "madfu", "emkan"}


def platform_config(html, platform):
    """يقرأ إعدادات المتجر التي تضمّنها سلة وزد في الصفحة: أدق من البحث عن كلمات."""
    cfg = {"found": False, "payments": set(), "whatsapp": False, "trust": {}, "gtm": False, "ratings_enabled": False}
    if platform == "salla":
        m = re.search(r"""payments["']?\s*:\s*(?:\$R\[\d+\]=)?\[([^\]]*)\]""", html)
        if m:
            cfg["found"] = True
            for item in re.findall(r"""["']([a-z_]+)["']""", m.group(1)):
                if item in _SALLA_PAY:
                    cfg["payments"].add(_SALLA_PAY[item])
        if re.search(r"""whatsapp["']?\s*:\s*["']\+?\d[\d\s]{6,}""", html):
            cfg["whatsapp"] = True
        for key, name in (("commercial_number", "cr"), ("freelance_number", "freelance")):
            mm = re.search(key + r"""["']?\s*:\s*["']([A-Za-z0-9\-]{5,})["']""", html)
            if mm:
                cfg["trust"][name] = mm.group(1)
        mm = re.search(r"""certificate["']?\s*:\s*(?:\$R\[\d+\]=)?\{\s*["']?id["']?\s*:\s*["'](\d+)""", html)
        if mm:
            cfg["trust"]["certificate"] = mm.group(1)
        mm = re.search(r"""tax["']?\s*:\s*(?:\$R\[\d+\]=)?\{\s*["']?number["']?\s*:\s*["'](\d{15})""", html)
        if mm:
            cfg["trust"]["vat"] = mm.group(1)
        if re.search(r"""rating_enabled["']?\s*:\s*(?:true|!0)""", html):
            cfg["ratings_enabled"] = True
        if re.search(r"""gtm["']?\s*:\s*(?:\$R\[\d+\]=)?\[\s*["']GTM-""", html):
            cfg["gtm"] = True
    elif platform == "zid":
        if re.search(r'"(?:is_)?\w+_widget_enabled"\s*:', html):
            cfg["found"] = True
        for name in ("tabby", "tamara", "mispay", "madfu"):
            if re.search(r'"(?:is_)?' + name + r'(?:_cart|_product)?_widget_enabled"\s*:\s*true', html):
                cfg["payments"].add(name)
        mm = re.search(r'"commercial_registration_number"\s*:\s*"(\d{6,})"', html)
        if mm:
            cfg["trust"]["cr"] = mm.group(1)
        mm = re.search(r'"tax_number"\s*:\s*"(\d{15})"', html)
        if mm:
            cfg["trust"]["vat"] = mm.group(1)
    return cfg


# ───────────────────────── الإشارات الظاهرة ─────────────────────────

PAYMENTS = {
    "tabby": r"tabby|تابي",
    "tamara": r"tamara|تمارا",
    "mispay": r"mispay|مس ?باي",
    "madfu": r"madfu|مدفوع",
    "emkan": r"emkan|إمكان",
    "applepay": r"apple[\s_-]?pay|ابل ?باي|آبل ?باي",
    "mada": r"\bmada\b|مدى",
    "stcpay": r"stc[\s_-]?pay",
}

PIXELS = {
    "ga": r"googletagmanager\.com|google-analytics\.com|gtag\(",
    "meta": r"connect\.facebook\.net|fbq\(",
    "snap": r"sc-static\.net|snaptr\(",
    "tiktok": r"analytics\.tiktok\.com|ttq\.",
}

TRUST_TEXT = {
    "cr": r"السجل التجاري|سجل تجاري|رقم السجل",
    "freelance": r"وثيقة العمل الحر|\bFL-\d{6,}",
    "vat": r"الرقم الضريبي|رقم ضريبي|VAT",
    "maroof": r"معروف|maroof",
    "business_center": r"المركز السعودي للأعمال|منصة الأعمال|business\.sa|موثّق|موثق",
}

TRUST_AR = {"cr": "السجل التجاري", "freelance": "وثيقة العمل الحر", "vat": "الرقم الضريبي",
            "certificate": "شهادة توثيق", "maroof": "معروف", "business_center": "توثيق المركز السعودي للأعمال"}

# حدود الكلمة العربية: نمنع «العود» داخل «العودة» و«بن» داخل «ابن»
_B, _E = r"(?<![\u0600-\u06FF])(?:ال|لل|ب|و)?", r"(?![\u0600-\u06FF])"
SECTORS = {
    "coffee": ("قهوة", r"قهوة|القهوة|محمصة|محاصيل|تحميص|[اإ]سبريسو|كابتشينو|" + _B + r"بن" + _E + r"|coffee|roast|espresso"),
    "sweets_dates": ("تمور وحلويات", r"تمور|تمر" + _E + r"|معمول|حلويات|حلوى|شوكولا|كاندي|candy|chocolate|sweets|dates"),
    "abaya": ("عبايات", r"عباي|طرحة|نقاب|abaya"),
    "perfume": ("عطور وبخور", r"عطر|عطور|بخور|دهن عود|" + _B + r"عود" + _E + r"|perfume|\boud\b|parfum"),
    "electronics": ("إلكترونيات وإكسسوارات جوال", r"جوال|ايفون|آيفون|سامسونج|شاحن|كيبل|كفر|سماعة|\bفون\b|phone|iphone|charger"),
    "kids": ("أزياء وألعاب أطفال", r"أطفال|اطفال|مواليد|رضع|\bkids\b|\bbaby\b"),
    "shoes_fashion": ("أحذية وأزياء", r"حذاء|أحذية|احذية|سكيت|skate|سنيكرز|sneaker|shoes|فستان|فساتين|ملابس|تيشيرت"),
    "beauty": ("تجميل وعناية", r"مكياج|ميك ?اب|عناية بالبشرة|بالبشرة|سيروم|كريم|skincare|makeup"),
}


def detect_sector(title, desc, text):
    head = (title + " " + desc).lower()
    body = text[:20000].lower()
    scores = {}
    for k, (_, rx) in SECTORS.items():
        scores[k] = 6 * min(len(re.findall(rx, head, re.I)), 3) + min(len(re.findall(rx, body, re.I)), 5)
    best = max(scores, key=scores.get)
    if scores[best] < 3:
        return {"key": "general", "label": "عام", "sure": False}
    second = sorted(scores.values())[-2]
    return {"key": best, "label": SECTORS[best][0], "sure": scores[best] >= 2 * max(second, 1)}


def _flatten_ld(items):
    out, stack = [], list(items)
    while stack:
        x = stack.pop()
        if isinstance(x, list):
            stack.extend(x)
        elif isinstance(x, dict):
            out.append(x)
            for k in ("@graph", "itemListElement", "mainEntity"):
                if k in x:
                    stack.append(x[k])
            if isinstance(x.get("item"), (dict, list)):
                stack.append(x["item"])
    return out


def _type_of(d):
    t = d.get("@type")
    return t if isinstance(t, list) else [t]


def _num(s):
    return int(s.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))


def extract_signals(html, page, base, platform):
    text = " ".join(page.text)
    visible = (text + " " + " ".join(s for s, _ in page.imgs) + " " + " ".join(a for _, a in page.imgs)).lower()
    inline = " ".join(s for s in page.scripts if s.startswith("inline:"))
    cfg = platform_config(html, platform)
    sig = {"title": page.title.strip()[:200],
           "description": (page.meta.get("description") or page.meta.get("og:description") or "").strip()[:400],
           "lang": page.lang}
    sig["visible_payments"] = sorted(k for k, rx in PAYMENTS.items() if re.search(rx, visible, re.I))
    sig["config_found"] = cfg["found"]
    sig["config_payments"] = sorted(cfg["payments"])
    if not cfg["found"]:  # متجر بلا إعدادات مقروءة: نرجع للبحث في كامل الصفحة كما في v1
        sig["config_payments"] = sorted(k for k, rx in PAYMENTS.items() if re.search(rx, html, re.I) and k in BNPL)
    sig["pixels"] = sorted(k for k, rx in PIXELS.items() if re.search(rx, html, re.I))
    if cfg["gtm"] and "ga" not in sig["pixels"]:
        sig["pixels"] = sorted(sig["pixels"] + ["ga"])

    ld = _flatten_ld(page.jsonld)
    products = [d for d in ld if "Product" in _type_of(d)]
    sig["ld_products"] = len(products)
    ratings = [d.get("aggregateRating") for d in ld if isinstance(d.get("aggregateRating"), dict)]
    sig["ld_ratings"] = [{"value": r.get("ratingValue"), "count": r.get("reviewCount") or r.get("ratingCount")} for r in ratings[:5]]
    sig["has_org_schema"] = any(("Organization" in _type_of(d) or "Store" in _type_of(d) or "WebSite" in _type_of(d)) for d in ld)
    sig["product_descriptions_empty"] = sum(1 for d in products if not str(d.get("description") or "").strip())

    m = re.search(r"(?:شحن|توصيل)\s+مجاني[^0-9٠-٩]{0,40}?([0-9٠-٩]{2,5})", text)
    sig["free_shipping_threshold"] = _num(m.group(1)) if m else None
    sig["free_shipping_text"] = bool(re.search(r"شحن\s+مجاني|توصيل\s+مجاني|الشحن علينا|free\s+shipping", text, re.I))
    # صيغ مدة التوصيل: «خلال 3 أيام»، «من 2 إلى 4 أيام عمل»، «3-5 أيام»، «مدة الشحن: 48 ساعة»
    _d = r"[0-9٠-٩]+"
    _u = r"(?:ساعة|ساعات|يوم|يومين|أيام|ايام|يوم عمل|أيام عمل)"
    sig["delivery_time_text"] = bool(re.search(
        r"(?:خلال|يصل[^.]{0,20}خلال)\s*" + _d + r"\s*" + _u
        + r"|(?:توصيل|التوصيل|شحن|الشحن|يصل|يوصل|يصلك|يوصلك|التسليم|تسليم)[^.]{0,25}?(?:من\s*)?" + _d + r"\s*(?:-|–|إلى|الى|ل)\s*" + _d + r"\s*" + _u
        + r"|(?:مدة|وقت)\s+(?:التوصيل|الشحن)[^.]{0,30}?" + _d + r"\s*" + _u
        + r"|توصيل\s+(?:في\s+)?(?:نفس\s+اليوم|خلال\s+يوم)", text))
    sig["subscription_text"] = bool(re.search(r"اشتراك\s+(?:شهري|أسبوعي|دوري)|اشترك\s+(?:في|ب)\s*(?:القهوة|الباقة|التوصيل)|subscribe\s*&\s*save", text, re.I))
    sig["reviews_text"] = bool(re.search(r"تقييم|تقييمات|آراء العملاء|اراء العملاء|reviews?", text, re.I))
    sig["rating_number"] = bool(re.search(r"[1-5][.,٫]\d\s*(?:/\s*5|من\s*5|★)|\(\s*\d+\s*(?:تقييم|reviews?)\s*\)", text, re.I))
    sig["ratings_enabled"] = cfg["ratings_enabled"]
    sig["sold_counter_text"] = bool(re.search(r"(تم\s+)?بيع\s+[0-9٠-٩]+|[0-9٠-٩]+\s+مبيع", text))
    sig["newsletter_text"] = bool(re.search(r"النشرة\s+البريدية|اشترك\s+في\s+(?:النشرة|قائمتنا)|newsletter", text, re.I))
    # رابط تواصل فيه رقم، لا زر «شارك عبر واتساب»
    wa_link = any(re.search(r"wa\.me/\+?\d{8,}|whatsapp\.com/send/?\?phone=\+?\d{8,}", l, re.I) for l in page.links)
    wa_app = bool(re.search(r"whatsapp_button|wa\.me/\+?\d{8,}|send\?phone=\+?\d{8,}", inline, re.I))
    sig["whatsapp"] = bool(wa_link or wa_app or cfg["whatsapp"])
    sig["whatsapp_source"] = "link" if wa_link else ("app" if wa_app else ("config" if cfg["whatsapp"] else ""))
    # سلة تعرض بيانات التوثيق في أسفل المتجر تلقائيًا (تحققنا بمتصفح)، وزد لا تعرضها إلا إن فعّلها التاجر
    trust = dict(cfg["trust"]) if platform == "salla" else {}
    sig["trust_registered"] = sorted(cfg["trust"])
    for k, rx in TRUST_TEXT.items():
        if k not in trust and re.search(rx, text, re.I):
            trust[k] = "نص"
    sig["trust"] = trust
    sig["none_text"] = len(re.findall(r"(?<![\w])None(?![\w])", text))
    sig["empty_alt_images"] = sum(1 for src, alt in page.imgs if src and not alt.strip())
    sig["images_total"] = sum(1 for src, _ in page.imgs if src)

    root = store_root(base)
    prods = []
    for l in page.links:
        full = urllib.parse.urljoin(base, l).split("#")[0]
        if not full.startswith(root):
            continue
        if re.search(r"/products?/|/p\d+(?:$|[/?])", full) and full not in prods:
            prods.append(full)
    if len(prods) < 3:  # سلة تبني قائمة المنتجات بجافاسكربت: نلتقط الروابط المضمنة في بياناتها
        for m in re.findall(r"https?:(?:\\?/){2}[^\"'\s<>]+?/p\d{5,}", html):
            full = m.replace("\\/", "/")
            if full.startswith(root) and full not in prods:
                prods.append(full)
    sig["_product_links"] = prods[:30]
    sig["_text"] = text
    return sig


def _sitemap_products(base, fetcher):
    out, seen = [], set()
    root = store_root(base)
    origin = "{0.scheme}://{0.netloc}".format(urllib.parse.urlparse(base))

    def grab(xml):
        return re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml)

    tries = [root + "/sitemap.xml"] + ([origin + "/sitemap_products.xml", origin + "/sitemap.xml"] if origin != root else [root + "/sitemap_products.xml"])
    for sm in tries:
        try:
            xml, _ = fetcher(sm)
        except Exception:
            continue
        if "<loc>" not in xml:
            continue
        locs = grab(xml)
        subs = [l for l in locs if l.endswith(".xml") or ".xml?" in l]
        subs.sort(key=lambda l: "product" not in l.lower())
        for sub in subs[:3]:
            if sub in seen:
                continue
            seen.add(sub)
            try:
                locs += grab(fetcher(sub)[0])
            except Exception:
                pass
        for loc in locs:
            if loc.startswith(root) and re.search(r"/products?/|/p\d+$", loc) and loc not in out:
                out.append(loc)
        if out:
            break
    return out[:30]


def _render_enabled():
    return os.environ.get("NABD_RENDER") == "1"


def scan(url, fetcher=fetch, max_products=3, renderer=None, api=fetch_api):
    base = normalize_url(url)
    renderer = renderer or (render_fetch if _render_enabled() else None)
    rendered = False
    if renderer:
        try:
            html, final = renderer(base)
            rendered = True
        except Exception:
            pass
    if not rendered:
        html, final = fetcher(base)
    page = parse(html)
    platform = detect_platform(html, page)
    home = extract_signals(html, page, final, platform)
    plinks = home.pop("_product_links", [])
    text = home.pop("_text", "")
    status = detect_status(base, final, html, text)
    pages = [("home", final, home)]
    texts = [text]
    catalog = None
    if platform == "salla" and status["kind"] not in ("parked", "closed"):
        catalog = salla_catalog(html, api)
        if catalog and len(plinks) < max_products:
            plinks = plinks + [u for u in catalog["urls"] if u not in plinks]
    if status["kind"] not in ("parked", "closed"):
        if not plinks:
            plinks = _sitemap_products(final, fetcher)
        for pl in plinks[:max_products]:
            try:
                h2, f2 = (renderer or fetcher)(pl) if rendered else fetcher(pl)
                p2 = parse(h2)
                s2 = extract_signals(h2, p2, f2, platform)
                s2.pop("_product_links", None)
                texts.append(s2.pop("_text", ""))
                pages.append(("product", f2, s2))
            except Exception as e:  # صفحة منتج فاشلة لا توقف الفحص
                pages.append(("product_failed", pl, {"error": str(e)[:120]}))
    # صفحة «الشحن والدفع» العامة في زد: نقرأ منها مدة التوصيل إن كُتبت
    ship_page = None
    if platform == "zid" and status["kind"] not in ("parked", "closed"):
        try:
            hs, _ = fetcher(store_root(final) + "/shipping-and-payment")
            ts = " ".join(parse(hs).text)
            ship_page = {"found": "شركة الشحن" in ts or "مزود الشحن" in ts or "رسوم الشحن" in ts,
                         "delivery_time": extract_signals(hs, parse(hs), final, platform)["delivery_time_text"]}
        except Exception:
            pass
    return {"ship_page": ship_page, "input": base, "url": final, "platform": platform, "pages": pages, "home_html_len": len(html),
            "home_text_len": len(text), "status": status, "rendered": rendered, "texts": texts, "catalog": catalog}


# ───────────────────────── المقارنة بالقطاع ─────────────────────────

BENCH = {
    "coffee": {"scope": "قراءة يدوية للصفحات العامة لـ5 متاجر قهوة مختصة سعودية (ديسمبر 2026)", "n": 5,
               "bnpl": 4, "tabby": 3, "tamara": 4, "ratings": 3, "free_shipping": 3, "shipping_thresholds": [150, 350]},
    "abaya": {"scope": "قراءة آلية لإعدادات 7 متاجر عبايات على سلة (ديسمبر 2026)، عينة صغيرة", "n": 7,
              "bnpl": 4, "tabby": 1, "tamara": 4, "whatsapp": 6, "trust": 6},
}


def _peer(sector, key, what):
    b = BENCH.get(sector)
    if not b or key not in b:
        return ""
    return f"{b[key]} من {b['n']} متاجر {('قهوة' if sector == 'coffee' else 'عبايات')} فحصناها {what}. "


# ───────────────────────── الإصلاحات الجاهزة ─────────────────────────

FIX = {
    "bnpl_none": {"salla": "لوحة تحكم سلة ← طرق الدفع: فعّل تمارا أو تابي (تطلب الشركة أوراق المتجر وتوافق عادة خلال أيام). بعد التفعيل يظهر شريط التقسيط تحت السعر تلقائيًا في أغلب القوالب.",
                  "zid": "لوحة تحكم زد ← وسائل الدفع: فعّل تمارا أو تابي، ثم من إعداداتها فعّل إظهار الشريط في صفحة المنتج والسلة.",
                  "any": "تواصل مع تمارا أو تابي لفتح حساب تاجر، وأضف شريط التقسيط تحت السعر."},
    "bnpl_gap": {"any": "أضف الخيار الثاني من صفحة طرق الدفع. وجود تابي وتمارا معًا يغطي من عنده حساب في واحد فقط."},
    "bnpl_hidden": {"any": "التقسيط مفعّل عندك. افتح إعدادات تمارا/تابي في لوحة التحكم وتأكد أن إظهار الشريط في صفحة المنتج مفعّل، ثم افتح منتجًا من جوالك وتحقق بنفسك."},
    "bnpl_logo_only": {"any": "تأكد أن وسيلة التقسيط التي يظهر شعارها مفعّلة فعلًا في صفحة الدفع، وإلا احذف الشعار حتى لا يشعر العميل بالخذلان عند الدفع."},
    "whatsapp": {"salla": "ثبّت زر واتساب من متجر تطبيقات سلة، أو ضع رقمك في بيانات التواصل بالمتجر.",
                 "zid": "أضف رقم واتساب في بيانات التواصل بالمتجر، أو ثبّت تطبيق زر واتساب من متجر تطبيقات زد.",
                 "any": "أضف زر واتساب عائمًا برابط wa.me/966XXXXXXXXX."},
    "trust_none": {"any": "اعرض رقم السجل التجاري أو وثيقة العمل الحر أسفل المتجر، ووثّق متجرك في المركز السعودي للأعمال (حلّ محل «معروف»). العميل السعودي يبحث عن هذه الشارات قبل أول طلب."},
    "whatsapp_hidden": {"salla": "ثبّت تطبيق زر واتساب من متجر تطبيقات سلة، أو أظهر رقم التواصل في أسفل المتجر.",
                        "any": "أظهر زر واتساب عائمًا أو رابط تواصل في أسفل المتجر."},
    "trust_hidden": {"zid": "لوحة زد ← الإعدادات ← معلومات المتجر: فعّل إظهار السجل التجاري والرقم الضريبي في أسفل المتجر.",
                     "any": "فعّل إظهار رقم السجل أو الوثيقة في أسفل المتجر من إعدادات معلومات المتجر."},
    "ratings_none": {"any": "فعّل التقييمات من إعدادات المتجر، وأرسل طلب تقييم للعميل بعد استلام طلبه بثلاثة أيام. ابدأ بعملائك الدائمين."},
    "out_of_stock": {"any": "أعد توريد الأكثر طلبًا أولًا، وأخفِ النافد من الصفحة الرئيسية، وفعّل «أعلمني عند التوفر» لتلتقط الطلب بدل خسارته."},
    "ratings_zero": {"any": "أرسل لآخر 20 عميلًا رسالة واتساب شخصية تطلب تقييمًا مع رابط المنتج. اعرض أفضلها في الصفحة الرئيسية."},
    "ratings_text_only": {"any": "اعرض متوسط التقييم وعدده بجانب اسم المنتج (مثال: 4.8 ★ من 120 تقييم)."},
    "ship_none": {"any": "إن كان عندك شحن مجاني فوق مبلغ معيّن، أعلنه في شريط أعلى المتجر: «شحن مجاني فوق 199 ر.س»."},
    "ship_no_amount": {"any": "اكتب المبلغ بوضوح في شريط الإعلان: «شحن مجاني للطلبات فوق X ر.س»."},
    "ship_threshold": {"any": "قارن الحد بمتوسط سلتك: الأفضل أن يكون أعلى من المتوسط بـ15–30٪ ليشجع على إضافة منتج."},
    "empty_desc": {"any": "اكتب لكل منتج 3 أسطر: ما هو، لمن يناسب، وتفصيلة تميّزه (الخامة، المنشأ، المقاس)."},
    "none_text": {"any": "افتح المنتجات التي يظهر فيها «None» واكتب وصفًا أو احذف الحقل الفارغ من القالب."},
    "meta_desc": {"salla": "لوحة سلة ← إعدادات المتجر ← تحسينات SEO: اكتب وصفًا بين 80 و160 حرفًا فيه نوع منتجاتك ومدينتك.",
                  "zid": "لوحة زد ← الإعدادات ← SEO: اكتب وصفًا بين 80 و160 حرفًا.",
                  "any": "اكتب وصف الموقع (meta description) بين 80 و160 حرفًا."},
    "no_ga": {"any": "اربط Google Analytics أو Tag Manager من إعدادات الربط في لوحة التحكم، حتى تعرف من أين يأتي زوارك."},
    "delivery_time": {"zid": "اكتب المدة في شريط الإعلان أعلى المتجر أو في وصف المنتج: «يوصلك خلال 2–4 أيام عمل داخل السعودية». ويمكن إضافتها لصفحة «الشحن والدفع» من صفحات المتجر.",
                      "any": "اكتب تحت زر الشراء: «يوصلك خلال 2–4 أيام عمل» (حسب شركة الشحن)."},
    "subscription": {"any": "جرّب باقة اشتراك لمنتج يتكرر شراؤه، وقِس كم عميلًا يشترك خلال شهر قبل التوسع."},
    "newsletter": {"any": "أضف نافذة بسيطة: «خصم 10٪ على أول طلب مقابل رقم جوالك»."},
}


def _fix(id_, platform):
    f = FIX.get(id_)
    if not f:
        return None
    return f.get(platform) or f.get("any")


# ───────────────────────── التحليل ─────────────────────────

PAY_AR = {"tabby": "تابي", "tamara": "تمارا", "mispay": "MISpay", "madfu": "مدفوع", "emkan": "إمكان",
          "applepay": "أبل باي", "mada": "مدى", "stcpay": "STC Pay", "cod": "الدفع عند الاستلام", "bank": "تحويل بنكي", "card": "بطاقة"}


def _union(pages, key):
    out = set()
    for _, _, s in pages:
        v = s.get(key)
        if isinstance(v, list):
            out.update(x if isinstance(x, str) else json.dumps(x, ensure_ascii=False) for x in v)
        elif isinstance(v, dict):
            out.update(v.keys())
        elif v:
            out.add(True)
    return out


def _any(pages, key):
    return any(s.get(key) for _, _, s in pages)


def signals_summary(result):
    pages = [p for p in result["pages"] if p[0] in ("home", "product")]
    home = pages[0][2]
    th = next((s["free_shipping_threshold"] for _, _, s in pages if s.get("free_shipping_threshold")), None)
    trust = {}
    for _, _, s in pages:
        trust.update(s.get("trust") or {})
    return {
        "bnpl_enabled": sorted(BNPL & _union(pages, "config_payments")),
        "bnpl_visible": sorted(BNPL & _union(pages, "visible_payments")),
        "payments": sorted(_union(pages, "config_payments") | _union(pages, "visible_payments")),
        "config_found": any(s.get("config_found") for _, _, s in pages),
        "whatsapp": _any(pages, "whatsapp"),
        "ratings": bool(any(_union(pages, "ld_ratings"))) or _any(pages, "rating_number") or bool((result.get("catalog") or {}).get("rated")),
        "reviews_text": _any(pages, "reviews_text") or _any(pages, "ratings_enabled"),
        "free_shipping": _any(pages, "free_shipping_text"),
        "free_shipping_threshold": th,
        "trust": sorted(trust.keys()),
        "trust_registered": sorted(_union(pages, "trust_registered")),
        "pixels": sorted(_union(pages, "pixels")),
        "catalog": {k: v for k, v in (result.get("catalog") or {}).items() if k != "urls"} or None,
        "meta_desc_len": len(home.get("description", "")),
    }


def analyze(result, sector, sig):
    pages = [p for p in result["pages"] if p[0] in ("home", "product")]
    home = pages[0][2]
    n = len(pages)
    plat = result["platform"]
    rendered = result.get("rendered")
    geo = result["status"]["kind"] == "geo"
    sk = sector["key"]
    out = []

    def add(id_, title, detail, evidence, conf, impact="medium", needs=None):
        out.append({"id": id_, "title": title, "detail": detail, "evidence": evidence, "confidence": conf,
                    "impact": impact, "needs_connection": needs, "fix": _fix(id_, plat), "source": "rules"})

    # الدفع والتقسيط (لا نحكم عليه إن حوّلنا المتجر لنسخة دولية)
    enabled, visible = set(sig["bnpl_enabled"]), set(sig["bnpl_visible"])
    if not geo:
        if not enabled and not visible:
            add("bnpl_none", "لا يوجد خيار تقسيط",
                _peer(sk, "bnpl", "تعرض تقسيطًا") + "التقسيط تحت السعر يخفف تردد الطلبات الكبيرة، وهو متوقع عند العميل السعودي.",
                ("إعدادات الدفع المضمنة في الصفحة لا تحتوي تابي ولا تمارا ولا غيرهما." if sig["config_found"]
                 else f"قرأنا {n} صفحات ولم نجد شعارًا أو نصًا لأي خدمة تقسيط."),
                "seen" if sig["config_found"] else "not_seen", "high",
                "نسبة الطلبات الكبيرة التي تُترك في السلة")
        elif enabled:
            miss = [k for k in ("tabby", "tamara") if k not in enabled]
            if miss and len(miss) == 1:
                add("bnpl_gap", f"التقسيط عندك لا يشمل {PAY_AR[miss[0]]}",
                    _peer(sk, miss[0], f"تعرض {PAY_AR[miss[0]]}") + "بعض العملاء عندهم حساب في خدمة واحدة فقط.",
                    "المفعّل حسب إعدادات الصفحة: " + "، ".join(PAY_AR.get(k, k) for k in sorted(enabled)),
                    "seen" if sig["config_found"] else "not_seen", "medium")
            if rendered and not visible:
                add("bnpl_hidden", "التقسيط مفعّل لكن شعاره لا يظهر للعميل",
                    "العميل لا يعرف أن التقسيط متاح إلا عند الدفع، فيخرج قبلها من يتردد في السعر.",
                    "فتحنا الصفحات في متصفح حقيقي ولم يظهر شريط أو شعار " + "/".join(PAY_AR[k] for k in sorted(enabled)),
                    "seen", "high")
        elif visible and sig["config_found"]:
            add("bnpl_logo_only", "شعار تقسيط ظاهر لكنه غير مفعّل في إعدادات الدفع",
                "إن ضغط العميل على الدفع ولم يجد التقسيط الذي رآه، تضعف ثقته.",
                "الشعار ظاهر (" + "، ".join(PAY_AR[k] for k in sorted(visible)) + ") ولا يوجد في قائمة طرق الدفع المضمنة.",
                "not_seen", "medium")

    # واتساب
    if not sig["whatsapp"]:
        add("whatsapp", "لا يوجد واتساب للتواصل",
            _peer(sk, "whatsapp", "تعرض واتساب") + "واتساب أسرع قناة لسؤال قبل الشراء عند العميل السعودي.",
            "لا رابط واتساب ولا رقم في بيانات التواصل ولا زر واتساب في الصفحات المقروءة.",
            "seen" if sig["config_found"] else "not_seen", "medium")

    if rendered and sig["whatsapp"] and all(p[2].get("whatsapp_source") == "config" for p in pages):
        add("whatsapp_hidden", "رقم واتساب مسجّل لكن لا يظهر للعميل",
            "الرقم موجود في إعدادات المتجر، لكن لا يوجد زر ولا رابط يوصل العميل له.",
            "فتحنا الصفحات في متصفح حقيقي ولم نجد زر أو رابط واتساب.", "seen", "medium")

    # التوثيق السعودي
    if not sig["trust"] and sig["trust_registered"]:
        add("trust_hidden", "متجرك موثّق لكن التوثيق غير معروض للعميل",
            "عندك " + "، ".join(TRUST_AR.get(k, k) for k in sig["trust_registered"]) + " في إعدادات المتجر، لكنه لا يظهر في الصفحة. إظهاره مجاني ويطمئن العميل الجديد.",
            "إعدادات المتجر المضمنة فيها الرقم، ونص الصفحة لا يذكره.", "seen", "medium")
    elif not sig["trust"]:
        add("trust_none", "لا تظهر أي وثيقة رسمية للمتجر",
            _peer(sk, "trust", "تعرض سجلًا تجاريًا أو وثيقة عمل حر") + "السجل التجاري أو وثيقة العمل الحر أو التوثيق من المركز السعودي للأعمال تطمئن العميل الجديد.",
            "لم نجد رقم سجل ولا وثيقة عمل حر ولا رقمًا ضريبيًا ولا شارة توثيق.",
            "seen" if sig["config_found"] else "not_seen", "medium")

    # التقييمات
    if not sig["ratings"] and not sig["reviews_text"]:
        add("ratings_none", "لا يظهر تقييم ولا عدد تقييمات",
            _peer(sk, "ratings", "تعرض تقييمات بأعداد") + "التقييم قرب السعر يساعد الزائر الجديد على الثقة.",
            f"لا بيانات تقييم ولا نص تقييمات في {n} صفحات.", "not_seen", "medium",
            "هل التقييمات مفعّلة وكم عددها")
    elif not sig["ratings"]:
        add("ratings_text_only", "قسم التقييمات موجود لكن بلا متوسط وعدد ظاهرين",
            "المتوسط مع العدد (مثل 4.9 من 400 تقييم) أقوى من وجود قسم فقط.",
            "نص يذكر التقييمات دون متوسط وعدد.", "not_seen", "low")

    # صحة المنتجات (من واجهة متجر سلة العامة)
    cat = result.get("catalog")
    if cat and cat.get("n", 0) >= 4:
        nn_, more = cat["n"], ("أول " if cat.get("more") else "")
        if cat["out"] / nn_ >= 0.3:
            add("out_of_stock", f"{cat['out']} من {nn_} منتجات نافدة",
                "الزائر الذي يجد أغلب المنتجات نافدة يخرج ولا يرجع، والمنتج النافد في الواجهة يأخذ مكان منتج يبيع.",
                f"قرأنا {more}{nn_} منتجات من قائمة المتجر العامة، {cat['out']} منها غير متوفرة.", "seen",
                "high" if cat["out"] / nn_ >= 0.5 else "medium", "المخزون الفعلي ومواعيد التوريد")
        if cat["empty_desc"] / nn_ >= 0.3:
            add("empty_desc", f"{cat['empty_desc']} من {nn_} منتجات بلا وصف تقريبًا",
                "الوصف يجيب عن أسئلة العميل قبل أن يسألها (الخامة، المقاس، الطعم)، ويساعد ظهورك في جوجل.",
                f"وصف أقل من 30 حرفًا في {cat['empty_desc']} منتجات من {more}{nn_}.", "seen", "medium")
        if sig["reviews_text"] and cat["rated"] == 0:
            add("ratings_zero", "التقييمات مفعّلة لكن لا يوجد تقييم على أي منتج",
                "قسم تقييمات فارغ لا يقنع الزائر الجديد. أول 10 تقييمات هي الأصعب والأهم.",
                f"0 تقييمات على {more}{nn_} منتجات في قائمة المتجر.", "seen", "medium", "عدد الطلبات المكتملة")

    # المحتوى
    nn = sum(s.get("none_text", 0) for _, _, s in pages)
    if nn:
        add("none_text", "ظهور كلمة «None» في النصوص", "تظهر عند حقل فارغ في القالب، وتضعف مظهر المتجر.",
            f"وُجدت {nn} مرة في الصفحات المقروءة.", "seen", "low")
    empty_desc = sum(s.get("product_descriptions_empty", 0) for _, _, s in pages)
    if empty_desc and not any(f["id"] == "empty_desc" for f in out):
        add("empty_desc", "منتجات بوصف فارغ", "الوصف يجيب عن أسئلة العميل قبل أن يسألها، ويساعد محركات البحث.",
            f"{empty_desc} منتجات في البيانات المنظمة بلا وصف.", "seen", "medium")
    if sig["meta_desc_len"] < 50:
        add("meta_desc", "وصف المتجر في نتائج جوجل قصير أو مفقود",
            "الوصف الجيد (80 إلى 160 حرفًا) يحسّن ظهورك في البحث ويرفع نسبة النقر.",
            f"طول الوصف الحالي: {sig['meta_desc_len']} حرفًا.", "seen", "low")

    # الشحن
    if sig["free_shipping_threshold"]:
        th = sig["free_shipping_threshold"]
        b = BENCH.get(sk, {}).get("shipping_thresholds")
        cmp = ""
        if b:
            pos = "أقل من" if th < b[0] else ("أعلى من" if th > b[1] else "ضمن")
            cmp = f"حدود متاجر القهوة التي فحصناها: {b[0]} إلى {b[1]} ر.س، فحدك {pos} نطاقها. "
        add("ship_threshold", f"حد الشحن المجاني {th} ر.س", cmp + "المهم موقعه من متوسط سلتك.",
            f"نص الشحن المجاني في الصفحة (الرقم {th}).", "seen", "low", "توزيع قيمة الطلبات")
    elif sig["free_shipping"]:
        add("ship_no_amount", "شحن مجاني بلا مبلغ ظاهر", "ذكر الحد بوضوح يحفّز الزائر على إكمال السلة.",
            "نص شحن مجاني بلا رقم.", "seen", "low")
    else:
        add("ship_none", "لا يظهر عرض شحن مجاني",
            _peer(sk, "free_shipping", "تعلن حدًا للشحن المجاني") + "قد يكون مفعّلًا لكنه غير معلن.",
            f"لم نجد نص شحن مجاني في {n} صفحات.", "not_seen", "low", "نسبة الطلبات بشحن مجاني")

    sp = result.get("ship_page") or {}
    if not _any(pages, "delivery_time_text") and not sp.get("delivery_time"):
        add("delivery_time", "مدة التوصيل لا تظهر قبل الدفع",
            "إذا كانت المدة تظهر فقط عند اختيار شركة الشحن، فالعميل لا يعرفها إلا في آخر خطوة. "
            "كتابتها في صفحة المنتج أو أعلى المتجر تجيب على «متى يوصل؟» قبل ما يضيف للسلة.",
            f"لم نجد مدة توصيل في الصفحة الرئيسية ولا في {max(n - 1, 0)} صفحات منتجات"
            + ("، وصفحة «الشحن والدفع» فيها الشركات والأسعار بدون مدة" if sp.get("found") else "")
            + ". صفحة الدفع نفسها لا نراها.", "idea", "medium")
    if sk in ("coffee", "perfume", "beauty") and not _any(pages, "subscription_text"):
        add("subscription", "لا يوجد اشتراك للطلب المتكرر", "منتجاتك تُستهلك وتتكرر، والاشتراك يثبت دخلًا شهريًا. يحتاج اختبارًا.",
            "لا نص اشتراك في الصفحات المقروءة.", "idea", "low", "فاصل إعادة الشراء الفعلي")

    if "ga" not in sig["pixels"]:
        add("no_ga", "لا يظهر تتبع جوجل (Analytics أو Tag Manager)", "بدون تتبع لا تعرف مصدر زوارك ولا أثر أي تغيير.",
            "لم نجد سكربت جوجل ولا معرّف GTM في الصفحات.", "not_seen", "low")

    if any(f["id"] == "ratings_zero" for f in out):  # لا نكرر نفس الملاحظة
        out[:] = [f for f in out if f["id"] != "ratings_text_only"]
    for f in out:  # «غير ظاهر» لا يكفي لحكم عالي الأثر
        if f["confidence"] == "not_seen" and f["impact"] == "high":
            f["impact"] = "medium"
    order = {"high": 0, "medium": 1, "low": 2}
    out.sort(key=lambda x: (order[x["impact"]], {"seen": 0, "not_seen": 1, "idea": 2}[x["confidence"]]))
    return out


_PENALTY = {("seen", "high"): 18, ("seen", "medium"): 9, ("seen", "low"): 3,
            ("not_seen", "medium"): 5, ("not_seen", "low"): 2}


def score(findings, sig):
    s = 100 - sum(_PENALTY.get((f["confidence"], f["impact"]), 0) for f in findings if f["source"] == "rules")
    s = max(0, min(100, s))
    label = "ممتاز" if s >= 85 else "جيد" if s >= 70 else "يحتاج عمل" if s >= 50 else "ضعيف"
    return {"value": s, "label": label,
            "caveat": "مؤشر لجاهزية واجهة المتجر للبيع من الصفحات العامة فقط، وليس تقييمًا للمبيعات. لم نقِس بعد ارتباطه بالمبيعات الفعلية."}


# ───────────────────────── طبقة الذكاء الاصطناعي (اختيارية) ─────────────────────────

AI_SCHEMA = {
    "type": "object",
    "properties": {"findings": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "detail": {"type": "string"},
            "quote": {"type": "string"},
            "impact": {"type": "string", "enum": ["high", "medium", "low"]},
            "fix": {"type": "string"}},
        "required": ["title", "detail", "quote", "impact", "fix"],
        "additionalProperties": False}}},
    "required": ["findings"],
    "additionalProperties": False}

AI_SYSTEM = """أنت مستشار تجارة إلكترونية سعودي يراجع نصوص متجر على زد أو سلة.
اكتب حتى 5 ملاحظات عن النصوص نفسها فقط: وضوح العرض، وصف المنتجات، سياسة الاستبدال والاسترجاع، وضوح الأسعار والمقاسات، نبرة الكتابة، ما يقلق العميل قبل الشراء.
قواعد صارمة:
- كل ملاحظة تحتاج اقتباسًا حرفيًا (quote) منسوخًا كما هو من النص المعطى، من 8 إلى 120 حرفًا. لا تعدّل حرفًا فيه.
- لا تكرر ما في قائمة "معروف مسبقًا".
- لا تخمّن مبيعات أو أرقامًا ليست في النص.
- اكتب بالعربية السعودية البسيطة، جملة أو جملتين لكل حقل.
- إن لم تجد ما يستحق، أعد قائمة فارغة."""


def _norm(s):
    return re.sub(r"\s+", " ", s or "").strip()


def ai_findings(texts, known_titles, sector, poster=None):
    """يستدعي Claude ويُبقي فقط الملاحظات التي يثبت اقتباسها حرفيًا في نص الصفحة."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key and not poster:
        return None
    corpus = "\n\n".join(f"[صفحة {i + 1}]\n{t[:12000]}" for i, t in enumerate(texts) if t)
    body = {
        "model": os.environ.get("NABD_MODEL", "claude-opus-5-5"),
        "max_tokens": 16000,
        "system": AI_SYSTEM,
        "output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": AI_SCHEMA}},
        "fallbacks": "default",
        "messages": [{"role": "user", "content":
                      f"القطاع المتوقع: {sector['label']}\nمعروف مسبقًا: {'، '.join(known_titles)}\n\nنصوص المتجر:\n{corpus}"}],
    }

    def _post(b):
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(b).encode(), method="POST",
                                     headers={"content-type": "application/json", "x-api-key": key,
                                              "anthropic-version": "2026-10-21",
                                              "anthropic-beta": "server-side-fallback-2026-07-01"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read())

    try:
        resp = (poster or _post)(body)
    except Exception as e:
        return {"used": False, "error": "تعذّر الاتصال بخدمة الذكاء الاصطناعي", "detail": str(e)[:120], "findings": [], "dropped": 0}
    if resp.get("stop_reason") in ("refusal", "max_tokens"):
        return {"used": False, "error": "لم تكتمل إجابة الذكاء الاصطناعي", "findings": [], "dropped": 0}
    txt = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
    try:
        items = json.loads(txt).get("findings", [])
    except ValueError:
        return {"used": False, "error": "إجابة غير صالحة", "findings": [], "dropped": 0}
    hay = _norm(" ".join(texts))
    kept, dropped = [], 0
    for it in items[:8]:
        q = _norm(it.get("quote"))
        if len(q) < 8 or q not in hay:
            dropped += 1
            continue
        kept.append({"id": "ai_" + hashlib.md5(q.encode()).hexdigest()[:6], "title": it["title"][:120],
                     "detail": it["detail"][:400], "evidence": "«" + q[:160] + "»", "confidence": "seen",
                     "impact": "medium" if it.get("impact") == "high" else it.get("impact", "low"),
                     "needs_connection": None, "fix": it.get("fix", "")[:400], "source": "ai"})
    return {"used": True, "findings": kept[:5], "dropped": dropped}


# ───────────────────────── النبض: ماذا تغيّر منذ آخر فحص ─────────────────────────

_DATA = os.environ.get("NABD_DATA", os.path.join(_HERE, "data"))
_lock = threading.Lock()


def _snap_path(url):
    return os.path.join(_DATA, hashlib.sha256(url.encode()).hexdigest()[:24] + ".json")


def pulse(url, sig, findings, sc):
    """يحفظ لقطة ويقارنها بالسابقة. يحفظ إشارات عامة فقط، بلا بيانات شخصية."""
    snap = {"ts": int(time.time()), "signals": sig, "ids": sorted(f["id"] for f in findings if f["source"] == "rules"),
            "score": sc["value"]}
    path = _snap_path(url)
    prev = None
    with _lock:
        try:
            with open(path, encoding="utf-8") as f:
                hist = json.load(f)
        except (OSError, ValueError):
            hist = []
        prev = hist[-1] if hist else None
        hist = (hist + [snap])[-20:]
        try:
            os.makedirs(_DATA, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(hist, f, ensure_ascii=False)
        except OSError:
            pass
    if not prev:
        return {"first": True, "changes": []}
    ch = []
    ps, ns = prev["signals"], sig
    for k, name in (("bnpl_enabled", "التقسيط"), ("trust", "وثائق التوثيق"), ("pixels", "أدوات التتبع")):
        add_, rem = set(ns.get(k, [])) - set(ps.get(k, [])), set(ps.get(k, [])) - set(ns.get(k, []))
        lab = lambda xs: "، ".join(PAY_AR.get(x, TRUST_AR.get(x, x)) for x in sorted(xs))
        if add_:
            ch.append({"kind": "good", "text": f"{name}: أُضيف {lab(add_)}"})
        if rem:
            ch.append({"kind": "bad", "text": f"{name}: اختفى {lab(rem)}"})
    for k, name in (("whatsapp", "واتساب"), ("ratings", "التقييمات"), ("free_shipping", "الشحن المجاني")):
        if ns.get(k) != ps.get(k):
            ch.append({"kind": "good" if ns.get(k) else "bad", "text": f"{name}: {'ظهر' if ns.get(k) else 'اختفى'}"})
    if ns.get("free_shipping_threshold") != ps.get("free_shipping_threshold") and ns.get("free_shipping_threshold"):
        ch.append({"kind": "info", "text": f"حد الشحن المجاني تغيّر إلى {ns['free_shipping_threshold']} ر.س"})
    fixed = set(prev["ids"]) - set(snap["ids"])
    if fixed:
        ch.append({"kind": "good", "text": f"حللت {len(fixed)} ملاحظات منذ آخر فحص"})
    return {"first": False, "since": prev["ts"], "score_before": prev["score"], "changes": ch}


# ───────────────────────── التجميع ─────────────────────────

LIMITS = ["نقرأ الصفحات العامة فقط. «غير ظاهر» لا يعني غير موجود.",
          "لا نرى المبيعات ولا العملاء ولا المخزون: هذه تحتاج ربط المتجر بموافقتك."]


def summarize(result, use_ai=True, ai_poster=None, save_pulse=True):
    status = result["status"]
    unreadable = status["kind"] in ("parked", "closed") or result.get("home_text_len", 0) < 150 or result.get("home_html_len", 0) < 3000
    pages = [p for p in result["pages"] if p[0] in ("home", "product")]
    home = pages[0][2]
    sector = detect_sector(home.get("title", ""), home.get("description", ""), " ".join(result.get("texts", [])))
    sig = signals_summary(result)
    findings, sc, ai, pl = [], None, None, None
    if not unreadable:
        findings = analyze(result, sector, sig)
        sc = score(findings, sig)
        if use_ai:
            ai = ai_findings(result.get("texts", []), [f["title"] for f in findings], sector, poster=ai_poster)
            if ai and ai.get("findings"):
                findings += ai["findings"]
        if save_pulse:
            pl = pulse(result["input"], sig, findings, sc)
    note = status["note"] if status["kind"] in ("parked", "closed") else (
        "الصفحة شبه فارغة، أي أن المتجر يبني محتواه بجافاسكربت. لا نستطيع الحكم دون متصفح حقيقي." if unreadable else "")
    limits = list(LIMITS)
    if not result.get("rendered"):
        limits.append("لم نشغّل متصفحًا حقيقيًا: ما يُضاف بعد فتح الصفحة (أزرار وتطبيقات) قد لا يظهر لنا، لكننا نقرأ إعدادات سلة وزد المضمنة.")
    if sector["key"] in BENCH:
        limits.append("المقارنة: " + BENCH[sector["key"]]["scope"] + ".")
    else:
        limits.append(f"لا توجد عندنا بعد عينة مقارنة لقطاع «{sector['label']}»، فالملاحظات عامة بلا أرقام منافسين.")
    if ai and ai.get("used"):
        limits.append(f"ملاحظات الذكاء الاصطناعي تُعرض فقط إذا وجدنا اقتباسها حرفيًا في متجرك (حُذفت {ai['dropped']} لم تثبت).")
    return {
        "version": VERSION, "url": result["url"], "input": result["input"], "platform": result["platform"],
        "sector": sector, "status": status, "rendered": result.get("rendered", False),
        "pages_read": len(pages),
        "pages_failed": len([p for p in result["pages"] if p[0] == "product_failed"]),
        "signals": sig, "trust_labels": [TRUST_AR.get(k, k) for k in sig["trust"]],
        "findings": findings, "score": sc, "pulse": pl,
        "ai": {"used": bool(ai and ai.get("used")), "error": (ai or {}).get("error")} if ai is not None else {"used": False},
        "unreadable": unreadable, "unreadable_note": note, "limits": limits,
    }


def compare(urls, scanner=scan):
    """يفحص متجرك ومنافسيك بالتوازي ويعيد جدول إشارات جنبًا إلى جنب."""
    urls = [u for u in urls if u and u.strip()][:4]
    if len(urls) < 2:
        raise ValueError("أرسل رابط متجرك ورابط منافس واحد على الأقل")
    rows = [None] * len(urls)

    def work(i, u):
        try:
            s = summarize(scanner(u), use_ai=False, save_pulse=False)
            rows[i] = {"url": s["url"], "ok": True, "status": s["status"]["kind"], "sector": s["sector"]["label"],
                       "platform": s["platform"], "score": (s["score"] or {}).get("value"), "signals": s["signals"],
                       "trust": s["trust_labels"], "unreadable": s["unreadable"]}
        except Exception as e:
            rows[i] = {"url": u, "ok": False, "error": str(e)[:120]}

    th = [threading.Thread(target=work, args=(i, u)) for i, u in enumerate(urls)]
    for t in th:
        t.start()
    for t in th:
        t.join(90)
    rows = [r or {"url": urls[i], "ok": False, "error": "انتهى الوقت"} for i, r in enumerate(rows)]
    mine, others = rows[0], [r for r in rows[1:] if r.get("ok") and not r.get("unreadable")]
    gaps = []
    if mine.get("ok") and not mine.get("unreadable") and others:
        ms = mine["signals"]
        checks = (("bnpl_enabled", "تقسيط"), ("whatsapp", "واتساب"), ("ratings", "تقييمات بأرقام"),
                  ("free_shipping", "شحن مجاني معلن"), ("trust", "وثيقة توثيق"))
        for k, name in checks:
            have = [r for r in others if r["signals"].get(k)]
            if not ms.get(k) and have:
                gaps.append(f"{len(have)} من {len(others)} منافسين عندهم {name} وأنت لا.")
            elif ms.get(k) and not have:
                gaps.append(f"تتميز عن منافسيك بـ{name}.")
    return {"rows": rows, "gaps": gaps}


# ───────────────────────── الخادم ─────────────────────────

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402

_last = {}
with open(os.path.join(_HERE, "index.html"), encoding="utf-8") as _f:
    INDEX_HTML = _f.read()


class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, code, obj):
        return self._send(code, json.dumps(obj, ensure_ascii=False))

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            return self._send(200, INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
        if self.path == "/health":
            return self._json(200, {"ok": True, "version": VERSION, "ai": bool(os.environ.get("ANTHROPIC_API_KEY")),
                                    "render": _render_enabled()})
        self._json(404, {"error": "غير موجود"})

    def _limited(self, gap):
        ip = (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[0].strip()
        now = time.time()
        key = (ip, self.path)
        if now - _last.get(key, 0) < gap:
            return True
        _last[key] = now
        if len(_last) > 5000:
            _last.clear()
        return False

    def do_POST(self):
        if self.path not in ("/api/scan", "/api/compare"):
            return self._json(404, {"error": "غير موجود"})
        if self._limited(3 if self.path == "/api/scan" else 10):
            return self._json(429, {"error": "انتظر ثوانٍ ثم أعد المحاولة"})
        try:
            n = min(int(self.headers.get("Content-Length", "0")), 4096)
            req = json.loads(self.rfile.read(n) or b"{}")
            if self.path == "/api/scan":
                url = req.get("url", "")
                normalize_url(url)
                return self._json(200, summarize(scan(url)))
            urls = [str(u) for u in (req.get("urls") or [])][:4]
            for u in urls:
                if u.strip():
                    normalize_url(u)
            return self._json(200, compare(urls))
        except ValueError as e:
            return self._json(400, {"error": str(e)})
        except Exception as e:
            msg = str(e)
            if "403" in msg:
                msg = "المتجر رفض طلب القراءة (403). جرّب رابط المتجر الرئيسي."
            elif "404" in msg:
                msg = "الصفحة غير موجودة (404). تأكد من الرابط."
            elif "TLSV1_UNRECOGNIZED_NAME" in msg or "CERTIFICATE" in msg.upper():
                msg = "شهادة الأمان (SSL) لهذا الدومين غير مضبوطة، فالمتجر لا يفتح بأمان."
            elif "Name or service not known" in msg or "getaddrinfo" in msg:
                msg = "الدومين غير موجود أو لا يشير لأي خادم."
            return self._json(502, {"error": "تعذّر قراءة المتجر: " + msg[:150]})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    print(f"نبض {VERSION} يعمل على http://127.0.0.1:{port}")
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
