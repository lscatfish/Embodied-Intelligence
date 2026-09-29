# 测试清理 A 批：pack4 退役僵尸 + 空壳删除

- 命令：`uv run pytest tests/embodied_agent/vision/ tests/embodied_agent/ai/ -q`
- 日期：2026-09-29
- 结论：**485 passed**（删除 6 个僵尸/空壳文件 + ai_live 图片用例后全绿）

```
bringing up nodes...
bringing up nodes...

........................................................................ [ 14%]
........................................................................ [ 29%]
........................................................................ [ 44%]
........................................................................ [ 59%]
........................................................................ [ 74%]
........................................................................ [ 89%]
.....................................................                    [100%]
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
485 passed, 8 warnings in 16.42s
```
