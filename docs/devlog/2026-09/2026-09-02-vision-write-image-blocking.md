# vision_server 存图路径下放线程池（issue #1099）

## 背景

扫描票 #1099 指出：`net/vision_server.py` 的 `_write_image`（mkdir/写盘/glob/unlink）
同步跑在事件循环线程，违反根 AGENTS.md「禁止在事件循环中调用阻塞 I/O」强制规则。
复查判定真问题（ready-for-agent）。

核实结论（与票面一致）：

- `_capture` 里 `jpeg = await asyncio.to_thread(self._capture_service.render_jpeg)`
  （渲染已 #752 下放线程池），随后 `path = self._write_image(jpeg)` 却在事件循环
  线程同步做全分辨率（3072×2048）JPEG 写盘 + 目录扫描 + 最多 50 次 unlink。
- `_write_image`（mkdir/`path.exists()` 撞名循环/`write_bytes`/两次 `glob`/逐个
  `unlink`）全部为阻塞文件 I/O，`_capture`/`_handle_command`/`_handle_client` 全链
  跑在事件循环线程；期间 robot/vision TCP 响应、面板 HTTP 与浏览器长轮询停摆。
- 同仓其余写盘路径均已 to_thread（`web/routes/render.py` save_distortion、
  `web/routes/scene.py`、`runner.py`、#1105 layout/mount 端点），存图路径是这条
  纪律下唯一漏网。默认本地路径单次约 2~30ms；image_dir 落在慢速介质（网络盘/
  机械盘/杀软实时扫描目录）时单次 CAPTURE 可卡 50~500ms。

## 修复（最小改动）

- `src/simulator/net/vision_server.py`：`path = self._write_image(jpeg)` 改为
  `path = await asyncio.to_thread(self._write_image, jpeg)`——`_write_image` 整体
  下放线程池，mkdir/写盘/glob/unlink 均为纯文件操作、无事件循环耦合、无共享状态，
  与渲染路径及 render.py save_distortion 完全同模式；异常照常上抛（该抛就抛），
  不堆兜底。
- 同步更新模块 docstring 并发模型段与 `_capture` docstring、`src/simulator/AGENTS.md`
  vision_server 条目（渲染与存图均 to_thread），防再遗漏。

协议/回执语义零变化：CAPTURE 仍是同步一问一答，写盘异常仍上抛（渲染侧故障仍按
#1104 回 FAILED 且连接保持）。

## 测试结果

- 新增回归红线测试 1 条（手法对齐 test_panel_layouts/#1105 的 `_off_loop_guard`）：
  `test_capture_offloads_disk_io_to_thread` 把存图路径四个磁盘操作
  （`Path.mkdir`/`write_bytes`/`glob`/`unlink`，全为 `_write_image` 独用、客户端
  不碰）逐一包上 off-loop 守卫，走真实 CAPTURE 回执验证任一操作回到事件循环线程
  即红。已验证红绿：临时还原为同步调用时本测试红（守卫在 `mkdir` 处命中
  `AssertionError: 存图磁盘 I/O 不得在事件循环线程执行`），恢复修复后转绿。
- 既有落盘/保留上限断言（`test_capture_writes_real_named_image` /
  `test_capture_rolling_retention`）不变全过。
- `tests/simulator/test_vision_server.py` 9 passed（连跑两次稳定；首跑一次
  `test_capture_writes_real_named_image` 偶发超时假失败，为 fixture 注释已记录的
  RenderState.snapshot 冷成本 + 3072×2048 JPEG 编码 CPU 争用 flake，非本次回归）。
- 门禁（CI 临时关闭，本地兜底）：
  - `uv run ruff check src/simulator/ tests/simulator/`：All checks passed
  - `uv run ruff format --check src/simulator/ tests/simulator/`：100 files ok
  - `uv run pytest tests/simulator/ -n 4`：全量（结果见 PR 正文）
  - python 门禁 `ruff check/format --check`（agent/robot_protocol）：全绿

## 遗留

- `VmClient.capture_task_card` 轮询 new 00_*.jpeg 的 `exists`/`stat` 仍在 Agent 侧
  事件循环线程做（与真机拍照阻塞同源），属 Agent 侧范畴、非本票范围；慢速介质下
  该轮询同样会卡 Agent 事件循环，如需可另开票评估。
