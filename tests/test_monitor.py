import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _pkg import load_package  # noqa: E402

pkg = load_package()
monitor = pkg.monitor
config = pkg.config


def _cfg(**overrides):
    base = dict(
        server="https://ntfy.sh",
        topic="t",
        token="",
        priority="high",
        notify_success=True,
        notify_error=True,
        notify_interrupted=True,
        include_prompt_id=True,
        timeout_seconds=10,
        allow_http=False,
        instance_label="",
    )
    base.update(overrides)
    return config.NtfyConfig(**base)


def _drain(q):
    while not q.empty():
        q.get_nowait()


class ObserveEventTestCase(unittest.TestCase):
    def setUp(self):
        monitor._start_times.clear()
        monitor._notified.clear()
        _drain(monitor._send_queue)

    def test_duration_calculated_from_start_to_success(self):
        cfg = _cfg()
        monitor._observe_event(cfg, "execution_start", {"prompt_id": "abc12345"})
        monitor._observe_event(cfg, "execution_success", {"prompt_id": "abc12345"})

        job = monitor._send_queue.get_nowait()
        self.assertIn("Prompt ID: abc12345", job["body"])
        self.assertIn("所要時間", job["body"])
        self.assertEqual(job["title"], "ComfyUI 生成完了")

    def test_missing_start_event_skips_duration_without_error(self):
        cfg = _cfg()
        monitor._observe_event(cfg, "execution_success", {"prompt_id": "no-start"})
        job = monitor._send_queue.get_nowait()
        self.assertNotIn("所要時間", job["body"])

    def test_duplicate_terminal_event_notifies_once(self):
        cfg = _cfg()
        data = {"prompt_id": "dup-1"}
        monitor._observe_event(cfg, "execution_success", data)
        monitor._observe_event(cfg, "execution_success", data)
        self.assertEqual(monitor._send_queue.qsize(), 1)

    def test_missing_optional_keys_does_not_raise(self):
        cfg = _cfg()
        monitor._observe_event(cfg, "execution_error", {"prompt_id": "err-1"})
        job = monitor._send_queue.get_nowait()
        self.assertEqual(job["title"], "ComfyUI 生成エラー")

    def test_long_exception_message_is_truncated_to_one_line(self):
        cfg = _cfg()
        long_message = "line1\nline2\n" + ("x" * 400)
        monitor._observe_event(
            cfg,
            "execution_error",
            {
                "prompt_id": "err-2",
                "node_type": "KSampler",
                "node_id": 42,
                "exception_message": long_message,
            },
        )
        job = monitor._send_queue.get_nowait()
        content_line = next(line for line in job["body"].splitlines() if line.startswith("内容:"))
        self.assertNotIn("\n", content_line)
        self.assertLessEqual(len(content_line), len("内容: ") + 300)

    def test_disabled_notify_flag_skips_event(self):
        cfg = _cfg(notify_success=False)
        monitor._observe_event(cfg, "execution_success", {"prompt_id": "skip-1"})
        self.assertEqual(monitor._send_queue.qsize(), 0)

    def test_topic_and_token_never_appear_in_body(self):
        cfg = _cfg(topic="super-secret-topic", token="super-secret-token")
        monitor._observe_event(cfg, "execution_success", {"prompt_id": "sec-1"})
        job = monitor._send_queue.get_nowait()
        self.assertNotIn("super-secret-topic", job["body"])
        self.assertNotIn("super-secret-token", job["body"])

    def test_include_prompt_id_false_omits_line(self):
        cfg = _cfg(include_prompt_id=False)
        monitor._observe_event(cfg, "execution_success", {"prompt_id": "hide-me"})
        job = monitor._send_queue.get_nowait()
        self.assertNotIn("hide-me", job["body"])

    def test_instance_label_is_prefixed_to_title(self):
        cfg = _cfg(instance_label="RunPod")
        monitor._observe_event(cfg, "execution_success", {"prompt_id": "label-1"})
        job = monitor._send_queue.get_nowait()
        self.assertEqual(job["title"], "[RunPod] ComfyUI 生成完了")

    def test_empty_instance_label_leaves_title_unchanged(self):
        cfg = _cfg(instance_label="")
        monitor._observe_event(cfg, "execution_success", {"prompt_id": "label-2"})
        job = monitor._send_queue.get_nowait()
        self.assertEqual(job["title"], "ComfyUI 生成完了")


class FilterTestCase(unittest.TestCase):
    def setUp(self):
        monitor._start_times.clear()
        monitor._notified.clear()
        monitor._overrides.clear()
        _drain(monitor._send_queue)

    def _run(self, event, seconds, title=None, node_type="Note"):
        cfg = _cfg(min_duration_seconds=60)
        nodes = [] if title is None else [{"type": node_type, "title": title}]
        item = (0, "p1", {}, {"extra_pnginfo": {"workflow": {"nodes": nodes}}}, [])
        server = types.ModuleType("server")
        server.PromptServer = types.SimpleNamespace(instance=types.SimpleNamespace(
            prompt_queue=types.SimpleNamespace(currently_running={0: item})))
        with mock.patch.dict(sys.modules, {"server": server}), \
                mock.patch.object(config, "load_config", return_value=cfg), \
                mock.patch.object(monitor.time, "monotonic", side_effect=[0.0, seconds]):
            monitor._handle_event("execution_start", {"prompt_id": "p1"})
            monitor._handle_event(event, {"prompt_id": "p1"})
        return monitor._send_queue.qsize()

    def test_short_success_is_skipped(self):
        self.assertEqual(self._run("execution_success", 59.0), 0)

    def test_long_success_is_notified(self):
        self.assertEqual(self._run("execution_success", 60.0), 1)

    def test_short_error_is_notified(self):
        self.assertEqual(self._run("execution_error", 1.0), 1)

    def test_note_on_overrides_duration(self):
        self.assertEqual(self._run("execution_success", 1.0, "ntfy:on"), 1)

    def test_note_off_suppresses_error(self):
        self.assertEqual(self._run("execution_error", 100.0, "ntfy:off", "MarkdownNote"), 0)

    def test_title_on_other_node_type_is_ignored(self):
        self.assertEqual(self._run("execution_success", 1.0, "ntfy:on", "KSampler"), 0)


class InstallHookTestCase(unittest.TestCase):
    def setUp(self):
        monitor._start_times.clear()
        monitor._notified.clear()
        _drain(monitor._send_queue)
        # テストでは実スレッドを起動させない
        monitor._worker_started = True

    def _fake_server_module(self, instance):
        fake_module = types.ModuleType("server")

        class PromptServer:
            pass

        PromptServer.instance = instance
        fake_module.PromptServer = PromptServer
        return fake_module

    def test_original_send_sync_called_exactly_once_with_same_args(self):
        calls = []

        class FakeInstance:
            def send_sync(self, event, data, sid=None):
                calls.append((event, data, sid))
                return "original-return-value"

        instance = FakeInstance()
        fake_module = self._fake_server_module(instance)

        with mock.patch.dict(sys.modules, {"server": fake_module}), \
                mock.patch.object(config, "load_config", return_value=_cfg()):
            monitor._install()
            result = instance.send_sync("execution_success", {"prompt_id": "hook-1"}, "sid-1")

        self.assertEqual(result, "original-return-value")
        self.assertEqual(calls, [("execution_success", {"prompt_id": "hook-1"}, "sid-1")])
        self.assertEqual(monitor._send_queue.qsize(), 1)

    def test_double_install_does_not_double_wrap(self):
        class FakeInstance:
            def send_sync(self, event, data, sid=None):
                return None

        instance = FakeInstance()
        fake_module = self._fake_server_module(instance)

        with mock.patch.dict(sys.modules, {"server": fake_module}), \
                mock.patch.object(config, "load_config", return_value=_cfg()):
            monitor._install()
            first_wrapped = instance.send_sync
            monitor._install()
            second_wrapped = instance.send_sync

        self.assertIs(first_wrapped, second_wrapped)

    def test_notification_exception_does_not_break_original_call(self):
        class FakeInstance:
            def send_sync(self, event, data, sid=None):
                return "still-works"

        instance = FakeInstance()
        fake_module = self._fake_server_module(instance)

        with mock.patch.dict(sys.modules, {"server": fake_module}), \
                mock.patch.object(config, "load_config", return_value=_cfg()), \
                mock.patch.object(monitor, "_observe_event", side_effect=RuntimeError("boom")):
            monitor._install()
            result = instance.send_sync("execution_success", {"prompt_id": "x"}, None)

        self.assertEqual(result, "still-works")

    def test_toggle_takes_effect_without_restart(self):
        class FakeInstance:
            def send_sync(self, event, data, sid=None):
                return None

        instance = FakeInstance()
        fake_module = self._fake_server_module(instance)
        loaded = [_cfg()]

        with mock.patch.dict(sys.modules, {"server": fake_module}), \
                mock.patch.object(config, "load_config", side_effect=lambda: loaded[0]):
            monitor._install()

            loaded[0] = None  # enabled=false に書き換えた状態
            instance.send_sync("execution_success", {"prompt_id": "off-1"}, None)
            self.assertEqual(monitor._send_queue.qsize(), 0)

            loaded[0] = _cfg()  # enabled=true に戻した状態
            instance.send_sync("execution_success", {"prompt_id": "on-1"}, None)
            self.assertEqual(monitor._send_queue.qsize(), 1)

    def test_hook_installed_when_disabled_but_config_file_exists(self):
        class FakeInstance:
            def send_sync(self, event, data, sid=None):
                return None

        instance = FakeInstance()
        fake_module = self._fake_server_module(instance)

        with mock.patch.dict(sys.modules, {"server": fake_module}), \
                mock.patch.object(config, "load_config", return_value=None), \
                mock.patch.object(config, "config_file_exists", return_value=True):
            monitor._install()

        self.assertTrue(getattr(instance.send_sync, monitor._WRAPPED_MARKER, False))

    def test_install_is_noop_when_config_disabled(self):
        class FakeInstance:
            def send_sync(self, event, data, sid=None):
                return None

        instance = FakeInstance()
        fake_module = self._fake_server_module(instance)
        original = instance.send_sync

        with mock.patch.dict(sys.modules, {"server": fake_module}), \
                mock.patch.object(config, "load_config", return_value=None):
            monitor.install()  # 例外を投げず、公開APIとしてそのまま呼べることも確認する

        # 未パッチ時、bound methodはアクセスの度に新しいオブジェクトになるためassertEqualで比較する。
        self.assertEqual(instance.send_sync, original)


if __name__ == "__main__":
    unittest.main()
