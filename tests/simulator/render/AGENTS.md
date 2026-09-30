# tests/simulator/render/ — 渲染层共享测试（后端选择/RenderState/共享契约 + 两 adapter 子目录）

WebGL 与 OptiX 两渲染后端的业务断言收敛为本目录 contract.py 单点实现（#926），真实出图语义在 `webgl/`、`optix/` 子目录锁定（skipif 守卫与 `xdist_group("render_gpu")` GPU 串行登记见 tests/AGENTS.md）；本目录自身文件全环境可跑——唯一例外 `test_detection_regression.py`（#1420 检出链回归）需真 headless Edge 出图，同 webgl 四件 skipif/串行纪律。

## 文件词典

- `conftest.py` — 把 tests/simulator/ 加入 sys.path，使本目录与 optix/ 子目录复用 render_testkit（FakeJpegRenderer / make_render_state 等）。
- `contract.py` — WebGL/OptiX 共享渲染契约（#926 自动业务契约闸，单点断言两 adapter 复用，非 pytest 收集文件）：形状/dtype、渲染无副作用、六方块色检出与 VirtualCamera.project 投影对齐（互相排除跨色检出）、双光源正交、材质档只动对应表面（含 PBR 高光 #959）、畸变方向对齐 project_camera、任务卡纹理方向（#955）；只经 SceneRenderer/CaptureService 公开接口驱动，色检测（生产 ColorDetector）与投影 oracle 走生产实现；`assert_renderer_contract` 被 webgl/optix 两 adapter 的 GPU 测试消费，async 测试经 asyncio.to_thread 包裹。六色门与畸变节色域判断走**契约颜色档案**（`contract_colors/`，#1956）——渲染输出与实机色带存在引擎性偏差（如 raster 紫反照率 145 → 输出 153 撞紫粉死区），档案路径与实机生产方式（标定页采色、PROFILE_THEN_DEFAULT）同构；缺档案色回退默认阈值。
- `collect_contract_profile.py` — 契约颜色档案维护脚本（#1956，非 pytest 收集文件，需浏览器与 GPU）：渲染观感/光照/色表变化致契约检出失败时重采——三渲染引擎各渲一帧契约摆位，六色块顶面中心走生产 `sample_color_region` 采样，追加更新 `contract_colors/`（每引擎一样本/色，编译为多 matcher 并列）；勿手改档案数值。
- `contract_colors/` — 契约颜色档案（#1956 测试资产，waypoint=contract）：三引擎（raster/pathtrace/optix）×六色生产采样入库，经 `ColorProfileStore.profile_for` 编译消费。
- `test_card_texture.py` — 任务卡像素契约 L0（render/card_texture.py，#960）：CardTextureService 是任务卡解码/占位/指纹全仓唯一实现——灰度/BGR/BGRA 白底合成规范化、坏图抛错、无图占位确定性、像素指纹语义（同像素不同编码同指纹、跨槽不同）、缓存并发值语义；上传端点行为由 tests/simulator/test_panel_app.py 覆盖，JS 侧 RGB→RGBA 展开由 panel_js/card_texture.test.mjs 锁。
- `test_selection.py` — select_capture_renderer 选择矩阵（#925/#961/ADR 0025）：表驱动覆盖全部配置/能力组合、严格模式、only-unavailable 降级、prepare 故障不降级、清理与冻结结果 RendererSelection 身份断言（auto 降级后的真后端 + OptiX 档名）；probes/factories 全部注入替身，不触碰真实探测，全环境可跑。
- `test_state.py` — RenderState 两阶段快照（render/state.py L1，#960）：snapshot 第一阶段锁内冻结世界读数、第二阶段锁外解码出规范化 card_textures 并清空 image_bytes——最终快照只暴露规范纹理（原始字节不构成第二条渲染路径）、返回后换卡不改变旧快照；解码数学由 test_card_texture.py（L0）锁，此处只断行为。
- `test_textures.py` — Python 程序纹理规范资源（#956/#1416/#1417；生成类五例打 `xdist_group("texture_generation")` 串行——全尺寸 numpy 生成内存带宽密集，并发实例互拖 2 倍（#1416 评审 P2-3），与 render_gpu 同模式）：paper v1/v2（#1416 升版：v1 golden 原值保留 + v2 瑕疵层 golden/白度下限/量程扩张）、steel v1、foam v1、print_mottle v1（#1417 贴纸/槽色块打印斑驳：golden 指纹 + ≤±3% 幅度红线 + 确定性缓存）与 v2（2026-09 渲染对齐真机：albedo 亮底暗斑 + roughness/normal 半光膜微表面三件套——golden 指纹 + 暗尾/rel_std/均值档锚）契约与生成缓存复用、未知版本显式报错、registry 可插拔与生成器输出校验。

## 子目录

- `optix/` — OptiX 渲染后端测试（能力探测/adapter/参数转换/真 GPU 契约），见 [optix/AGENTS.md](optix/AGENTS.md)
- `webgl/` — WebGL 渲染后端测试（光栅/路径追踪/协议/能力探测），见 [webgl/AGENTS.md](webgl/AGENTS.md)

---
写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
