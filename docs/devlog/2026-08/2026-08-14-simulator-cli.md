# 2026-08-14 仿真 CLI 一键启动（issue #408）

## 修改文件

- `src/embodied_agent/simulator/runner.py`（新增）：`run_sim` 三件套编排 + `SimEndpoints` 值对象
- `src/embodied_agent/simulator/__init__.py`：导出 `run_sim` / `SimEndpoints`，模块 docstring 补充 #408
- `src/embodied_agent/cli.py`（纯新增命令）：`embodied-agent sim`
- `tests_simulator/test_sim_cli.py`（新增）：runner 集成测试 + CLI 解析测试
- `src/embodied_agent/simulator/AGENTS.md`：文件地图追加 runner.py + 「一键启动」用法节

## 新增/变更功能点

- `embodied-agent sim` 一键拉起共享同一 SimWorld 的三件套：仿真机械臂 TCP（全真 AUBO 协议）、仿真视觉 TCP（CAPTURE 出真渲染图）、uvicorn Web 面板。
- 端口与 image_dir 默认值取自 AppConfig（robot 8888 / vision 8000 / ./data/images，同真机默认），.env 只需把 ROBOT_HOST/VISION_HOST 改为 127.0.0.1 即完成对接；面板默认 8090（PANEL_DEFAULT_PORT）。
- 启动横幅打印三件套地址 + 对接指引；日志：TCP 服务走 stdlib logging，runner 结构化记录经 logging_utils 默认 sink（LoguruSink 接法对齐语音进程组合根）。
- 优雅退出：Ctrl+C（uvicorn 信号置 should_exit）/任务取消走同一 finally 清理链，先停面板再关两个 TCP 服务端；面板启动失败（如端口被占）原样抛出不兜底。
- `run_sim` 支持 port=0 系统分配端口 + `on_started(SimEndpoints)` 回调透出实际端口（测试与程序化对接的接缝）。

## 测试结果

- `uv run pytest tests_simulator/ -v`：全部通过（新增 4 项：三件套集成 + CLI help/转发/默认值）。
- 集成测试用真实 RobotClient + VmClient 探活、CAPTURE 落盘、面板 /api/snapshot 200，取消后三端口可重新绑定；单测 1.2s（<5s）。
- 排查记录：Windows 上对已关闭端口 connect 有约 2s 拒绝延迟，资源释放验证改用「同端口可重新绑定」（更快且断言更强）；httpx 默认读环境代理变量拖慢回环请求，测试用 `trust_env=False`。

## 遗留问题

- 无。
