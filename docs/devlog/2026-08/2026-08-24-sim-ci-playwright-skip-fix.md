# 2026-08-24 仿真 CI 修复：webgl 协议测试脱离 playwright

## 背景

`sim → building` 集成 PR #821 的「仿真 Python 检查与测试」job 失败，唯一失败用例：

```
tests/simulator/render/webgl/test_protocol.py::test_webgl_renderer_accepts_and_switches_distortion
SimulatorError: 缺少 playwright：WebGL 渲染需要带 extras 同步依赖
```

根因：CI 仿真 job 用 `uv sync --extra speech --extra dev --extra vision`（无 `--extra webgl`），
CI 环境没有 playwright。而 #795 把 `WebGLRenderer.__init__` 的「非零畸变构造期提前拒绝」
删掉后（这正是 #795 的目的），构造 `WebGLRenderer` 会一路走到 `HeadlessBrowser(page_url)`，
缺 playwright 时抛 `SimulatorError`。本地 sim 环境带全 extras（含 playwright）所以绿。

## 修复

`test_protocol.py` 该测试用假浏览器替身 `_FakeBrowser` monkeypatch 掉
`simulator.render.webgl.renderer.HeadlessBrowser`，只伪造浏览器 I/O（`render_testkit`
「fake 只伪造 I/O」同款思路）。测试仍是真实 `WebGLRenderer` 的公开 API 断言
（distortion 读回 / set_distortion 切换 / 5 元素校验），保持文件「L0 无浏览器可跑」定位，
装不装 playwright 的环境都能跑。

未采用「CI 加 `--extra webgl`」方案：会翻转 `webgl_available()` 门，把真实 headless Edge
出图测试（test_webgl_renderer / test_vision_webgl / e2e 联动）在无独显 GPU 的 CI 里放跑，
风险大且治标不治本。

## 测试结果

- `tests/simulator/render/webgl/test_protocol.py`：4 passed
- `ruff check` / `ruff format`：通过

## 遗留与下一步

- 修复 PR 合入 `sim` 后，#821（sim → building）会自动带上新提交重跑 CI，预期转绿。
