"""يقرأ الصفحات من نسخ محفوظة (fixtures) بدل الإنترنت، حتى تكون الاختبارات ثابتة."""
import json, os, urllib.parse
D = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures")
IDX = json.load(open(os.path.join(D, "index.json"), encoding="utf-8"))

def _key(u):
    return urllib.parse.unquote(u).rstrip("/")

_BY = {_key(k): v for k, v in IDX.items()}

def fixture_fetch(url):
    v = _BY.get(_key(url))
    if not v:
        raise OSError("HTTP Error 404: not in fixtures")
    with open(os.path.join(D, v["file"]), encoding="utf-8") as f:
        return f.read(), v["final"]

def fixture_api(url, headers):
    k = url + "#" + headers.get("Store-Identifier", "")
    v = IDX.get(k)
    if not v:
        raise OSError("api not in fixtures")
    with open(os.path.join(D, v["file"]), encoding="utf-8") as f:
        return json.load(f)
