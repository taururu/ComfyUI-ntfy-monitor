import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _pkg import load_package  # noqa: E402

pkg = load_package()
config = pkg.config

ENV_KEY = config.ENV_CONFIG_PATH

VALID_DATA = {
    "enabled": True,
    "server": "https://ntfy.sh",
    "topic": "my-secret-topic",
    "token": "tok_123",
    "priority": "high",
    "notify_success": True,
    "notify_error": True,
    "notify_interrupted": True,
    "include_prompt_id": True,
    "timeout_seconds": 10,
    "allow_http": False,
    "instance_label": "RunPod",
}


class ConfigTestCase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self._orig_env = os.environ.get(ENV_KEY)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        if self._orig_env is None:
            os.environ.pop(ENV_KEY, None)
        else:
            os.environ[ENV_KEY] = self._orig_env

    def _write(self, data_or_text) -> Path:
        path = Path(self._tmpdir.name) / "ntfy-monitor.json"
        text = data_or_text if isinstance(data_or_text, str) else json.dumps(data_or_text)
        path.write_text(text, encoding="utf-8")
        os.environ[ENV_KEY] = str(path)
        return path

    def test_valid_json_loads(self):
        self._write(VALID_DATA)
        cfg = config.load_config()
        self.assertIsNotNone(cfg)
        self.assertEqual(cfg.server, "https://ntfy.sh")
        self.assertEqual(cfg.topic, "my-secret-topic")
        self.assertEqual(cfg.timeout_seconds, 10)

    def test_missing_file_returns_none(self):
        os.environ[ENV_KEY] = str(Path(self._tmpdir.name) / "does-not-exist.json")
        self.assertIsNone(config.load_config())

    def test_broken_json_returns_none(self):
        self._write("{not valid json")
        self.assertIsNone(config.load_config())

    def test_disabled_returns_none(self):
        data = dict(VALID_DATA, enabled=False)
        self._write(data)
        self.assertIsNone(config.load_config())

    def test_empty_topic_returns_none(self):
        data = dict(VALID_DATA, topic="")
        self._write(data)
        self.assertIsNone(config.load_config())

    def test_non_https_rejected_by_default(self):
        data = dict(VALID_DATA, server="http://ntfy.sh")
        self._write(data)
        self.assertIsNone(config.load_config())

    def test_non_https_allowed_with_flag(self):
        data = dict(VALID_DATA, server="http://ntfy.sh", allow_http=True)
        self._write(data)
        cfg = config.load_config()
        self.assertIsNotNone(cfg)
        self.assertEqual(cfg.server, "http://ntfy.sh")

    def test_timeout_seconds_is_clamped(self):
        data = dict(VALID_DATA, timeout_seconds=999)
        self._write(data)
        cfg = config.load_config()
        self.assertEqual(cfg.timeout_seconds, 60)

        data = dict(VALID_DATA, timeout_seconds=-5)
        self._write(data)
        cfg = config.load_config()
        self.assertEqual(cfg.timeout_seconds, 1)

    def test_boolean_strict_parsing(self):
        data = dict(VALID_DATA, notify_success="false", notify_error="true")
        self._write(data)
        cfg = config.load_config()
        self.assertFalse(cfg.notify_success)
        self.assertTrue(cfg.notify_error)

    def test_instance_label_defaults_to_empty_string(self):
        data = dict(VALID_DATA)
        data.pop("instance_label")
        self._write(data)
        cfg = config.load_config()
        self.assertEqual(cfg.instance_label, "")

    def test_instance_label_is_trimmed_and_length_limited(self):
        data = dict(VALID_DATA, instance_label="  " + ("x" * 100) + "  ")
        self._write(data)
        cfg = config.load_config()
        self.assertEqual(len(cfg.instance_label), 50)
        self.assertEqual(cfg.instance_label, "x" * 50)


class ConfigLocationTestCase(unittest.TestCase):
    def test_node_directory_file_takes_priority_over_user_directory(self):
        import tempfile
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(config, "_NODE_DIR", Path(tmp)), \
                mock.patch.dict("os.environ", {config.ENV_CONFIG_PATH: ""}):
            fallback = config.resolve_config_path()
            self.assertEqual(fallback.parent.name, ".secrets")

            local = Path(tmp) / config.CONFIG_FILENAME
            local.write_text("{}", encoding="utf-8")
            self.assertEqual(config.resolve_config_path(), local)


if __name__ == "__main__":
    unittest.main()
