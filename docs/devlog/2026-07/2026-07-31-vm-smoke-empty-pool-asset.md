# VM 冒烟服务 empty_pool.jpg 缺失修复（issue #103）

日期：2026-07-31

## 背景

`uv run pytest tests/ -q` 出现 4 个 collection error，均为 `FileNotFoundError: tools/vm_smoke_server/assets/empty_pool.jpg`：

- tests/agent/test_vm_client.py
- tests/e2e/test_assembly_smoke.py
- tests/e2e/test_color_recognition_debug_smoke.py
- tests/vision/test_vm_reconnect.py

用 `--continue-on-collection-errors` 可跳过，其余测试正常（640 passed, 8 skipped）。pre-existing，在 origin/main 上同样存在，与 #101 日志可见性修复无关。

## 根因

两层：

1. **直接根因**：`tools/vm_smoke_server/assets/empty_pool.jpg` 从未进入 main。`docs/devlog/2026-07/2026-07-30-vm-smoke-stub-jpeg-fix.md` 记载该文件曾新增（320×240 灰底 "EMPTY POOL" 真实 JPEG），但实际只存在于游离 commit `5b95486 备选方案测试`（`git merge-base --is-ancestor 5b95486 main` 返回非零，确认不在 main 历史）。且该 commit 内的文件实为 PNG（magic bytes `89 50 4e 47`）、约 1.6MB，不满足测试的 JPEG SOI/EOI 断言，不可直接取用。

2. **放大因素**：`tools/vm_smoke_server/capture.py` 原在模块加载时执行 `_STUB_JPEG = (Path(__file__).parent / "assets" / "empty_pool.jpg").read_bytes()`，使「资源缺失」升级为「import 即崩」——import 链 `main -> control -> server -> capture` 在 collection 阶段就触发 `read_bytes()`，连累 4 个测试模块无法收集。

## 修改的文件

1. `tools/vm_smoke_server/assets/empty_pool.jpg`（新增）
   - OpenCV 生成的 320×240 灰底 "EMPTY POOL" 字样真实 JPEG，3693 字节。
   - SOI `ffd8` / EOI `ffd9`，`cv2.imread` 可正常解码。

2. `tools/vm_smoke_server/capture.py`
   - `_STUB_JPEG` 模块级常量改为 `@cache` 惰性函数 `_stub_jpeg()`，首次空池 CAPTURE 时才读盘并缓存。
   - import 不再触发磁盘读，资源缺失不再导致 import 即崩。
   - 资源缺失时 `_stub_jpeg()` 仍抛 `FileNotFoundError`（不兜底，错误该抛就抛）。
   - 对外签名 `capture_image` / `write_capture_image` 不变。

## 测试结果

```powershell
uv run pytest tests/agent/test_vm_client.py -q
uv run pytest tools/vm_smoke_server/tests/ -v
uv run pytest tests/ -q
```

- 窄循环 `tests/agent/test_vm_client.py`：修复前 0.16s 报 FileNotFoundError（红）；修复后通过。
- `tools/vm_smoke_server/tests/` 全过（含 `test_capture_image_empty_pool_writes_stub`）。
- 全量 `tests/`：**660 passed, 8 skipped, 0 collection error**（修复前 640 passed + 4 collection error）。
- 惰性加载不掩盖错误：资源缺失时 `_stub_jpeg()` 仍抛 FileNotFoundError。
- `capture.py` ruff check / format 干净。

## 遗留 / 说明

- pre-existing ruff 问题（`main.py` 的 unused import + `control.py` / `server.py` / `tests/test_vm_smoke_server.py` 的 format）非本 PR 范围，已另建 issue #105 跟踪。
- **post-mortem**：模块级 I/O 副作用是本 bug 的放大器——一个「资源未提交」的小问题被模块级 `read_bytes()` 放大成「4 个测试 collection 崩」。惰性加载（`@cache`）消除了「import 依赖磁盘资源」的耦合，是防止复发的关键。
