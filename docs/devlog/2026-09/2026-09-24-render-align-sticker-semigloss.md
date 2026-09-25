# 2026-09-24 渲染对齐真机：贴纸半光膜微表面（print_mottle v2）

接 RENDER_ALIGN_HANDOFF.md，本轮主攻用户指定目标：方块贴纸的真实物理反射（表面不平的反光/不同高度的高光变化）。

## 变更点

- **print_mottle v2 纹理族**（`render/textures.py`）：albedo 亮底暗斑增强（基准 0.985 + fbm 斑块 std 10% @≈2.1mm + 细砂 std 4.5% @≈0.4mm，暗尾 ≈0.65×均值贴真机 0.7）+ 新增 roughness（基值 0.80 + 微起伏 std 0.15 + 低频 std 0.05）与 normal（微起伏法线 strength 0.12）两张微表面图。v1 字节原样保留（前一会话在 v1 上原地加强斑驳违反 ADR 0027 版本纪律、打破 golden 指纹，已还迁到 v2）。
- **贴纸三管线半光化**：WebGL entities.js 贴纸挂 roughnessMap/normalMap + 标量 `STICKER_ROUGHNESS=0.70`；OptiX params.py `block/{color}` 脱离 Lambertian 退化组（标量 0.70 × v2 贴图，有效 ≈0.56 缎面）；槽色块分叉保持哑光 v1（WebGL 本就两材质对象；OptiX 拆 `slot/{color}` 独立材质，#948 退化组防线对 slot/card/固定色不变）。跨端常量镜像 + test_params 锁。
- **光照锚更新**（前一会话已完成行为变更，本轮补锚）：主光 [0.9,0.9,1.5]→[-0.55,0.55,1.8]（影子落右下贴真机）、腕部光锥角/边缘全软化（消除观察位圆形光斑），test_mount_config 锚同步。

## 调参结论（详见 design/12 §8.7）

- 贴纸光泽强度上限由九色锁色红线定：0.55 档绿 S=79 贴门（S≥80）、0.62 档紫 V=157 出中段 (80,155)——宽域白光光泽双向洗白深色系；0.70 档全色过锁色，细闪靠贴图微起伏保留。
- 验收量化：块顶 rel_std 去梯度（高斯高通 σ=25px）后比——真机纹理口径 9.7%、仿真定稿 7.8%（raw：真机 20.2% 含受光梯度、仿真 8.5%）；梯度差属光照侧，未动已对齐的主光参数。
- **锐度（r8 修订，用户评审"锐度太高"）**：真机斑块是相机离焦软斑，硬边 fbm 在针孔渲染下过脆——v2 三件套合成场一律高斯柔化（albedo/normal σ=1.0px、roughness σ=1.2px）再归一化补方差，锐度降档而 rel_std 不变（OptiX 近拍复测 raw 9.4%/纹理 8.6%，法线 strength 0.12→0.09）；柔化在纹理生成侧做，不碰渲染链（红线 6）。
- 高度依赖物理涌现：z=0.18 高光细闪集中光心对齐区，z=0.50 回归饱和细砂（h018~h050 序列验证）。
- 三管线同机位复核：raster/PT/OptiX 贴纸斑驳与高光观感一致（OptiX 缎面高光缺席问题消除）。

## 测试

- 新增/更新：test_textures v2 契约（golden 指纹 + 暗尾/rel_std/均值档锚）、test_params 贴纸 PBR/slot 拆分/JS 镜像锁、scene_entities.test.mjs 分叉挂接、test_mount_config 光照锚。
- 结果：tests/simulator/render/ 全量（含 raster/PT/OptiX GPU 契约）148 通过；tests/simulator/ 快速通道 717 通过；panel_js 149 通过；e2e 九色锁色通过。

## 遗留

- 块顶受光梯度（真机上亮下暗）未对齐——属主光/环境配比，需用户裁决是否动已对齐的光照。
- 生产默认激活档是否切白纸档（脚手架已切）——交接待用户裁决项，本轮未动。
- 叠放接触暗带：0.5mm 微间隙已在脚手架，近拍帧缝影可见，待用户过目。
