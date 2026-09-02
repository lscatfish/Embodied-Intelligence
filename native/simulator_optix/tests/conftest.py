# SPDX-License-Identifier: Apache-2.0
"""native 测试引导：源码目录仅作兜底（追加到 sys.path 尾部）。

纯 Python 部分（profiles/desc）无 wheel 也可测；已安装 wheel 时 wheel 优先
（源码目录不含 `_native` 扩展，前置会破坏原生闸）。
"""

import sys
from pathlib import Path

_SOURCE_PYTHON = str(Path(__file__).resolve().parents[1] / "python")
if _SOURCE_PYTHON not in sys.path:
    sys.path.append(_SOURCE_PYTHON)
