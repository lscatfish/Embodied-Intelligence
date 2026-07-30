# VM 冒烟服务占位 JPEG 修复

日期：2026-07-30

## 背景

大模型（LM Studio，OpenAI 协议）报 `mtmd_helper_bitmap_init_from_buf: failed to decode buffer` / `Channel Error`。排查发现收到的图片 base64 为 `/9j/2Q==`（仅 4 字节，只有 JPEG SOI+EOI 标记的空壳），来源是 VM 冒烟服务在图像池为空时写入的占位图 `_STUB_JPEG = bytes.fromhex("ffd8ffd9")`（`tools/vm_smoke_server/capture.py`）。

## 修改的文件

1. `tools/vm_smoke_server/assets/empty_pool.jpg`（新增）
   - 320×240 灰底带 "EMPTY POOL" 字样的真实 JPEG（3684 字节）。
   - 使用 OpenCV 生成，已验证 `cv2.imread` 可正常解码。

2. `tools/vm_smoke_server/capture.py`
   - `_STUB_JPEG` 从 4 字节空壳改为读取 `assets/empty_pool.jpg` 的真实字节。
   - 增加注释，说明历史 stub 导致大模型 `Channel Error` 的根因。

3. `tools/vm_smoke_server/tests/test_vm_smoke_server.py`
   - `test_capture_image_empty_pool_writes_stub` 不再断言精确的 4 字节空壳。
   - 改为断言占位图是完整 JPEG：SOI 开头、EOI 结尾、体积 > 512 字节。

## 测试结果

运行：

```powershell
uv run pytest tools/vm_smoke_server/tests/ -v
```

全部 52 个测试通过。

## 遗留问题 / 说明

- `src/` 侧 `AIClient._encode_image` 未做图片校验。当前遵守「tools/ 需求不得驱动 src/ 改动」约束，未在 AI 侧添加校验逻辑。
- 若真实 VM 也可能产出坏图，可考虑后续在 AI 侧增加发送前图片校验，避免把不可解码的占位图/坏图送入大模型。
