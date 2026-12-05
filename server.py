"""قارئ الصفحات العامة لمتجر زد أو سلة. مكتبة بايثون القياسية فقط."""
import json
import re
import urllib.parse
import urllib.request
from html.parser import HTMLParser

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36 Nabd/0.2"
MAX_BYTES = 2_000_000


class _Page(HTMLParser):
    """يجمع من الصفحة ما نحتاجه: النص والروابط والصور وJSON-LD والسكربتات."""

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
        elif tag == "style":
            self._skip += 1

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "script":
            if self._in_ld:
                self._in_ld = False
                raw = "".join(self._ld_buf).strip()
                try:
                    self.jsonld.append(json.loads(raw))
                except ValueError:
                    pass
            self._skip = max(0, self._skip - 1)
        elif tag == "style":
            self._skip = max(0, self._skip - 1)

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._in_ld:
            self._ld_buf.append(data)
            return
        if self._skip:
            self.scripts.append("inline:" + data[:4000]) if data.strip() else None
            return
        t = data.strip()
        if t:
            self.text.append(t)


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
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ar,en;q=0.8", "Accept": "text/html,application/xhtml+xml"})
    with opener.open(req, timeout=timeout) as r:
        raw = r.read(MAX_BYTES)
        ctype = r.headers.get_content_charset() or "utf-8"
        return raw.decode(ctype, errors="replace"), r.geturl()


def parse(html):
    p = _Page()
    p.feed(html)
    return p


def normalize_url(u):
    u = (u or "").strip()
    if not u:
        raise ValueError("الرابط فارغ")
    if not re.match(r"^https?://", u, re.I):
        u = "https://" + u
    pu = urllib.parse.urlparse(u)
    if not pu.hostname or "." not in pu.hostname:
        raise ValueError("الرابط غير صحيح")
    host = pu.hostname.lower()
    if re.match(r"^(localhost|127\.|10\.|192\.168\.|169\.254\.|172\.(1[6-9]|2\d|3[01])\.|0\.)", host) or host.endswith(".local"):
        raise ValueError("عناوين الشبكة الداخلية غير مسموحة")
    return f"{pu.scheme}://{pu.netloc}/"


def detect_platform(html, page):
    h = html.lower()
    blob = " ".join(page.scripts).lower() + " " + h[:200000]
    if "cdn.salla.sa" in blob or "salla.network" in blob or "salla-" in h[:200000]:
        return "salla"
    if "zid.store" in blob or "zid-cdn" in blob or "cdn.zid" in blob or "zidapi" in blob or "zid.sa" in blob:
        return "zid"
    return "unknown"


PAYMENTS = {
    "tabby": r"tabby|تابي",
    "tamara": r"tamara|تمارا",
    "mispay": r"mispay|مس ?باي",
    "madfu": r"madfu|مدفوع",
    "emkan": r"emkan|إمكان|امكان",
    "applepay": r"apple[\s_-]?pay|ابل ?باي|آبل ?باي",
    "mada": r"\bmada\b|مدى",
    "stcpay": r"stc[\s_-]?pay",
    "visa": r"\bvisa\b|فيزا",
}

PIXELS = {
    "ga": r"googletagmanager\.com|google-analytics\.com|gtag\(",
    "meta": r"connect\.facebook\.net|fbq\(",
    "snap": r"sc-static\.net|snaptr\(",
    "tiktok": r"analytics\.tiktok\.com|ttq\.",
}


def _flatten_ld(items):
    out = []
    stack = list(items)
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


def extract_signals(html, page, base):
    text = " ".join(page.text)
    blob = (text + " " + " ".join(s for s, _ in page.imgs) + " " +
            " ".join(a for _, a in page.imgs) + " " + html).lower()
    sig = {}
    sig["title"] = page.title.strip()[:200]
    sig["description"] = (page.meta.get("description") or page.meta.get("og:description") or "").strip()[:400]
    sig["lang"] = page.lang
    sig["payments"] = sorted(k for k, rx in PAYMENTS.items() if re.search(rx, blob, re.I))
    sig["pixels"] = sorted(k for k, rx in PIXELS.items() if re.search(rx, blob, re.I))

    ld = _flatten_ld(page.jsonld)
    products = [d for d in ld if "Product" in _type_of(d)]
    sig["ld_products"] = len(products)
    ratings = [d.get("aggregateRating") for d in ld if isinstance(d.get("aggregateRating"), dict)]
    sig["ld_ratings"] = [
        {"value": r.get("ratingValue"), "count": r.get("reviewCount") or r.get("ratingCount")} for r in ratings[:5]
    ]
    sig["has_org_schema"] = any(("Organization" in _type_of(d) or "Store" in _type_of(d) or "WebSite" in _type_of(d)) for d in ld)
    sig["product_descriptions_empty"] = sum(1 for d in products if not str(d.get("description") or "").strip())

    # شحن مجاني وحده
    m = re.search(r"(?:شحن|توصيل)\s+مجاني[^0-9٠-٩]{0,40}?([0-9٠-٩]{2,5})", text)
    threshold = None
    if m:
        threshold = int(m.group(1).translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))
    sig["free_shipping_text"] = bool(re.search(r"شحن\s+مجاني|توصيل\s+مجاني|free\s+shipping", text, re.I))
    sig["free_shipping_threshold"] = threshold

    sig["delivery_time_text"] = bool(re.search(r"(خلال|يصل[^.]{0,20}خلال)\s*[0-9٠-٩]+\s*(ساعة|ساعات|يوم|أيام|ايام)", text))
    sig["subscription_text"] = bool(re.search(r"اشتراك|اشترك\s+(?:في|ب)\s*(?:القهوة|الباقة|التوصيل)|subscribe\s*&\s*save", text, re.I))
    sig["reviews_text"] = bool(re.search(r"تقييم|تقييمات|آراء العملاء|اراء العملاء|reviews?", text, re.I))
    sig["sold_counter_text"] = bool(re.search(r"(تم\s+)?بيع\s+[0-9٠-٩]+|[0-9٠-٩]+\s+مبيع", text))
    sig["newsletter_text"] = bool(re.search(r"النشرة\s+البريدية|اشترك\s+في\s+(?:النشرة|قائمتنا)|newsletter", text, re.I))
    sig["whatsapp_link"] = any("wa.me" in l or "api.whatsapp.com" in l or "whatsapp" in l.lower() for l in page.links)
    sig["none_text"] = len(re.findall(r"(?<![\w])None(?![\w])", text))
    sig["empty_alt_images"] = sum(1 for src, alt in page.imgs if src and not alt.strip())
    sig["images_total"] = sum(1 for src, _ in page.imgs if src)
    sig["has_discount_banner"] = bool(re.search(r"خصم\s*[0-9٠-٩]+\s*%|[0-9٠-٩]+\s*%\s*خصم|كود\s+خصم", text))
    sig["has_cart_link"] = any(re.search(r"/cart|/سلة", l) for l in page.links)

    prods = []
    for l in page.links:
        full = urllib.parse.urljoin(base, l)
        if urllib.parse.urlparse(full).netloc != urllib.parse.urlparse(base).netloc:
            continue
        if re.search(r"/products?/|/p\d+|/product/", full) and full not in prods:
            prods.append(full)
    sig["_product_links"] = prods[:30]
    sig["_text_len"] = len(text)
    return sig


def _sitemap_products(base, fetcher):
    out = []
    seen = set()

    def grab(xml):
        return re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml)

    for path in ("/sitemap_products.xml", "/sitemap.xml"):
        try:
            xml, final = fetcher(urllib.parse.urljoin(base, path))
        except Exception:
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
            if re.search(r"/products?/|/p\d+", loc) and loc not in out:
                out.append(loc)
        if out:
            break
    return out[:30]


def scan(url, fetcher=fetch, max_products=3):
    base = normalize_url(url)
    html, final = fetcher(base)
    page = parse(html)
    platform = detect_platform(html, page)
    home = extract_signals(html, page, final)
    pages = [("home", final, home)]
    plinks = home.pop("_product_links", [])
    text_len = home.pop("_text_len", 0)
    if not plinks:
        plinks = _sitemap_products(final, fetcher)
    for pl in plinks[:max_products]:
        try:
            h2, f2 = fetcher(pl)
            p2 = parse(h2)
            s2 = extract_signals(h2, p2, f2)
            s2.pop("_product_links", None)
            s2.pop("_text_len", None)
            pages.append(("product", f2, s2))
        except Exception as e:  # صفحة منتج واحدة فاشلة لا توقف الفحص
            pages.append(("product_failed", pl, {"error": str(e)[:120]}))
    return {"url": final, "platform": platform, "pages": pages, "home_html_len": len(html), "home_text_len": text_len}


def _bench():
    return {'scope': 'قراءة يدوية للصفحات العامة في ديسمبر 2026، متاجر قهوة مختصة سعودية فقط', 'n_peers': 5, 'peers': {'bnpl_any': {'count': 4, 'of': 5}, 'tabby': {'count': 3, 'of': 5}, 'tamara': {'count': 4, 'of': 5}, 'ratings': {'count': 3, 'of': 5}, 'free_shipping': {'count': 3, 'of': 5}, 'rich_origin': {'count': 1, 'of': 5}}, 'shipping_thresholds': [150, 350], 'peer_names': ['Black Knight', 'Ananas', 'Shovel', 'Address Cafe', 'Caffeine Lab']}

BENCH = _bench()

PAY_AR = {"tabby": "تابي", "tamara": "تمارا", "mispay": "MISpay", "madfu": "مدفوع", "emkan": "إمكان",
          "applepay": "أبل باي", "mada": "مدى"}


def _union(pages, key):
    out = set()
    for kind, _, s in pages:
        v = s.get(key)
        if isinstance(v, list):
            out.update(x if isinstance(x, str) else json.dumps(x, ensure_ascii=False) for x in v)
        elif v:
            out.add(True)
    return out


def _any(pages, key):
    return any(s.get(key) for _, _, s in pages)


def _home(pages):
    return pages[0][2]


def analyze(result):
    pages = [p for p in result["pages"] if p[0] in ("home", "product")]
    home = _home(pages)
    n_pages = len(pages)
    out = []
    b = BENCH["peers"]

    def add(id_, title, detail, evidence, conf, impact="medium", needs=None):
        out.append({"id": id_, "title": title, "detail": detail, "evidence": evidence,
                    "confidence": conf, "impact": impact, "needs_connection": needs})

    # الدفع والتقسيط
    pays = _union(pages, "payments")
    bnpl = {"tabby", "tamara", "mispay", "madfu", "emkan"} & pays
    if not bnpl:
        add("bnpl_none", "لا يظهر أي خيار تقسيط",
            f"{b['bnpl_any']['count']} من {b['bnpl_any']['of']} متاجر قهوة فحصناها تعرض تقسيطًا بشعارات واضحة. "
            "التقسيط الظاهر تحت السعر يخفف تردد الطلبات الكبيرة.",
            f"قرأنا {n_pages} صفحات ولم نجد شعارًا أو نصًا لتابي أو تمارا أو غيرهما.",
            "not_seen", "high",
            "نسبة الطلبات المدفوعة بالتقسيط ومتوسط قيمتها من بيانات الطلبات")
    else:
        miss = [k for k in ("tabby", "tamara") if k not in pays]
        if miss:
            names = "، ".join(PAY_AR[k] for k in miss)
            add("bnpl_gap", f"التقسيط الظاهر لا يشمل {names}",
                f"{b['tabby']['count']} من {b['tabby']['of']} منافسين يعرضون تابي، و{b['tamara']['count']} من {b['tamara']['of']} يعرضون تمارا. "
                "غياب أحدهما قد يخسر عملاء يفضلونه.",
                "الظاهر: " + "، ".join(PAY_AR.get(k, k) for k in sorted(pays)),
                "seen", "medium", "الحصة الفعلية لكل وسيلة دفع من الطلبات")

    # التقييمات
    ld_r = home.get("ld_ratings") or []
    has_ld_rating = any(_union(pages, "ld_ratings"))
    if not has_ld_rating and not _any(pages, "reviews_text"):
        add("ratings_none", "لا يظهر تقييم ولا عدد تقييمات",
            f"{b['ratings']['count']} من {b['ratings']['of']} منافسين يعرضون تقييمات بأعداد. "
            "عرضها قرب السعر يساعد الزائر الجديد على الثقة.",
            f"لا بيانات تقييم منظمة ولا نص تقييمات في {n_pages} صفحات.",
            "not_seen", "high",
            "هل التقييمات مفعّلة داخل المتجر وكم عددها الفعلي")
    elif not has_ld_rating:
        add("ratings_text_only", "كلمة تقييمات موجودة لكن بلا متوسط وعدد ظاهرين",
            "المتوسط مع العدد (مثل 4.9 من 400 تقييم) أقوى من وجود قسم فقط.",
            "نص يذكر التقييمات دون بيانات منظمة لمتوسط وعدد.", "not_seen", "medium")

    # الوصف والمحتوى
    nn = sum(s.get("none_text", 0) for _, _, s in pages)
    if nn:
        add("none_text", "ظهور كلمة «None» في النصوص",
            "تظهر غالبًا عند حقل وصف فارغ في القالب، وتضعف مظهر المتجر.",
            f"وُجدت {nn} مرة في الصفحات المقروءة.", "seen", "low")
    empty_desc = sum(s.get("product_descriptions_empty", 0) for _, _, s in pages)
    if empty_desc:
        add("empty_desc", "منتجات بوصف فارغ",
            f"{b['rich_origin']['count']} من {b['rich_origin']['of']} منافسين يكتبون تفاصيل المنتج (المنشأ والمعالجة والتحميص).",
            f"{empty_desc} منتجات في البيانات المنظمة بلا وصف.", "seen", "medium")
    desc = home.get("description", "")
    if len(desc) < 50:
        add("meta_desc", "وصف الموقع في محركات البحث قصير أو مفقود",
            "الوصف الجيد (من 80 إلى 160 حرفًا) يحسّن مظهر المتجر في نتائج البحث.",
            f"طول الوصف الحالي: {len(desc)} حرفًا.", "seen", "low")
    if not home.get("has_org_schema"):
        add("org_schema", "لا بيانات منظمة للمتجر (Organization)",
            "تساعد محركات البحث على فهم المتجر وإظهار شعاره ومعلوماته.",
            "لم نجد JSON-LD من نوع Organization أو WebSite.", "not_seen", "low")
    imgs, empty_alt = home.get("images_total", 0), home.get("empty_alt_images", 0)
    if imgs >= 5 and empty_alt / imgs > 0.5:
        add("alt_missing", "أغلب الصور بلا نص بديل",
            "النص البديل يفيد البحث وأصحاب القراءة الصوتية.",
            f"{empty_alt} من {imgs} صور في الصفحة الرئيسية.", "seen", "low")

    # الشحن
    th = None
    for _, _, s in pages:
        if s.get("free_shipping_threshold"):
            th = s["free_shipping_threshold"]
            break
    if th:
        lo, hi = min(BENCH["shipping_thresholds"]), max(BENCH["shipping_thresholds"])
        pos = "أقل من" if th < lo else ("أعلى من" if th > hi else "ضمن")
        add("ship_threshold", f"حد الشحن المجاني {th} ر.س",
            f"حدود المنافسين الفاحصة: {lo} إلى {hi} ر.س، فحدك {pos} نطاقهم. الحد وحده لا يقول إن كان مناسبًا: "
            "المهم أين يقع متوسط الطلب وكم طلبًا يقترب منه.",
            f"نص الشحن المجاني في الصفحة (الرقم {th}).", "seen", "medium",
            "توزيع قيمة الطلبات ونسبة من تقف طلباتهم تحت الحد بقليل")
    elif _any(pages, "free_shipping_text"):
        add("ship_no_amount", "شحن مجاني بلا مبلغ ظاهر",
            "ذكر الحد بوضوح (مثل «شحن مجاني فوق 200») يحفّز الزائر على إكمال السلة.",
            "نص شحن مجاني بلا رقم.", "seen", "medium")
    else:
        add("ship_none", "لا يظهر عرض شحن مجاني",
            f"{b['free_shipping']['count']} من {b['free_shipping']['of']} منافسين يعلنون حدًا للشحن المجاني. "
            "قد يكون الشحن المجاني مفعّلًا لكنه غير معلن.",
            f"لم نجد نص شحن مجاني في {n_pages} صفحات.", "not_seen", "medium",
            "نسبة الطلبات بشحن مجاني فعليًا وتأثيره على متوسط السلة")

    if not _any(pages, "delivery_time_text"):
        add("delivery_time", "لا يظهر وعد توصيل بمدة محددة",
            "لم نجد عند أي منافس مدة توصيل مكتوبة، فكتابتها (حسب المدينة) فرصة تميّز.",
            "لا نص «خلال X أيام/ساعات» في الصفحات المقروءة.", "idea", "medium")

    # الاشتراك والتكرار
    if not _any(pages, "subscription_text"):
        add("subscription", "لا يظهر اشتراك للتجديد الدوري",
            "زد توفر ميزة اشتراكات، ولم نجد أي متجر من المتاجر الفاحصة يعرضها. للمنتجات الاستهلاكية يمكن أن تكون فرصة، لكنها تحتاج اختبارًا.",
            "لا نص اشتراك في الصفحات المقروءة.", "idea", "medium",
            "فاصل إعادة الشراء الفعلي: هل يتكرر الطلب بانتظام")
    if not _any(pages, "newsletter_text"):
        add("newsletter", "لا يظهر تسجيل للنشرة أو قائمة الخصم الأول",
            "التقاط البريد أو الجوال من الزائر الأول يعطي قناة مجانية للتواصل.",
            "لا نص نشرة بريدية في الصفحات المقروءة.", "not_seen", "low")

    # الإثبات الاجتماعي
    if not _any(pages, "sold_counter_text"):
        add("sold_counter", "لا عداد مبيعات على المنتجات",
            "بعض المنافسين يعرضون عدد المباع، ويعمل كإثبات اجتماعي مع المنتجات الجديدة.",
            "لا نص «تم بيع X» في الصفحات.", "idea", "low")

    # التتبع
    pix = _union(pages, "pixels")
    missing = [n for k, n in (("meta", "ميتا"), ("snap", "سناب"), ("tiktok", "تيك توك")) if k not in pix]
    if "ga" not in pix:
        add("no_ga", "لا يظهر تتبع جوجل أناليتكس أو GTM",
            "بدون تتبع لا يمكن قياس مصدر الزيارات وأثر التجارب.",
            "لم نجد سكربت جوجل في الصفحات المقروءة. قد يكون مفعّلًا من إعدادات المنصة.", "not_seen", "medium")
    if missing and pix:
        add("pixels_gap", "بعض بكسلات الإعلان غير ظاهرة: " + "، ".join(missing),
            "تفيد في الإعلانات وإعادة الاستهداف لو كنت تعلن في هذه المنصات.",
            "الظاهر في الصفحة: " + "، ".join(sorted(pix)) + ". قد تُحمَّل بكسلات أخرى بجافاسكربت ولا يراها الفحص.", "not_seen", "low")

    if not home.get("whatsapp_link"):
        add("whatsapp", "لا رابط واتساب ظاهر",
            "واتساب أهم قناة تواصل مع العميل السعودي، ويحتاجه نبض أيضًا لأخذ موافقة التجارب.",
            "لا رابط واتساب في HTML الصفحة الرئيسية، وقد يُضاف بجافاسكربت.", "not_seen", "low")

    for f in out:  # "غير ظاهر" لا يكفي لحكم عالي الأثر
        if f["confidence"] == "not_seen" and f["impact"] == "high":
            f["impact"] = "medium"
    order = {"high": 0, "medium": 1, "low": 2}
    out.sort(key=lambda x: (order[x["impact"]], {"seen": 0, "not_seen": 1, "idea": 2}[x["confidence"]]))
    return out


def summarize(result):
    unreadable = result.get("home_text_len", 10**6) < 300 or result.get("home_html_len", 10**6) < 3000
    findings = [] if unreadable else analyze(result)
    pages = [p for p in result["pages"] if p[0] in ("home", "product")]
    return {
        "url": result["url"],
        "platform": result["platform"],
        "pages_read": len(pages),
        "pages_failed": len([p for p in result["pages"] if p[0] == "product_failed"]),
        "errors": [p[2].get("error", "") for p in result["pages"] if p[0] == "product_failed"][:2],
        "findings": findings,
        "unreadable": unreadable,
        "unreadable_note": ("الصفحة الرئيسية شبه فارغة في HTML، أي أن المتجر يبني محتواه بجافاسكربت. لا نستطيع الحكم دون متصفح حقيقي، ولهذا لا نعرض ملاحظات." if unreadable else ""),
        "limits": ["يعتمد الفحص على الصفحات العامة فقط. «غير ظاهر» لا يعني غير موجود.",
                   "لا يشغّل الفحص جافاسكربت: ما يُحمَّل بعد فتح الصفحة (قوائم منتجات وبعض البكسلات) قد لا يظهر له.",
                   "لا يرى الفحص المبيعات ولا العملاء ولا المخزون ولا الخصومات الفعلية: هذه تحتاج ربط المتجر.",
                   "المقارنة مع " + str(BENCH["n_peers"]) + " متاجر قهوة فقط، فلا تُعمَّم على قطاعات أخرى."],
        "benchmark_scope": BENCH["scope"],
    }




import os, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_last = {}
_HERE = os.path.dirname(os.path.abspath(__file__))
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

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            return self._send(200, INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
        self._send(404, json.dumps({"error": "غير موجود"}, ensure_ascii=False))

    def do_POST(self):
        if self.path != "/api/scan":
            return self._send(404, json.dumps({"error": "غير موجود"}, ensure_ascii=False))
        ip = self.client_address[0]
        now = time.time()
        if now - _last.get(ip, 0) < 3:
            return self._send(429, json.dumps({"error": "انتظر ثوانٍ ثم أعد المحاولة"}, ensure_ascii=False))
        _last[ip] = now
        try:
            n = min(int(self.headers.get("Content-Length", "0")), 4096)
            url = json.loads(self.rfile.read(n) or b"{}").get("url", "")
            normalize_url(url)
            res = summarize(scan(url))
            return self._send(200, json.dumps(res, ensure_ascii=False))
        except ValueError as e:
            return self._send(400, json.dumps({"error": str(e)}, ensure_ascii=False))
        except Exception as e:
            return self._send(502, json.dumps({"error": "تعذّر قراءة المتجر: " + str(e)[:150]}, ensure_ascii=False))

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    print(f"نبض يعمل على http://127.0.0.1:{port}")
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
