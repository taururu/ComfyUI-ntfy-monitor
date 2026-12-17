"""ntfy通知設定の読込・検証。

設定値（server, topic, token など）は一切ログへ出さない。
無効・未設定・壊れている場合は load_config() が None を返し、
呼び出し側（monitor.py）はそのまま通知を無効化してComfyUIを通常起動させる。
"""

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("ComfyUI-ntfy-monitor")

ENV_CONFIG_PATH = "COMFYUI_NTFY_CONFIG"
CONFIG_FILENAME = "ntfy-monitor.json"
DEFAULT_CONFIG_SUBPATH = (".secrets", CONFIG_FILENAME)
_NODE_DIR = Path(__file__).resolve().parent

_MIN_TIMEOUT_SECONDS = 1
_MAX_TIMEOUT_SECONDS = 60
_DEFAULT_TIMEOUT_SECONDS = 10
_MAX_LABEL_LENGTH = 50

_warned_reasons = set()


def _warn_once(key: str, message: str) -> None:
    """同じ理由の警告は起動あたり一度だけ出す。秘密値は引数に含めないこと。"""
    if key in _warned_reasons:
        return
    _warned_reasons.add(key)
    logger.warning("[ntfy-monitor] %s", message)


@dataclass(frozen=True)
class NtfyConfig:
    server: str
    topic: str
    token: str
    priority: str
    notify_success: bool
    notify_error: bool
    notify_interrupted: bool
    include_prompt_id: bool
    timeout_seconds: int
    allow_http: bool
    instance_label: str
    min_duration_seconds: int = 0


def _resolve_user_directory() -> Path:
    try:
        import folder_paths  # ComfyUI本体が提供するモジュール

        return Path(folder_paths.get_user_directory())
    except Exception:
        # ComfyUI本体から取得できない場合は、このファイルの配置から推定する。
        # 想定配置: <ComfyUI>/custom_nodes/ComfyUI-ntfy-monitor/config.py
        return Path(__file__).resolve().parent.parent.parent / "user"


def resolve_config_path() -> Path:
    env_path = os.environ.get(ENV_CONFIG_PATH, "").strip()
    if env_path:
        return Path(env_path).expanduser()
    local_path = _NODE_DIR / CONFIG_FILENAME
    if local_path.is_file():
        return local_path
    # 直下に無ければ従来の場所を読む（RunPodのノートブックはこちらに生成する）
    return _resolve_user_directory().joinpath(*DEFAULT_CONFIG_SUBPATH)


def config_file_exists() -> bool:
    """設定ファイルが存在するか。enabled=falseでも、後からオンにできるよう監視を組み込む判断に使う。"""
    try:
        return resolve_config_path().is_file()
    except OSError:
        return False


def _coerce_bool(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off"):
            return False
    return default


def _coerce_timeout(value) -> int:
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        seconds = _DEFAULT_TIMEOUT_SECONDS
    return max(_MIN_TIMEOUT_SECONDS, min(_MAX_TIMEOUT_SECONDS, seconds))


def _coerce_min_duration(value) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def load_config():
    """設定ファイルを読み込み、有効な場合だけNtfyConfigを返す。無効時はNone。"""
    path = resolve_config_path()

    if not path.exists():
        _warn_once("missing", f"設定ファイルが見つからないため通知を無効化します: {path}")
        return None

    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError:
        _warn_once("unreadable", "設定ファイルを読み込めないため通知を無効化します。")
        return None

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        _warn_once("invalid_json", "設定ファイルのJSONが不正なため通知を無効化します。")
        return None

    if not isinstance(data, dict):
        _warn_once("invalid_format", "設定ファイルの形式が不正なため通知を無効化します。")
        return None

    if not _coerce_bool(data.get("enabled", False), False):
        return None

    server = str(data.get("server", "") or "").strip()
    topic = str(data.get("topic", "") or "").strip()

    if not server or not topic:
        _warn_once("missing_fields", "serverまたはtopicが未設定のため通知を無効化します。")
        return None

    allow_http = _coerce_bool(data.get("allow_http", False), False)
    server_lower = server.lower()
    is_https = server_lower.startswith("https://")
    is_allowed_http = allow_http and server_lower.startswith("http://")
    if not is_https and not is_allowed_http:
        _warn_once(
            "not_https",
            "serverがHTTPS以外のため通知を無効化します（allow_httpが有効でHTTPを許可している場合を除く）。",
        )
        return None

    return NtfyConfig(
        server=server,
        topic=topic,
        token=str(data.get("token", "") or ""),
        priority=str(data.get("priority", "") or "default"),
        notify_success=_coerce_bool(data.get("notify_success", True), True),
        notify_error=_coerce_bool(data.get("notify_error", True), True),
        notify_interrupted=_coerce_bool(data.get("notify_interrupted", True), True),
        include_prompt_id=_coerce_bool(data.get("include_prompt_id", True), True),
        timeout_seconds=_coerce_timeout(data.get("timeout_seconds", _DEFAULT_TIMEOUT_SECONDS)),
        allow_http=allow_http,
        instance_label=str(data.get("instance_label", "") or "").strip()[:_MAX_LABEL_LENGTH],
        min_duration_seconds=_coerce_min_duration(data.get("min_duration_seconds", 0)),
    )
