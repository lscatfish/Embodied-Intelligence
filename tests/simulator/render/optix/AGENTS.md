# tests/simulator/render/optix/ — OptiX 渲染后端测试（能力探测/adapter/参数转换/真 GPU 契约）

环境分层由弱到强：`test_optix_available` 全环境可跑（fake 注入，CI 安全）；`test_params`/`test_optix_renderer` 需 optix extra（#1417 + 2026-09 渲染对齐：test_params 含打印材质分类锚——贴纸 block/* 半光 PBR（标量 roughness 0.70 × v2 微表面贴图）/槽色块 slot/* 哑光 Lambertian/固定色纯 diffuse 三分 + texture desc 清单 + JS 常量镜像锁）（`uv sync --extra optix`，收集期守卫，纯 Python 无 GPU）；`test_optix_gpu` 需真 wheel + sm_120 GPU（`optix_available()` skipif + `xdist_group("render_gpu")` 与 WebGL GPU 测试同组串行，两 adapter 不并发抢独显）；wheel 已装但损坏时 optix_available 抛 SimulatorError → 收集错误显式失败（ADR 0025 决策 2）。skipif 登记见 tests/AGENTS.md。

## 文件词典

- `test_optix_available.py` — optix_available 能力探测分类（#925）：缺包/无驱动/无设备/非 sm_120/驱动过老 → unavailable，坏 wheel/异常/非法数据 → SimulatorError；经 monkeypatch 注入 fake `simulator_optix` 模块与 find_spec 替身，不触碰真实探测。
- `test_optix_gpu.py` — 真实 GPU 契约与四档性能矩阵（#926 契约闸/性能闸，#961 定稿）：共享契约七节（tests/simulator/render/contract.py）在 quality 档真实 adapter 上执行；#990 主光存在性回归闸（default vs sun_off 均值差显著，锁 #925 法线反向回归，OptiX 专属）；performance/balanced/quality/full_resolution 四档各「预热 3 + 正式 30」帧，Python SceneRenderer.render() 入口到 BGR host buffer 红线 mean ≤200ms / P95 ≤220ms，帧间微移法兰触发逐帧实例更新（对拍真实 CAPTURE 节奏）；分段细化测量归 tools/optix_probe/benchmark.py。
- `test_optix_renderer.py` — OptixRenderer adapter 测试（#925）：注入 fake `_native` 只伪造 GPU I/O 边界（wheel 门面/desc 值对象/params 转换是生产代码，fake 不复刻 native 数学），断公开 prepare/render/close 与 snapshot→params 语义；需 optix extra，未装 wheel 整体 skip。
- `test_params.py` — params 纯值转换（#925）：snapshot → native 描述的语义映射（摆位/相机/光照，#955 纹理契约）；`pytest.importorskip("simulator_optix")` 收集期守卫（skipif 在 import 后救不了收集期 ImportError），纯 Python 无 GPU。

---
写/改测试前先读 [`tests/AGENTS.md`](../../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
