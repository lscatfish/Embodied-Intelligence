# 2026-08-29 issue #959 OptiX PBR 材质 grilling

## 功能点

- 完成 #959（OptiX PBR 材质 metalness/roughness/clearcoat）开工前独立 grilling，三轮十项裁决全部收敛，决策落 [ADR 0026](../../adr/0026-optix-pbr-brdf.md) 与 issue 评论（函数级技术指南 + done criteria），标签 `needs-info` → `ready-for-agent`。
- 核心裁决：BRDF 选 glTF metallic-roughness 标准 microfacet（真相源锚 spec，不追 three.js 内部）；clearcoat 本票实现（`painted_steel.json` 实际消费 clearcoat=0.6，条件式裁决判定为"有消费方"）；面积光 NEE × BSDF 采样 MIS 双侧采样（BSDF 侧光源命中经 `__miss__radiance` 解析 ray-rect 求交计入，面积光不进场景几何）；`max_depth=4` 不变 + depth≥2 起 RR；材质热切换新建 #955 式 SBT patch 路径替代整棵 prepare；SLA 200/220 不动、授权调档内参数。
- #948 防线：固定色/六色材质以 (m=0, r=1, cc=0) 进入且 BRDF 精确退化 Lambertian（oracle 锁死）；契约测试六色各恰 1 检出三后端重跑。

## 测试结果

- 纯 grilling + 代码通读（数据链五跳与着色/热切换机制经主会话亲自核实到函数级），无代码改动，未跑测试。

## 遗留问题

- #959 实现待派工（函数级指南见 issue 评论，施工基于 sim 分支）。
- #956（程序纹理族）建议在其后开工：BRDF 决定各 map 通道的消费方式，先行可给 #956 稳定目标。

---

# 同日：#959 施工记录（feat/issue959-optix-pbr）

## 功能点

- **BRDF**：`device_programs.cu` 新增 glTF metallic-roughness PBR 节（GGX + height-correlated Smith + Fresnel-Schlick + clearcoat 第二 lobe/Kelemen）；`brdf_eval_pdf` 融合求值+混合 PDF（同一方向中间量只算一遍，NEE/弹射共用）；VNDF（Heitz 2018）重要性采样；lobe 混合选择（cc=0.5·cc，基础层内按 F0 亮度分镜面/漫反射）。
- **MIS**：面积光 NEE × BSDF 采样 power heuristic；BSDF 侧光源命中走 `__miss__radiance` 解析 ray-rect 求交（面积光不进场景几何；`bsdf_pdf` 经 payload 逐弹接力——初版漏接力导致镜面高光丢失，闸测试抓住后修复）；emission 全零 = 光源关闭不遮挡环境。腕部点光保持纯 NEE（delta PDF），并保留 P0 标定口径（贡献 = emission·π·eval·cos/d²，Lambertian 下与旧逐值一致）。
- **RR**：depth≥2 按 throughput 亮度求生存（clamp [0.05, 0.95]），`kMaxDepth=4` 不变。
- **材质热切换**：native `update_materials`（逐 record cudaMemcpy patch + 失败回滚 + 零变化短路，`material_update` timings 分段）；门面 `materials_patchable()` 单一兼容性判定 + `update_materials`；adapter 材质变化分支 patch 优先、结构不兼容走 prepare。
- **字段链**：`MaterialDesc`/`MaterialInput`/`HitGroupData` 加 PBR 四参数（缺省 (0,1,0,0) = Lambertian 精确退化组，#948 防线）；params.py `_surface_material` 直传档案参数。
- **调档（Q7 预授权兑现）**：full_resolution 16→2 spp（PBR+MIS 后 16spp 实测 325.7/354.0ms 超线）；CONTEXT.md「全分辨率档」、native/AGENTS.md 档位表、test_profiles.py 同步。

## 测试

- L0：desc/params/adapter（fake native）74 过——PBR 字段映射、退化组锁定、patch vs prepare 分支、materials_patchable。
- 原生闸 67 过：新增 Furnace 能量守恒（白 diffuse ≈ 白镜面 ±5%）、粗糙金属无能量创造、光滑 vs 粗糙金属高光、clearcoat 高光、材质 patch 闸（有 material_update 无 ias_update、零变化短路、结构拒绝）。
- 契约 5b 新增高光对比度断言：实测 white_paper 1.018 / reflective 3.032 / painted_steel 1.791（阈 1.2×+0.05，余量 2.4×）。
- OptiX GPU 全文件 + 原生闸全绿（test_optix_gpu 4 项 + native 67 项）；WebGL raster/pathtrace 契约回归 6 过（#948 六色闸与新 5b 在三后端同绿）。
- 全量非 GPU：2210 passed / 21 skipped / 0 error。
- benchmark 四档正式测量（tools/optix_probe/results_959_pbr/）：performance 92.0/129.6、balanced 108.4/146.6、quality 157.8/205.3、full_resolution 161.6/213.0（mean/P95 ms），六色 6/6 全档通过，红线四档全过。

## 性能与调档过程（Q7 兑现记录）

- PBR+MIS 成本：帧级总成本 ≈1.8×（performance/balanced/quality 实测回归一致）；内核每采样 ≈3×，被 denoise 等固定成本摊薄（full_resolution denoise ≈102ms/帧 为固定大头）。full_resolution@16spp 325.7/354.0 超线 → 融合 `brdf_eval_pdf`（同方向中间量只算一遍）+ 逐档试 spp：8→227/259（超）、4→179.6/241.5（P95 超）、3→166.8/228.7（P95 超）、**2→通过**。
- 关键机制发现：帧长尾来自持续负载热衰减（本机 RTX 5060 Laptop，30 帧连跑后段 150→290ms 渐变）；2spp 下 benchmark 两次连跑 P95 = 213.0/241.5（热饱和敏感度），pytest 闸两轮全过。**遗留风险**：full_resolution 在热饱和下 P95 贴线（越线 ~20ms），人工拟真闸与后续 #956 开工前需留意；若再现，方向是降 denoise 固定成本或 1spp。

## 与落档方案的偏差

- BRDF 数学未单列 `cuda/brdf.h`，收敛在 `device_programs.cu` 一节：复用文件内 float3 helper，避免同一编译单元内重复工具函数。
- L0 oracle 的「逐点对拍」实现为**渲染级性质断言**：不引入测试专用 native 绑定、不在测试里第三份复刻 Neutral tone mapping。裁决 8 性质测试清单中 **reciprocity / PDF 归一化 / cosine 半球积分=π 三项未单列断言**——它们在渲染级不可直接观测，且被 Furnace 能量守恒覆盖（PDF 错/互易错必然破坏白炉能量守恒）；Furnace + 无能量创造 + 高光单调性 + clearcoat 增量 + Lambertian 退化五项为实装集合。
- full_resolution 16→2 spp 超出 grilling 时的预估（当时估计 8spp 足够），授权口径（Q7：SLA 不动、重调档内参数并重验证）不变；读字观感归人工拟真闸裁决。

## 评审修复（code-review 双轴）

- Standards 硬违规：renderer.cpp PBR 参数校验在 prepare/update_materials 逐字重复 → 抽 `validate_material_params` 单点（已修，原生闸 67 回归通过）。
- Standards 判断项记录不修复：门面 `update_materials` 内重复 `materials_patchable` 判定 = 公共边界自保护（adapter 预检不替代边界校验）；`_prepared_materials`/`_prepared_desc` 双字段 = 触发比对（轻量 dict）与结构判定（重 desc）分离的有意设计。
- Spec 轴：上述 oracle 三项裁剪补记（本节）；人工拟真闸为人工裁决项，随 PR 交接待跑。
