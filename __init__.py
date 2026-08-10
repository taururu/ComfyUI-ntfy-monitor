"""ComfyUI-ntfy-monitor: 実行完了・エラー・中断をntfyへ通知するサーバー側拡張。

ワークフローへ通知ノードを追加する必要はない。GUIノードは提供しない。
"""

import logging

logger = logging.getLogger("ComfyUI-ntfy-monitor")

NODE_CLASS_MAPPINGS = {}
NODE_DISPLAY_NAME_MAPPINGS = {}

try:
    from . import monitor

    monitor.install()
except Exception:
    # ここで例外が漏れるとComfyUI自体の起動を止めかねないため、最後の防波堤として握る。
    logger.exception("[ntfy-monitor] 初期化に失敗しました。通知監視なしでComfyUIを続行します。")
