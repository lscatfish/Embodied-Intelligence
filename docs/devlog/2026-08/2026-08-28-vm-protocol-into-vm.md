# #931 vision：VM 协议策略层归位 `vision/vm/` 子包（#720 收尾）

纯位置迁移（零行为变化）：`vision/` 顶层 `protocol.py`（VmProtocol 抽象 + VmProtocolV2 + create_protocol 工厂，100% VM 专属）`git mv` 进 `vision/vm/` 子包，消除与唯一消费方 `vm/client.py` 的跨目录反向引用，并摘掉全仓仅有的两个顶层 `protocol.py` 撞名之一（另一个是 `speech/protocol.py`）。

## 变更点

- `git mv`：`vision/protocol.py` → `vision/vm/protocol.py`（文件内容零改动，docstring「权威协议说明见 docs/VisionMaster_TCP视觉接口协议.md」保留）。
- import 消费方共 5 处改指新路径 `embodied_agent.vision.vm.protocol`：
  - `vision/vm/client.py`（VmProtocol/VmProtocolV2）
  - `cli.py` serve 内延迟 import（create_protocol）
  - `tests/embodied_agent/vision/vm/test_vm_client.py`（VmProtocolError）
  - `tests/embodied_agent/vision/vm/test_vm_protocol.py`（VmProtocolError/VmProtocolV2/create_protocol——本文件同时从 `tests/.../vision/` 顶部迁移到 `vision/vm/` 子目录，与被测模块目录对齐）
  - `tests/simulator/test_vision_server.py`（VmProtocolError，仅 import 行）
- 文档同步（同 commit）：
  - `vision/AGENTS.md`：文件地图中 `protocol.py` 条目迁入 vm/ 小节（`vm/protocol.py`）；「协议扩展方式」措辞 `protocol.py 的 _PROTOCOLS 表` → `vm/protocol.py 的 _PROTOCOLS 表`。
  - `vision/__init__.py`：docstring「顶层为门面与契约层（service/backend/models/protocol）」去掉 protocol，注明协议族（含策略层）归 vm/。
  - `config.py` 注释路径、`docs/design/03-vision.md` 实现路径引用同步（`docs/archive/` 计划文档为历史记录不改）。

## 测试结果

- `uv run ruff format src/ tests/`；`uv run ruff check src/ tests/`：全过。
- 验收子集 `uv run pytest tests/embodied_agent/vision/ tests/simulator/test_vision_server.py -v`：282 passed 全绿。
- 残留扫描 `grep -rn "vision\.protocol\|vision import protocol" src/ tests/ tools/`：代码零残留；宽形态（`from embodied_agent.vision import ...`/`import protocol`）同样零残留。

## 遗留问题

无。`docs/archive/specs/2026-07-25-vm-v2-capture-calibration-plan.md` 等归档文档中提及旧路径属历史记录，按归档纪律不改。