# SPDX-License-Identifier: Apache-2.0
"""tests/simulator/render/ 目录 conftest：把 tests/simulator/ 加入 sys.path 以便
子目录（render/optix/、test_selection.py）复用 render_testkit（FakeJpegRenderer /
make_render_state 等）。

同 webgl/ 子目录 conftest 的 sys.path.insert 先例（tests/AGENTS.md「共享替身收敛
testkit」）。
"""

import sys
from pathlib import Path

_SIMULATOR_TESTS = Path(__file__).resolve().parents[1]
if str(_SIMULATOR_TESTS) not in sys.path:
    sys.path.insert(0, str(_SIMULATOR_TESTS))
