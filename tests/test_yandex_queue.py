"""Offline workflow regression tests. Run with python3 tests/test_yandex_queue.py."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent
import time
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/yandex-indexing.yml"
BASE = "https://tennis2025.ru"
FIRST, SECOND = BASE + "/first", BASE + "/second"
QUEUE = Path("yandex_read_queue.json")


class FakePage:
    title = None

    def __init__(self, text, parser):
        self.text = text

    def find_all(self, kind, **kwargs):
        if kind == "a":
            return [{"href": url} for url in self.text.split()]
        if kind == "script":
            return [SimpleNamespace(get_text=lambda: '{"@type":"SportsEvent"}')]
        return []

    def select(self, selector):
        return self.find_all("a")

    def select_one(self, *args, **kwargs):
        return None

    find = select_one


class Reply:
    def __init__(self, url, status=200, headers=None, links=(FIRST, SECOND)):
        self.url = url
        self.status_code = status
        self.headers = headers or {}
        self.text = " ".join(links)
        self.content = f"<urlset><url><loc>{SECOND}</loc></url></urlset>".encode()

    def raise_for_status(self):
        if self.status_code >= 400:
            raise IOError("offline HTTP error")

    def json(self):
        return {"user_id": 1, "quota_remainder": 50, "task_id": "example"}


class QueueTests(TestCase):
    def setUp(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        _, marker, heredoc = workflow.partition("<<'PY'")
        self.assertTrue(marker, "Expected Python heredoc in the Yandex workflow")
        _, _, body = heredoc.partition("\n")
        source, terminator, _ = body.partition("\n          PY\n")
        self.assertTrue(terminator, "Expected closing PY marker in the Yandex workflow")
        self.source = compile(dedent(source), str(WORKFLOW), "exec")
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)
        self.now = 1000
        self.posts, self.reads = [], []
        self.status, self.headers = {}, {}
        self.api_status = 202
        self.links = [FIRST, SECOND]
        session = SimpleNamespace(headers={}, mount=lambda *a: None, get=self.site_get)
        requests = SimpleNamespace(Session=lambda: session, RequestException=IOError,
                                   post=self.submit, get=lambda url, **kw: Reply(url))
        modules = {
            "requests": requests,
            "requests.adapters": SimpleNamespace(HTTPAdapter=lambda **kw: None),
            "urllib3.util.retry": SimpleNamespace(Retry=lambda **kw: None),
            "bs4": SimpleNamespace(BeautifulSoup=FakePage),
        }
        for p in (patch.dict(sys.modules, modules),
                  patch.dict(os.environ, {"YANDEX_OAUTH_TOKEN": "offline"}, clear=True),
                  patch.object(time, "time", lambda: self.now),
                  patch.object(time, "sleep", lambda _: None),
                  patch("socket.socket.connect", side_effect=AssertionError("network disabled"))):
            self.addCleanup(p.stop)
            p.start()

    def site_get(self, url, **kwargs):
        self.reads.append(url)
        if self.status.get(url) == "timeout":
            raise TimeoutError("offline timeout")
        return Reply(url, self.status.get(url, 200), self.headers.get(url), self.links)

    def submit(self, url, **kwargs):
        self.posts.append(kwargs["json"]["url"])
        return Reply(url, self.api_status)

    def cycle(self, expected=0):
        self.reads.clear()
        output = StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as exc:
            exec(self.source, {})
        self.assertEqual(exc.exception.code, expected, output.getvalue())
        return json.loads(QUEUE.read_text()) if QUEUE.exists() else {}

    def test_isolation_cooldown_rotation_and_deduplication(self):
        self.status[FIRST] = 403
        self.assertIn(FIRST, self.cycle())
        self.assertEqual(self.reads.count(FIRST), 2)
        self.assertNotIn(FIRST, self.posts)
        self.assertIn(SECOND, self.posts)
        self.cycle()
        self.assertNotIn(FIRST, self.reads)
        self.now += 180
        self.links.remove(FIRST)
        self.status.clear()
        self.assertFalse(self.cycle())
        self.links.append(FIRST)
        self.cycle()
        self.assertEqual(self.posts.count(FIRST), 1)
        self.assertEqual(self.posts.count(SECOND), 1)

    def test_retry_after_and_persistent_failure(self):
        self.status[FIRST] = 456
        self.headers[FIRST] = {"Retry-After": "400"}
        self.assertIn(FIRST, self.cycle())
        self.assertEqual(self.reads.count(FIRST), 1)
        self.now += 200
        self.cycle()
        self.assertNotIn(FIRST, self.reads)
        self.now += 300
        self.cycle()
        self.now += 500
        self.assertEqual(self.cycle(1)[FIRST]["attempts"], 3)
        self.status.clear()
        self.now += 500
        self.assertFalse(self.cycle())
        self.assertEqual(self.posts.count(FIRST), 1)

    def test_sitemap_fallback(self):
        self.status[BASE] = 456
        self.assertIn(BASE + "/", self.cycle())
        self.assertIn(SECOND, self.posts)
        self.status.clear()
        self.now += 500
        self.assertFalse(self.cycle())

    def test_denied_api_is_a_hard_failure(self):
        self.api_status = 403
        self.assertFalse(self.cycle(1))
        self.assertEqual(len(self.posts), 1)

    def test_already_accepted_page_not_resent_after_timeout(self):
        self.cycle()
        self.status[FIRST] = "timeout"
        self.assertEqual(self.cycle()[FIRST]["status"], "transport")
        self.now += 500
        self.status.clear()
        self.assertFalse(self.cycle())
        self.assertEqual(self.posts.count(FIRST), 1)

    def test_missing_sources_cannot_pass(self):
        self.status.update({BASE: 456, BASE + "/sitemap.xml": 503})
        saved = self.cycle("No schedule or sitemap URLs available")
        self.assertEqual(set(saved), {BASE + "/", BASE + "/sitemap.xml"})
        self.assertFalse(self.posts)

    def test_no_untrusted_queue_entries(self):
        entry = {"https://example.invalid/page": {"attempts": 1, "after": 0}}
        QUEUE.write_text(json.dumps(entry))
        self.assertEqual(self.cycle("Invalid Yandex pending read queue; preserving original"), entry)
        self.assertFalse(self.reads or self.posts)


if __name__ == "__main__":
    main()
