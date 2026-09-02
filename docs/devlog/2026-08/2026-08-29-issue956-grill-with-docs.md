# 2026-08-29 #956 grill-with-docs：程序纹理族对齐

Issue：[#956](https://github.com/lscatfish/Embodied-Intelligence/issues/956)（#947 非阻塞后续）。

## 已拍板

- Python 作为程序纹理规范生成方，生成器按 `family + spec_version` 可插拔注册；旧版本保留，未知版本报错。
- CUDA/C++ 可扩展到可选加速生成、编码、上传、缓存、采样和 UV 变换，但必须与 Python 逐字节 fingerprint/golden 一致。
- 第一版保留现有 paper/steel 的 seed、map 尺寸和通道意图；UV 改为 `tile_size_m = 0.9` 的物理米尺度，局部左下角原点、U=+X、V=+Y、repeat。
- albedo=sRGB RGB8，roughness=线性 R8，normal=线性切线空间 RGB8；alpha 固定 255。快照资源表按纹理 ID 去重，材质只引用 ID。
- #956 只覆盖桌面/托盘表面纹理。`white_paper` 与 `tray_default` 复用 paper，`painted_steel` 使用 steel；方块 grain、tray_print 与 BRDF 不改归属。OptiX 必须真实采样 roughness/normal，BRDF 沿用 #959。
- 资源在 prepare 或后台候选阶段生成和上传，帧边界原子替换；资源字节跨后端一致，但最终图不要求逐像素一致。
- 验收包括普通 CI、sm_120 原生闸和人工对拍；结果 PNG/JSON 不提交。旧 JS paper/steel 运行时生成删除，JS 只消费快照资源。

## 交付物

- 新增 ADR 0027，记录程序纹理规范资源、可插拔生成器、物理 UV 与跨后端边界。
- 更新 `CONTEXT.md`，补充程序纹理族、纹理规范版本、物理尺度 UV、规范纹理资源和纹理生成器术语。

## 下一步

- 施工前从 `sim` 开发分支拆出实现票，先落 Python 规范资源与 golden，再接 WebGL/OptiX adapter 和 native map 采样。
- 按三层验收闸执行；人工对拍只回写 verdict，不提交生成结果文件。
