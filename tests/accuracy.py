"""يقيس دقة الإشارات الأساسية مقابل الحقيقة (ما يراه العميل فعلًا في متصفح جوال).
الاستخدام: python3 tests/accuracy.py [مسار نسخة v1 للمقارنة]"""
import importlib.util, json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE)); sys.path.insert(0, HERE)
import server as v2
from fixture_fetch import fixture_fetch, fixture_api
from stores import STORES

TRUTH = {t["url"]: t for t in json.load(open(os.path.join(HERE, "truth.json"), encoding="utf-8"))}
CORR = json.load(open(os.path.join(HERE, "truth_corrections.json"), encoding="utf-8"))
SIGNALS = ["bnpl", "whatsapp", "ratings", "free_ship", "trust"]
AR = {"bnpl": "التقسيط", "whatsapp": "واتساب", "ratings": "التقييمات", "free_ship": "الشحن المجاني", "trust": "التوثيق"}


def truth_of(t):
    pages = [t["home"]] + ([t["product"]] if t.get("product") else [])
    a = lambda k: any(p.get(k) for p in pages)
    out = {"bnpl": a("tabby") or a("tamara"), "whatsapp": a("whatsapp"), "ratings": a("stars"),
           "free_ship": a("free_ship"), "trust": a("trust")}
    for k, v in CORR.get(t["url"], {}).items():
        if not k.startswith("_"):
            out[k] = v[0]
    return out


def v2_pred(url):
    s = v2.summarize(v2.scan(url, fetcher=fixture_fetch, api=fixture_api), use_ai=False, save_pulse=False)
    if s["unreadable"]:
        return None, s
    g = s["signals"]
    return {"bnpl": bool(g["bnpl_enabled"] or g["bnpl_visible"]), "whatsapp": g["whatsapp"],
            "ratings": g["ratings"] or g["reviews_text"], "free_ship": g["free_shipping"], "trust": bool(g["trust"])}, s


def v1_pred(mod, url, keep_path):
    if keep_path:
        mod.normalize_url = lambda u: v2.normalize_url(u)
    try:
        s = mod.summarize(mod.scan(url, fetcher=fixture_fetch))
    except Exception as e:
        return "error", str(e)[:60]
    if s["unreadable"]:
        return None, s
    ids = {f["id"] for f in s["findings"]}
    return {"bnpl": "bnpl_none" not in ids, "whatsapp": "whatsapp" not in ids,
            "ratings": "ratings_none" not in ids, "free_ship": "ship_none" not in ids, "trust": None}, s


def score(preds):
    ok = tot = 0
    per = {k: [0, 0] for k in SIGNALS}
    for url, p in preds.items():
        if not isinstance(p, dict) or "_exclude" in CORR.get(url, {}):
            continue
        tr = truth_of(TRUTH[url])
        for k in SIGNALS:
            if p.get(k) is None:
                continue
            per[k][1] += 1; tot += 1
            if p[k] == tr[k]:
                per[k][0] += 1; ok += 1
    return ok, tot, per


def main():
    out = {"v2": {}, "rows": []}
    p2 = {}
    for st in STORES:
        p, s = v2_pred(st["url"])
        p2[st["url"]] = p
        out["rows"].append({"url": st["url"], "truth": truth_of(TRUTH[st["url"]]), "v2": p,
                            "status": s["status"]["kind"], "sector": s["sector"]["key"], "sector_expected": st["sector"],
                            "score": (s["score"] or {}).get("value"), "findings": [f["id"] for f in s["findings"]]})
    ok, tot, per = score(p2)
    out["v2"] = {"ok": ok, "total": tot, "per": per}
    sec_ok = sum(1 for r in out["rows"] if r["sector_expected"] and r["sector"] == r["sector_expected"])
    sec_n = sum(1 for r in out["rows"] if r["sector_expected"])
    out["sector"] = [sec_ok, sec_n]
    closed_ok = sum(1 for st, r in zip(STORES, out["rows"]) if st.get("status") == "closed" and r["status"] == "closed")
    out["closed"] = [closed_ok, sum(1 for st in STORES if st.get("status") == "closed")]
    if len(sys.argv) > 1:
        spec = importlib.util.spec_from_file_location("v1", sys.argv[1])
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
        prod = {st["url"]: v1_pred(m, st["url"], False)[0] for st in STORES}
        out["v1_production_errors"] = sum(1 for v in prod.values() if v == "error")
        spec.loader.exec_module(m)
        fixed = {st["url"]: v1_pred(m, st["url"], True)[0] for st in STORES}
        ok1, tot1, per1 = score(fixed)
        out["v1_pathfix"] = {"ok": ok1, "total": tot1, "per": per1}
        for r in out["rows"]:
            r["v1"] = fixed[r["url"]] if isinstance(fixed[r["url"]], dict) else fixed[r["url"]]
    json.dump(out, open(os.path.join(HERE, "accuracy_result.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"v2: {ok}/{tot} إشارة صحيحة ({100*ok//max(tot,1)}%)")
    for k in SIGNALS:
        print(f"   {AR[k]}: {per[k][0]}/{per[k][1]}")
    print(f"القطاع: {sec_ok}/{sec_n}   المتاجر المغلقة: {out['closed'][0]}/{out['closed'][1]}")
    if "v1_pathfix" in out:
        print(f"v1 في الإنتاج: {out['v1_production_errors']} من {len(STORES)} متاجر تعطي خطأ")
        v = out["v1_pathfix"]
        print(f"v1 بعد إصلاح الرابط: {v['ok']}/{v['total']} ({100*v['ok']//max(v['total'],1)}%)")
        for k in SIGNALS:
            print(f"   {AR[k]}: {v['per'][k][0]}/{v['per'][k][1]}")
    print("\nالمتجر | الحقيقة ← v2 (الأخطاء)")
    for r in out["rows"]:
        if isinstance(r["v2"], dict):
            bad = [AR[k] + (" (فاتنا)" if r["truth"][k] else " (زيادة)") for k in SIGNALS if r["v2"][k] != r["truth"][k]]
            print(r["url"][-24:].ljust(24), r["sector"], r["score"], "|", "، ".join(bad) or "كلها صحيحة")
        else:
            print(r["url"][-24:].ljust(24), r["status"])


if __name__ == "__main__":
    main()
