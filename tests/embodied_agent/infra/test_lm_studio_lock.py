# SPDX-License-Identifier: Apache-2.0
"""跨进程会话锁单测：LM Studio 跨 worker 互斥（issue #365：互斥、stale 自愈、
离线零成本）+ render_gpu 机器级锁 fixture 持锁语义（issue #1180）。

锁本体在 `tests/conftest.py`（`_file_lock` / `lm_studio_online` /
`render_gpu_machine_lock` fixture），这里用 tmp 目录的锁文件验证机制本身，
不触碰真实 `.pytest_cache/`、`%TEMP%` 锁与真实 LLM/GPU。
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import time
from pathlib import Path

import pytest
from _pytest.outcomes import Skipped
from filelock import Timeout


def _load_root_conftest():
    """按文件路径加载 tests/conftest.py。

    不用 `import tests.conftest`：tests/ 无 __init__.py，全量跑时 `tests` 顶层名
    可能被其他已加载模块占用（sys.modules 遮蔽），按路径加载不受 sys.path 影响。
    """
    conftest_path = Path(__file__).resolve().parents[2] / "conftest.py"
    spec = importlib.util.spec_from_file_location("tests_root_conftest", conftest_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


conftest = _load_root_conftest()
_file_lock = conftest._file_lock


class _FakeNode:
    """只实现 get_closest_marker 的最小节点替身（供 GPU 锁守卫判定）。"""

    def __init__(self, group: str | None):
        self._group = group

    def get_closest_marker(self, name: str):
        if name == "xdist_group" and self._group is not None:
            return pytest.mark.xdist_group(self._group).mark
        return None


class _FakeRequest:
    def __init__(self, node: _FakeNode):
        self.node = node


def _request_of(group: str | None) -> _FakeRequest:
    return _FakeRequest(_FakeNode(group))


def test_lock_mutual_exclusion(tmp_path):
    """同一路径两把锁互斥（模拟两个 xdist worker）；持有者释放后可再获取。"""
    lock_path = tmp_path / "sub" / "lm_studio.lock"  # 父目录不存在，顺带验证自动建目录
    first = _file_lock(lock_path)
    second = _file_lock(lock_path)

    with first:
        with pytest.raises(Timeout):
            second.acquire(timeout=0.2)

    with second:
        pass


def test_lock_released_on_holder_crash(tmp_path):
    """持锁进程被杀后锁随 OS 句柄释放，后续进程立即可获取（worker 崩溃不死锁）。"""
    lock_path = tmp_path / "lm_studio.lock"
    holder = subprocess.Popen(
        # lock 必须绑定变量：临时对象语句结束即被 GC 释放锁，子进程等于没持锁
        [
            sys.executable,
            "-c",
            "import sys, time; from filelock import FileLock; lock = FileLock(sys.argv[1]); lock.acquire(); time.sleep(30)",
            str(lock_path),
        ],
    )
    try:
        # 轮询到子进程真正持锁为止（持锁期间本进程抢锁必超时）
        probe = _file_lock(lock_path)
        deadline = time.monotonic() + 5
        while True:
            try:
                probe.acquire(timeout=0.05)
            except Timeout:
                break  # 抢不到 = 子进程已持锁
            probe.release()
            assert time.monotonic() < deadline, "持锁子进程 5s 内未拿到锁"
            time.sleep(0.05)

        holder.kill()
        holder.wait()

        with _file_lock(lock_path).acquire(timeout=2):
            pass
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait()


def test_offline_skips_without_touching_lock(monkeypatch):
    """LM Studio 离线时直接 skip，不构造/不触碰文件锁（CI 离线零成本）。"""
    monkeypatch.setattr(conftest, "_lm_studio_up", lambda: False)

    def _forbidden_lock():
        pytest.fail("离线路径不应构造文件锁")

    monkeypatch.setattr(conftest, "_file_lock", _forbidden_lock)

    gen = conftest.lm_studio_online._fixture_function()
    with pytest.raises(Skipped):
        next(gen)


def test_render_gpu_fixture_holds_machine_lock(monkeypatch, tmp_path):
    """render_gpu_machine_lock 对组内条目在模块执行期持锁、teardown 后释放（#1180）。

    锁路径替换到 tmp（不触碰真实 %TEMP% 锁）；跨进程互斥由 test_lock_mutual_
    exclusion 锁的同一机制保证，此处只锁 fixture 语义：setup 即持锁、yield 中
    他人抢不到、gen.close()（模块 teardown）后立即可取。
    """
    lock_path = tmp_path / "render_gpu.lock"
    monkeypatch.setattr(conftest, "_RENDER_GPU_LOCK_PATH", lock_path)

    gen = conftest.render_gpu_machine_lock._fixture_function(_request_of("render_gpu"))
    next(gen)
    try:
        with pytest.raises(Timeout):
            _file_lock(lock_path).acquire(timeout=0.2)
    finally:
        gen.close()

    with _file_lock(lock_path).acquire(timeout=2):
        pass


def test_render_gpu_fixture_passes_through_non_group(monkeypatch, tmp_path):
    """非 render_gpu 条目直通：不触锁不建锁文件（普通测试零成本）。"""
    lock_path = tmp_path / "render_gpu.lock"
    monkeypatch.setattr(conftest, "_RENDER_GPU_LOCK_PATH", lock_path)

    gen = conftest.render_gpu_machine_lock._fixture_function(_request_of(None))
    next(gen)
    gen.close()

    assert not lock_path.exists()
