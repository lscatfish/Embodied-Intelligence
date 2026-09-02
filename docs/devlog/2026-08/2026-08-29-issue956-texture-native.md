# 2026-08-29 #956/#983 OptiX surface map 接入

## 变更

- native 材质描述和 CUDA hit record 支持 albedo、roughness、normal 三类表面 map。
- R8/RGB8 资源统一增量上传到 CUDA texture object；roughness 乘性调制与切线空间 normal map 接入既有 PBR BRDF。
- 表面材质纹理资源沿快照进入 OptiX adapter；共享族资源按 ID 去重，切换纹理绑定时显式 re-prepare。
- 托盘 cube 补齐面 UV；材质描述携带物理 repeat，CUDA 纹理采用 wrap；normal map 由三角形位置/UV 导出 TBN，保持局部 +X/+Y/+Z 方向。
- 多 map 增量更新改为整批候选事务，任一上传或 SBT patch 失败恢复全部旧记录与资源。

## 测试

- native wheel 在 VS2026/MSVC 19.50、CUDA 12.9、OptiX 9.1 环境构建成功。
- native desc、OptiX params、adapter 回归：75 passed；真实 OptiX GPU 闸：4 passed。

## 遗留

- CUDA 生成器优化仍未启用，Python 是规范像素唯一生成方；面板观察窗与最终跨后端人工闸留给 #984。
