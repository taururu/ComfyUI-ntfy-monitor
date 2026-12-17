"""PromptServer.send_syncを安全にラップし、実行完了・エラー・中断をntfyへ通知する。

- ComfyUI本体のファイルは直接編集しない。
- 元のsend_syncは必ず一度だけ、元と同じ引数・戻り値で呼ぶ。
- 通知処理の例外は握りつぶし、ComfyUI本来の実行やWebSocket送信を失敗させない。
- HTTP送信は行わず、軽量なキューへ渡してバックグラウンドの単一ワーカーへ委譲する。
"""

import collections
import logging
import queue
import re
import threading
import time

from . import config as config_module
from . import ntfy_client

logger = logging.getLogger("ComfyUI-ntfy-monitor")

_WRAPPED_MARKER = "_ntfy_monitor_wrapped"

_TERMINAL_EVENTS = ("execution_success", "execution_error", "execution_interrupted")

_TITLES = {
    "execution_success": "ComfyUI 生成完了",
    "execution_error": "ComfyUI 生成エラー",
    "execution_interrupted": "ComfyUI 生成中断",
}

_TAGS = {
    "execution_success": "white_check_mark",
    "execution_error": "x",
    "execution_interrupted": "warning",
}

_NOTE_NODE_TYPES = ("Note", "MarkdownNote")
_MARKERS = {"ntfy:on": True, "ntfy:off": False}

_MAX_TRACKED_PROMPTS = 1000
_MAX_DEDUP_ENTRIES = 1000
_MAX_TEXT_LENGTH = 300

_state_lock = threading.Lock()
_start_times = collections.OrderedDict()  # prompt_id -> time.monotonic()
_notified = collections.OrderedDict()  # (prompt_id, event) -> True
_overrides = collections.OrderedDict()  # prompt_id -> True(ntfy:on) / False(ntfy:off)

_send_queue = queue.Queue()
_worker_lock = threading.Lock()
_worker_started = False

_install_warned = False


def install() -> None:
    """ComfyUI起動時に一度だけ呼ぶ。失敗してもComfyUIは通常起動する。"""
    try:
        _install()
    except Exception as exc:
        _warn_install_failure(exc)


def _warn_install_failure(exc: Exception) -> None:
    global _install_warned
    if _install_warned:
        return
    _install_warned = True
    logger.warning(
        "[ntfy-monitor] ComfyUIへのフック設定に失敗したため、通知監視を無効化します（%s）",
        type(exc).__name__,
    )


def _install() -> None:
    # enabled=falseで起動しても、設定ファイルがあれば監視を組み込む。
    # オンオフは通知のたびに設定ファイルを読み直して判断する（再起動不要）。
    if config_module.load_config() is None and not config_module.config_file_exists():
        return

    from server import PromptServer  # ComfyUI本体

    instance = getattr(PromptServer, "instance", None)
    if instance is None:
        raise RuntimeError("PromptServer.instance is not available yet")

    original_send_sync = instance.send_sync
    if getattr(original_send_sync, _WRAPPED_MARKER, False):
        # 既にこの拡張でラップ済み（多重ロードなど）。二重ラップしない。
        return

    def wrapped_send_sync(event, data, sid=None, _original=original_send_sync):
        try:
            _handle_event(event, data)
        except Exception:
            logger.exception("[ntfy-monitor] イベント処理中に例外が発生しました")
        return _original(event, data, sid)

    setattr(wrapped_send_sync, _WRAPPED_MARKER, True)
    instance.send_sync = wrapped_send_sync

    _ensure_worker_started()
    logger.info("[ntfy-monitor] ntfy通知監視を有効化しました")


def _ensure_worker_started() -> None:
    global _worker_started
    with _worker_lock:
        if _worker_started:
            return
        thread = threading.Thread(target=_worker_loop, name="ntfy-monitor-worker", daemon=True)
        thread.start()
        _worker_started = True


def _worker_loop() -> None:
    while True:
        job = _send_queue.get()
        try:
            ntfy_client.send(job["cfg"], job["title"], job["body"], job["tags"])
        except Exception:
            logger.exception("[ntfy-monitor] 通知送信ワーカーで例外が発生しました")


# ---- イベント観測 ----------------------------------------------------------

_last_enabled = None


def _handle_event(event, data) -> None:
    """関係するイベントだけ、設定ファイルを読み直してから処理する。

    progressなど頻繁に飛ぶイベントでは、ファイルを読まない。
    """
    if event != "execution_start" and event not in _TERMINAL_EVENTS:
        return

    if event == "execution_start" and isinstance(data, dict) and data.get("prompt_id") is not None:
        _record_override(data["prompt_id"])

    cfg = config_module.load_config()
    _log_enabled_change(cfg is not None)

    if cfg is None:
        # オフ中でも開始時刻は控え、途中でオンになっても所要時間を出せるようにする。
        if event == "execution_start" and isinstance(data, dict) and data.get("prompt_id") is not None:
            _record_start(data["prompt_id"])
        return

    _observe_event(cfg, event, data)


def _log_enabled_change(enabled: bool) -> None:
    global _last_enabled
    if _last_enabled is enabled:
        return
    previous = _last_enabled
    _last_enabled = enabled
    if previous is None and not enabled:
        return  # 起動直後からオフの場合は、既存の警告だけで十分
    logger.info("[ntfy-monitor] 通知を%sにしました", "オン" if enabled else "オフ")

def _observe_event(cfg, event, data) -> None:
    if not isinstance(data, dict):
        return

    prompt_id = data.get("prompt_id")
    if prompt_id is None:
        return

    if event == "execution_start":
        _record_start(prompt_id)
        return

    if event not in _TERMINAL_EVENTS or not _should_notify(cfg, event):
        return

    if not _mark_notified(prompt_id, event):
        return  # 同一prompt_id・同一終了種別は一度だけ

    duration_seconds = _pop_start(prompt_id)
    override = _pop_override(prompt_id)
    if not _passes_filter(cfg, event, duration_seconds, override):
        return

    job = _build_job(cfg, event, data, prompt_id, duration_seconds)
    _send_queue.put_nowait(job)


def _should_notify(cfg, event) -> bool:
    return {
        "execution_success": cfg.notify_success,
        "execution_error": cfg.notify_error,
        "execution_interrupted": cfg.notify_interrupted,
    }.get(event, False)


def _passes_filter(cfg, event, duration_seconds, override) -> bool:
    """メモノードの指定を最優先し、指定がなければ所要時間で判定する。

    エラーは短時間でも通知する。所要時間が分からない場合も、取りこぼさないよう通知する。
    """
    if override is not None:
        return override
    if event == "execution_error" or duration_seconds is None:
        return True
    return duration_seconds >= cfg.min_duration_seconds


def _find_override(workflow):
    """ワークフロー直下のメモノードのタイトルから指定を読む。両方あればoffを優先する。"""
    found = None
    for node in workflow.get("nodes") or []:
        if not isinstance(node, dict) or node.get("type") not in _NOTE_NODE_TYPES:
            continue
        marker = _MARKERS.get(str(node.get("title", "")).strip().lower())
        if marker is False:
            return False
        if marker is True:
            found = True
    return found


def _running_workflow(prompt_id):
    """実行中キューから、このprompt_idのワークフロー情報を取り出す。無ければNone。"""
    from server import PromptServer  # ComfyUI本体

    prompt_queue = PromptServer.instance.prompt_queue
    # 要素の並び: (number, prompt_id, prompt, extra_data, ...)
    for item in list(prompt_queue.currently_running.values()):
        if item[1] == prompt_id:
            return item[3]["extra_pnginfo"]["workflow"]
    return None


def _record_override(prompt_id) -> None:
    try:
        workflow = _running_workflow(prompt_id)
        override = None if workflow is None else _find_override(workflow)
    except Exception as exc:
        # 画面を使わない実行などではワークフロー情報が無い。指定なしとして扱う。
        logger.debug("[ntfy-monitor] メモの指定を読み取れませんでした（%s）", type(exc).__name__)
        return
    if override is None:
        return
    with _state_lock:
        _overrides[prompt_id] = override
        _overrides.move_to_end(prompt_id)
        while len(_overrides) > _MAX_TRACKED_PROMPTS:
            _overrides.popitem(last=False)


def _pop_override(prompt_id):
    with _state_lock:
        return _overrides.pop(prompt_id, None)


def _record_start(prompt_id) -> None:
    with _state_lock:
        _start_times[prompt_id] = time.monotonic()
        _start_times.move_to_end(prompt_id)
        while len(_start_times) > _MAX_TRACKED_PROMPTS:
            _start_times.popitem(last=False)


def _pop_start(prompt_id):
    with _state_lock:
        started_at = _start_times.pop(prompt_id, None)
    if started_at is None:
        return None
    return time.monotonic() - started_at


def _mark_notified(prompt_id, event) -> bool:
    """初回ならTrueを返し記録する。既に通知済みならFalseを返す。"""
    key = (prompt_id, event)
    with _state_lock:
        if key in _notified:
            return False
        _notified[key] = True
        _notified.move_to_end(key)
        while len(_notified) > _MAX_DEDUP_ENTRIES:
            _notified.popitem(last=False)
    return True


# ---- 通知本文の組み立て -----------------------------------------------------

def _format_duration(seconds: float) -> str:
    total_seconds = max(0, int(round(seconds)))
    minutes, secs = divmod(total_seconds, 60)
    return f"{minutes}分{secs:02d}秒"


def _sanitize_text(value, max_length: int = _MAX_TEXT_LENGTH) -> str:
    """スマートウォッチでも読める長さへ一行化・切り詰める。キー欠落でも例外にしない。"""
    if value is None:
        return ""
    text = re.sub(r"\s+", " ", str(value)).strip()
    if len(text) > max_length:
        text = text[: max_length - 1].rstrip() + "…"
    return text


def _build_job(cfg, event, data, prompt_id, duration_seconds):
    lines = []

    node_type = data.get("node_type")
    node_id = data.get("node_id")
    if event in ("execution_error", "execution_interrupted") and node_type is not None and node_id is not None:
        lines.append(f"ノード: {_sanitize_text(node_type, 100)}（ID {_sanitize_text(node_id, 50)}）")

    if event == "execution_error":
        exception_message = data.get("exception_message")
        if exception_message:
            lines.append(f"内容: {_sanitize_text(exception_message)}")

    if duration_seconds is not None:
        lines.append(f"所要時間: {_format_duration(duration_seconds)}")

    if cfg.include_prompt_id:
        lines.append(f"Prompt ID: {str(prompt_id)[:8]}")

    base_title = _TITLES[event]
    body = "\n".join(lines) if lines else base_title

    title = f"[{cfg.instance_label}] {base_title}" if cfg.instance_label else base_title

    return {
        "cfg": cfg,
        "title": title,
        "body": body,
        "tags": _TAGS[event],
    }
