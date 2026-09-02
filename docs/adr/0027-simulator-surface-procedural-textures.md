# ADR 0027：桌面与托盘程序纹理采用可插拔规范资源

> 日期：2026-08-29
> 状态：已拍板（issue #956 grill-with-docs 会话）

桌面与托盘的 `paper`/`steel` 程序纹理由 Python 可插拔生成器按 `family + spec_version` 生成规范化不可变 map 资源，WebGL 与 OptiX 通过渲染快照共享同一份资源字节。第一版沿用现有 seed、尺寸和 map 语义，UV 改为 `tile_size_m = 0.9` 的物理米尺度（局部 +X/+Y，左下角原点，repeat）；albedo 使用 sRGB RGB8，roughness 使用线性 R8，normal 使用线性切线空间 RGB8。CUDA/C++ 可提供逐字节 fingerprint/golden 校验的可选加速生成、上传与采样实现，但不能形成独立算法；生成只在 prepare 或后台候选阶段完成，帧边界原子替换，失败保留旧资源并显式报错。具体版本冻结到材质档案并解析进快照，旧版本保留，未知版本拒绝。#956 只覆盖表面材质纹理，方块 grain、托盘打印 decal 与 BRDF 公式分别由既有边界负责。

## Consequences

- 资源哈希和诊断像素锁定跨后端算法一致；最终渲染图允许后端采样、颜色转换和 BRDF 的合理差异。
- 无 GPU 的 CI/WebGL 环境仍可生成规范资源；受支持 OptiX 环境可用 CUDA/C++ 缩短生成与上传路径。
- 纹理规范或算法变更必须升级版本并更新 golden，不能静默改变历史快照。
