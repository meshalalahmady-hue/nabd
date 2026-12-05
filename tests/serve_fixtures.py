"""يشغّل الواجهة على النسخ المحفوظة بلا إنترنت (للتجربة والصور). python3 tests/serve_fixtures.py"""
import os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE)); sys.path.insert(0, HERE)
import server as n
from fixture_fetch import fixture_fetch, fixture_api
from http.server import ThreadingHTTPServer
n._DATA = tempfile.mkdtemp()
_scan = n.scan
n.scan = lambda url, **kw: _scan(url, fetcher=fixture_fetch, api=fixture_api)
port = int(os.environ.get("PORT", "8099"))
print("http://127.0.0.1:%d" % port, flush=True)
ThreadingHTTPServer(("127.0.0.1", port), n.H).serve_forever()
