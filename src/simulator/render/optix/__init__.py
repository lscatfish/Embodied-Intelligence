# SPDX-License-Identifier: Apache-2.0
"""OptiX 出图渲染子包（#925 / ADR 0025）：PR-B native wheel 的 simulator 侧 adapter。

公开面 = `renderer.OptixRenderer`（SceneRenderer 实现）+ `available.optix_available`
（能力探测，selection 默认依赖）+ `profile_service.OptixProfileService`（#961
档位运行时切换服务，面板组合根装配）；snapshot → native 描述的纯值转换唯一实现
在本包 `params.py`（renderer 与测试共用，禁止复制位姿/材质组装）。除
profile_service 外，本包模块 import 即依赖 `simulator_optix`（optix extra）——
selection 经懒导入引用，未装 wheel 的环境不会导入这些模块；profile_service
自身不 import native（工厂懒导入/注入），web/app.py 组合根可安全 import 它构造
unavailable 服务。
"""
