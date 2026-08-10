import logging
import sys
import types
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _pkg import load_package  # noqa: E402

pkg = load_package()
ntfy_client = pkg.ntfy_client


def _make_config(**overrides):
    base = dict(
        server="https://ntfy.sh",
        topic="super-secret-topic-value",
        token="super-secret-token-value",
        priority="high",
        timeout_seconds=10,
    )
    base.update(overrides)
    return types.SimpleNamespace(**base)


class _FakeResponse:
    def __init__(self, status=200):
        self.status = status

    def read(self):
        return b""

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class NtfyClientTestCase(unittest.TestCase):
    def test_send_success_uses_expected_url_and_headers(self):
        cfg = _make_config()
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["url"] = request.full_url
            captured["headers"] = dict(request.header_items())
            captured["timeout"] = timeout
            return _FakeResponse(200)

        with mock.patch.object(ntfy_client.urllib.request, "urlopen", side_effect=fake_urlopen):
            ok = ntfy_client.send(cfg, "Title", "Body", "white_check_mark")

        self.assertTrue(ok)
        self.assertEqual(captured["url"], f"https://ntfy.sh/{cfg.topic}")
        self.assertEqual(captured["timeout"], 10)
        self.assertIn("Authorization", captured["headers"])
        self.assertEqual(captured["headers"]["Authorization"], f"Bearer {cfg.token}")

    def test_non_ascii_title_is_rfc2047_encoded(self):
        cfg = _make_config()
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["headers"] = dict(request.header_items())
            return _FakeResponse(200)

        with mock.patch.object(ntfy_client.urllib.request, "urlopen", side_effect=fake_urlopen):
            ok = ntfy_client.send(cfg, "ComfyUI 生成完了", "本文", "white_check_mark")

        self.assertTrue(ok)
        title_header = captured["headers"]["Title"]
        title_header.encode("ascii")  # ASCII化されていなければここで例外になる
        self.assertTrue(title_header.startswith("=?utf-8?"))

    def test_retries_then_succeeds(self):
        cfg = _make_config()
        attempts = {"count": 0}

        def fake_urlopen(request, timeout=None):
            attempts["count"] += 1
            if attempts["count"] < 3:
                raise urllib.error.URLError("boom")
            return _FakeResponse(200)

        with mock.patch.object(ntfy_client.urllib.request, "urlopen", side_effect=fake_urlopen), \
                mock.patch.object(ntfy_client.time, "sleep"):
            ok = ntfy_client.send(cfg, "Title", "Body", "warning")

        self.assertTrue(ok)
        self.assertEqual(attempts["count"], 3)

    def test_gives_up_after_max_attempts(self):
        cfg = _make_config()
        attempts = {"count": 0}

        def fake_urlopen(request, timeout=None):
            attempts["count"] += 1
            raise urllib.error.URLError("boom")

        with mock.patch.object(ntfy_client.urllib.request, "urlopen", side_effect=fake_urlopen), \
                mock.patch.object(ntfy_client.time, "sleep"):
            ok = ntfy_client.send(cfg, "Title", "Body", "x")

        self.assertFalse(ok)
        self.assertEqual(attempts["count"], 3)

    def test_no_secret_values_in_logs_on_failure(self):
        cfg = _make_config()

        def fake_urlopen(request, timeout=None):
            raise urllib.error.URLError("boom")

        with mock.patch.object(ntfy_client.urllib.request, "urlopen", side_effect=fake_urlopen), \
                mock.patch.object(ntfy_client.time, "sleep"), \
                self.assertLogs(ntfy_client.logger, level="WARNING") as log_ctx:
            ntfy_client.send(cfg, "Title", "Body", "x")

        combined = "\n".join(log_ctx.output)
        self.assertNotIn(cfg.topic, combined)
        self.assertNotIn(cfg.token, combined)
        self.assertNotIn(cfg.server, combined)


if __name__ == "__main__":
    unittest.main()
