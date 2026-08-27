"""OptiX 出图渲染子包（#925 / ADR 0025）：PR-B native wheel 的 simulator 侧 adapter。

公开面 = `renderer.OptixRenderer`（SceneRenderer 实现）+ `available.optix_available`
（能力探测，selection 默认依赖）；snapshot → native 描述的纯值转换唯一实现在本
包 `params.py`（renderer 与测试共用，禁止复制位姿/材质组装）。本包 import 即
依赖 `simulator_optix`（optix extra）——selection 经懒导入引用，未装 wheel 的
环境不会导入本包。
"""
