# 2026-07-27 机器人冒烟服务重设计（asyncio + Web 控制页）

## 背景

原有 `tools/aubo_smoke_server/` 是同步线程模型（`socketserver.ThreadingTCPServer`），ROTATE_REL 为 no-op，
无 Web 控制界面，无法在调试时实时调整模拟位姿。测试中存在冗余的 `FakeLuaServer`，
且遗留的 `aubo_mock_master/` 和 `aubo_mock_client/`（旧协议）已完全无用。

关联 Issue: #45（spec）、#46-#50（tickets）。

## 修改文件

### 新增

| 文件 | 说明 |
|------|------|
| `tools/aubo_smoke_server/__init__.py` | 包标识 |
| `tools/aubo_smoke_server/state.py` | ArmState（位姿+IO+四元数运算+IK 检查） |
| `tools/aubo_smoke_server/server.py` | asyncio TCP 服务端，14 条命令完整实现 |
| `tools/aubo_smoke_server/web.py` | aiohttp HTTP 路由（13 个 REST 端点） |
| `tools/aubo_smoke_server/static/index.html` | 单文件深色主题 Web 控制台 |
| `tools/aubo_smoke_server/data/presets.json` | 5 个出厂预设位姿 |
| `tests/agent/test_aubo_smoke_server_v2.py` | TCP 协议层测试（23 个） |
| `tests/agent/test_aubo_smoke_web.py` | HTTP API 层测试（18 个） |

### 重写

| 文件 | 说明 |
|------|------|
| `tools/aubo_smoke_server/main.py` | asyncio 入口（原同步 socketserver 全部替换） |
| `tests/agent/test_robot_client.py` | 退役 FakeLuaServer，改用冒烟服务 fixture |

### 修改

| 文件 | 说明 |
|------|------|
| `src/embodied_agent/cli.py` | `debug robot` 新增 `--http-port`/`--presets` 选项 |
| `pyproject.toml` | dev 依赖新增 `aiohttp>=3.9.0` |
| `.gitignore` | 放行 `tools/aubo_smoke_server/data/` |
| `tools/README.md` | 更新工具列表 |
| `docs/启动指南.md` | 更新机器人联调说明 |
| `docs/design/00-architecture.md` | 移除已删除工具引用 |
| `hardware_refs/aubo_pe/README.md` | 指向新冒烟服务 |
| `AGENTS.md` | 强化 tools 不侵入 src 约束 |

### 删除

| 文件 | 说明 |
|------|------|
| `tools/aubo_mock_master/`（3 文件） | 旧协议，完全废弃 |
| `tools/aubo_mock_client/`（3 文件） | 旧协议，完全废弃 |
| `tests/agent/test_aubo_smoke_server.py` | 同步线程版集成测试，被 v2 取代 |

## 功能点

1. **asyncio 单事件循环**：TCP :8888 + HTTP :9091 共存于同一 loop
2. **全协议实现**：14 条命令与 `robot_tcp_server.aubo` 一一对应
3. **ROTATE_REL 四元数运算**：RPY↔四元数转换（纯 math 标准库）
4. **IK 越界检查**：距基座 > 0.924m → `ERROR,IK_FAIL`
5. **Web 控制页**：位姿实时显示/设定、IO 面板、命令终端、错误注入、延迟滑块、预设管理、连接数
6. **预设持久化**：`data/presets.json`，Web 可增删改，git 跟踪
7. **多客户端**：允许多 TCP 连接共享状态
8. **CLI 透传**：`--http-port`（默认 9091）、`--presets`

## 测试结果

```
393 passed, 8 skipped, 0 failed (102s)
```

- TCP 协议层：23 passed（位姿/旋转/IK/IO/错误注入/多客户端/四元数数学）
- HTTP API 层：18 passed（全部 13 端点正常+异常路径）
- RobotClient：11 passed（重连/取消/probe，使用新冒烟服务 fixture）

## Code Review 修复（eaa4566）

双轴 review（Standards + Spec）发现并修复：

| 问题 | 修复 |
|------|------|
| `server.py` ROTATE_REL 在 mutate 后做 IK 检查（位置未变，永远不会触发） | 移除冗余 `check_ik` 调用 |
| `web.py` 文件读写阻塞事件循环（违反 AGENTS.md 硬规则） | 改用 `asyncio.to_thread` |
| `main.py` `try/except ImportError` 静默跳过 HTTP 服务（过度兜底） | 移除，aiohttp 是声明依赖 |
| `main.py` 过时注释 `# HTTP 控制页（#48 实现后启用）` | 删除 |

## CLI 加载修复（30419f6）

`_load_tool_module` 用 `spec_from_file_location` 直接加载 `main.py` 时没有父包上下文，
导致 `from .state import ...` 报 `ImportError: attempted relative import with no known parent package`。

修复：先注册 `__init__.py` 为包（`submodule_search_locations`），再加载 `main.py` 为子模块。
`debug vm` 和 `debug robot` 均验证通过。

## 其他

- 新增 `CLAUDE.md` 兼容入口（指向 AGENTS.md，禁止修改）
- AGENTS.md 补充 tools/ 冒烟服务架构描述
- 调试指南第 4 节全面更新（参数表/架构/Web 控制页/HTTP API/预设/多客户端）

## PR

https://github.com/lscatfish/Embodied-Intelligence/pull/51

分支：`feature/robot-smoke-redesign`，11 个 commit，Closes #45-#50。

## 遗留 / 下一步

- [ ] 上机标定后通过 Web 页面更新 presets.json 中的真实坐标
- [ ] VM 冒烟服务也可考虑改 asyncio + aiohttp（本次未动）
- [ ] aiohttp NotAppKeyWarning 可后续改用 `web.AppKey`（非阻塞）
- [ ] 合并 PR 后关闭 #45-#50
