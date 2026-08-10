"""ntfyへのHTTP送信。Python標準ライブラリのみで実装し、追加依存を持たない。

topic・token・完全な通知URL・レスポンス本文は一切ログへ出さない。
送信失敗はここで完結させ、例外を呼び出し側へ伝播させない。
"""

import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from email.header import Header

logger = logging.getLogger("ComfyUI-ntfy-monitor")

# 初回送信 + 最大2回の再試行
_MAX_ATTEMPTS = 3
_BACKOFF_BASE_SECONDS = 0.5


def _build_url(server: str, topic: str) -> str:
    return f"{server.rstrip('/')}/{urllib.parse.quote(topic, safe='')}"


def _encode_header_value(value: str) -> str:
    """非ASCII文字を含むヘッダー値をRFC 2047形式へ変換する。

    ntfyはUTF-8ヘッダーを受け付けるが、Pythonのhttp.clientはstrヘッダーを
    latin-1として扱うため、日本語などを含む値はそのままだと送信時に
    UnicodeEncodeErrorになる。RFC 2047でエンコードすることで安全に送る。
    """
    try:
        value.encode("ascii")
        return value
    except UnicodeEncodeError:
        # Header.encode()（str()ではない）でRFC 2047のASCII表現を得る。
        return Header(value, "utf-8").encode()


def send(config, title: str, body: str, tags: str, priority: str = None) -> bool:
    """ntfyへ通知を送信する。成功したらTrue、失敗したらFalseを返す。

    例外は内部で処理し、呼び出し側（バックグラウンドワーカー）を
    失敗させない。
    """
    url = _build_url(config.server, config.topic)

    headers = {
        "Title": _encode_header_value(title),
        "Priority": str(priority or config.priority),
        "Tags": tags,
        "Content-Type": "text/plain; charset=utf-8",
    }
    if config.token:
        headers["Authorization"] = f"Bearer {config.token}"

    data = body.encode("utf-8")

    last_error_kind = None
    for attempt in range(_MAX_ATTEMPTS):
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=config.timeout_seconds) as response:
                response.read()
                if 200 <= response.status < 300:
                    return True
                last_error_kind = f"HTTPステータス {response.status}"
        except urllib.error.HTTPError as exc:
            last_error_kind = f"HTTPステータス {exc.code}"
        except Exception as exc:
            last_error_kind = type(exc).__name__

        if attempt < _MAX_ATTEMPTS - 1:
            time.sleep(_BACKOFF_BASE_SECONDS * (2 ** attempt))

    logger.warning("[ntfy-monitor] 通知の送信に失敗しました（%s）", last_error_kind)
    return False
