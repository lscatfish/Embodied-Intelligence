# SPDX-License-Identifier: Apache-2.0
"""render/webgl 测试目录 conftest：把 tests/simulator/ 加入 sys.path 以便复用
render_testkit（FakeJpegRenderer / webgl_available / start_panel_server）。

同 calibration 跨目录复用 step_testkit 的 sys.path.insert 先例
（tests/AGENTS.md「共享替身收敛 testkit」）。
"""

import sys
from pathlib import Path

_SIMULATOR_TESTS = Path(__file__).resolve().parents[2]
if str(_SIMULATOR_TESTS) not in sys.path:
    sys.path.insert(0, str(_SIMULATOR_TESTS))
