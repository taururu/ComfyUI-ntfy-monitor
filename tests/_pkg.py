"""テスト用ヘルパー。

ComfyUI本体がない環境でも config.py / ntfy_client.py / monitor.py を
単体テストできるよう、パッケージの__init__.py（副作用でmonitor.install()を呼ぶ）を
経由せずに、相対import (`from . import config`) が動く疑似パッケージとして読み込む。
"""

import importlib.util
import sys
import types
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PACKAGE_NAME = "_ntfy_monitor_under_test"

_MODULE_NAMES = ("config", "ntfy_client", "monitor")


def load_package():
    if PACKAGE_NAME in sys.modules:
        return sys.modules[PACKAGE_NAME]

    pkg = types.ModuleType(PACKAGE_NAME)
    pkg.__path__ = [str(REPO_ROOT)]
    sys.modules[PACKAGE_NAME] = pkg

    for name in _MODULE_NAMES:
        full_name = f"{PACKAGE_NAME}.{name}"
        spec = importlib.util.spec_from_file_location(full_name, REPO_ROOT / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        module.__package__ = PACKAGE_NAME
        sys.modules[full_name] = module
        spec.loader.exec_module(module)
        setattr(pkg, name, module)

    return pkg
