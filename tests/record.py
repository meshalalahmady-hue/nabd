"""يسجّل صفحات المتاجر الحقيقية في fixtures (يحتاج إنترنت). الاستخدام: python3 tests/record.py"""
import hashlib, json, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server as n
from stores import STORES
D = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures")
idx = json.load(open(os.path.join(D, "index.json"), encoding="utf-8"))
n._check_public = lambda u: None  # داخل بيئة الاختبار: الـDNS يحله الوكيل

def rec(url):
    if url in idx:
        v = idx[url]; return open(os.path.join(D, v["file"]), encoding="utf-8").read(), v["final"]
    h, f = n.fetch(url)
    k = re.sub(r"[^a-zA-Z0-9]+", "_", url)[:60] + "_" + hashlib.md5(url.encode()).hexdigest()[:6]
    open(os.path.join(D, k + ".html"), "w", encoding="utf-8").write(h)
    idx[url] = {"file": k + ".html", "final": f}
    return h, f

def rec_api(url, headers):
    k = url + "#" + headers.get("Store-Identifier", "")
    if k in idx:
        return json.load(open(os.path.join(D, idx[k]["file"]), encoding="utf-8"))
    d = n.fetch_api(url, headers)
    f = "api_" + hashlib.md5(k.encode()).hexdigest()[:10] + ".json"
    json.dump(d, open(os.path.join(D, f), "w", encoding="utf-8"), ensure_ascii=False)
    idx[k] = {"file": f, "final": url}
    return d

for s in STORES:
    try:
        r = n.scan(s["url"], fetcher=rec, api=rec_api)
        print(len([p for p in r["pages"] if p[0] == "product"]), "products", "catalog", {k:v for k,v in (r["catalog"] or {}).items() if k!="urls"}, s["url"])
    except Exception as e:
        print("ERR", s["url"], e)
json.dump(idx, open(os.path.join(D, "index.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=0)
