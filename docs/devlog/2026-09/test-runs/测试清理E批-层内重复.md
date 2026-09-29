# 测试清理 E 批：层内重复删除（保留每簇最有价值的一份）

- 命令：
  - `uv run pytest tests/embodied_agent/agent/ tests/embodied_agent/ai/ tests/embodied_agent/vision/ tests/embodied_agent/camera/ tests/embodied_agent/calibration/ tests/embodied_agent/deploy/ tests/robot_protocol/ -q`
  - `uv run pytest tests/simulator/test_panel_{distortion,camera_fov,exposure,tray_print,grain,block_height}.py tests/simulator/test_profile_store.py tests/simulator/render/webgl/test_pathtrace_renderer.py -q`
- 日期：2026-09-29
- 结论：**1457 passed + 115 passed**（层内重复删除后全绿，含 pathtrace GPU 契约）

```
bringing up nodes...
bringing up nodes...

........................................................................ [  4%]
........................................................................ [  9%]
........................................................................ [ 14%]
........................................................................ [ 19%]
........................................................................ [ 24%]
........................................................................ [ 29%]
........................................................................ [ 34%]
........................................................................ [ 39%]
........................................................................ [ 44%]
........................................................................ [ 49%]
........................................................................ [ 54%]
........................................................................ [ 59%]
........................................................................ [ 64%]
........................................................................ [ 69%]
........................................................................ [ 74%]
........................................................................ [ 79%]
........................................................................ [ 84%]
........................................................................ [ 88%]
........................................................................ [ 93%]
........................................................................ [ 98%]
.................                                                        [100%]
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
1457 passed, 8 warnings in 29.37s
bringing up nodes...
bringing up nodes...

........................................................................ [ 62%]
...........................................                              [100%]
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
115 passed, 8 warnings in 94.14s (0:01:34)
