# 测试清理 B 批：板跟随退役死链（测试 + 生产死码同批）

- 命令：`uv run pytest tests/embodied_agent/agent/ tests/embodied_agent/gui/ -q`
- 日期：2026-09-29
- 结论：**918 passed**（删 tray_pose_uncertain 死链用例与生产死码后全绿）

```
bringing up nodes...
bringing up nodes...

........................................................................ [  7%]
........................................................................ [ 15%]
........................................................................ [ 23%]
........................................................................ [ 31%]
........................................................................ [ 39%]
........................................................................ [ 47%]
........................................................................ [ 54%]
........................................................................ [ 62%]
........................................................................ [ 70%]
........................................................................ [ 78%]
........................................................................ [ 86%]
........................................................................ [ 94%]
......................................................                   [100%]
============================== warnings summary ===============================
.venv\Lib\site-packages\fastapi\testclient.py:1
.venv\Lib\site-packages\fastapi\testclient.py:1
.venv\Lib\site-packages\fastapi\testclient.py:1
.venv\Lib\site-packages\fastapi\testclient.py:1
.venv\Lib\site-packages\fastapi\testclient.py:1
.venv\Lib\site-packages\fastapi\testclient.py:1
.venv\Lib\site-packages\fastapi\testclient.py:1
.venv\Lib\site-packages\fastapi\testclient.py:1
.venv\Lib\site-packages\fastapi\testclient.py:1
  D:\code\Embodied-Intelligence\.venv\Lib\site-packages\fastapi\testclient.py:1: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
    from starlette.testclient import TestClient as TestClient  # noqa

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
918 passed, 9 warnings in 17.18s
```
