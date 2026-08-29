# 2026-08-29 #956/#983 OptiX surface map 接入

## 变更

- native 材质描述和 CUDA hit record 支持 albedo、roughness、normal 三类表面 map。
- R8/RGB8 资源统一增量上传到 CUDA texture object；roughness 乘性调制与切线空间 normal map 接入既有 PBR BRDF。
- 表面材质纹理资源沿快照进入 OptiX adapter；共享族资源按 ID 去重，切换纹理绑定时显式 re-prepare。

## 测试

- native wheel 在 VS2026/MSVC 19.50、CUDA 12.9、OptiX 9.1 环境构建成功。
- native desc、OptiX params、adapter 回归：74 passed。

## 遗留

- CUDA 生成器优化仍未启用，Python 是规范像素唯一生成方；面板观察窗与最终跨后端人工闸留给 #984。
