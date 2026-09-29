# 测试清理 C 批：HomographyModel 孤儿模块退役

- 命令：`uv run pytest tests/embodied_agent/vision/ tests/embodied_agent/camera/ tests/robot_protocol/ -q`
- 日期：2026-09-29
- 结论：**544 passed**（删孤儿模块与消费测试、规范角数学下沉底座后全绿）

```
bringing up nodes...
bringing up nodes...

........................................................................ [ 13%]
........................................................................ [ 26%]
........................................................................ [ 39%]
........................................................................ [ 52%]
........................................................................ [ 66%]
........................................................................ [ 79%]
........................................................................ [ 92%]
........................................                                 [100%]
============================== warnings summary ===============================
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
544 passed, 8 warnings in 12.72s
```
