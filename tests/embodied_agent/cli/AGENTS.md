# tests/embodied_agent/cli/ — CLI 服务入口冒烟

仅覆盖 serve 命令的浏览器拉起行为。

## 文件词典

- `test_serve_browser.py` — serve 命令 `_open_browser_when_ready`：端口就绪后调用系统浏览器打开对应 URL、持续不可达静默放弃不拉起、0.0.0.0 监听映射 127.0.0.1 访问；`web_open` 配置默认开、env 可关

---

写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
