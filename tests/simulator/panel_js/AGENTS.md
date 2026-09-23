# tests/simulator/panel_js/ — 仿真 Web 面板/scene 前端纯逻辑 node 单测

node 内置 test runner（无需 npm），仓库根运行 `node --test "tests/simulator/panel_js/*.test.mjs"`；被测对象为 `src/simulator/web/static/` 的 panel_logic.js 与 scene/ 模块。行为防护与 pytest 双轨：本目录锁前端纯逻辑，后端端点行为由 `tests/simulator/test_panel_*.py` 覆盖。依赖分层：多数文件零依赖纯逻辑；`lights`/`card_texture`/`post`/`camera_box`/`scene_entities` import three，经 `three_vendor_loader.mjs` 注册 resolve 钩子映射 vendor（git 跟踪入库，fresh checkout 自带），vendor 缺失整体 skip（登记见 tests/AGENTS.md）。

## 文件词典

- `camera_fov.test.mjs` — panel_logic.js 相机视场角纯逻辑（#1413）：CAMERA_FOV_UI 范围/步进/默认与服务端 config/mount.py（CAMERA_FOV_MIN/MAX_DEG、DEFAULT_CAMERA_FOV_DEG）同口径（40~80°、默认 60°）、cameraFovRequest 载荷组装（度，键名与档案 camera 节 horizontal_fov_deg 一致）、flattenCameraFovResponse 回显铺平；后端端点行为由 test_panel_camera_fov.py 覆盖。
- `card_texture.test.mjs` — scene/card_texture.js 任务卡纹理缓存/校验（#960）：applyCardTextureUpdates 的 RGB8→RGBA8 展开（alpha=255、通道序保留、行序预翻转）、纹理挂 mesh（map 引用 + 材质底色让位）、同槽换图 dispose 旧纹理/缺 ref 错 fingerprint 显式抛错、applyCachedCardTextures 幂等/首帧只更新缓存；THREE 经依赖注入 fake（只伪造 DataTexture I/O），像素 fixture 手写小数组（Python 解码数学由 render/test_card_texture.py 锁，不重复断言）。
- `distortion.test.mjs` — panel_logic.js 畸变纯逻辑（#795）：DISTORTION_PARAMS 五系数键序 = OpenCV 惯例（与 simulator.yaml camera 节 / project_camera / GLSL 后处理同序，每参数带注释）、distortionRequest 全量载荷组装、flattenDistortionResponse 回显铺平。
- `lighting.test.mjs` — panel_logic.js 环境光档纯逻辑（#795 双光源模型）：LIGHTING_LABELS 三档文案、lightingOptions 选项映射（value = lights.js 预设键、缺 label 回落键名，面板不硬编码第二份预设清单）、lightingRequest 载荷；腕部光无下拉（DO_00 协议独占）不在本模块。
- `lights.test.mjs` — scene/lights.js 双光源正交性（#795/#923）：环境档切换不动腕部层、腕部开关不动环境层、applyLighting 全量应用推入定义（预设 + 阴影贴图参数）、腕部光初始默认关/挂相机盒、pathtrace 显式灯顺序优先于随机 UUID（#948）；需 vendor 在场（skip 守卫）。
- `materials.test.mjs` — scene/materials.js + panel_logic.js 材质映射与应用（#742/#752 PR-3/#923 完整档案 Python 推入）：SURFACES 两表面、materialFromProfile 参数直传（缺键防御性抛错）、applyMaterials 按 {surface: 完整档案} 换材质（归属错配/出图页声明纹理缺 binding 抛错、面板观察窗通道跳过纹理挂载 #990）、materialOptions/materialRequest 激活载荷。
- `optix_profile.test.mjs` — panel_logic.js OptiX 档位纯逻辑（#961/ADR 0025 决策 8）：四档 label（full_resolution 固定「全分辨率」）、optixProfileOptions 选项映射、optixProfileRequest 载荷、flattenOptixProfileResponse 状态规整（非 OptiX 后端回显档位清单、畸变字段安全缺省不误判可用）。
- `panel_arm.test.mjs` — panel_logic.js 机械臂控制与场景锁纯逻辑（issue #457）：jogStepFor 步长随轴类型（平移 mm/旋转 °）、jogRequest/gotoRequest 载荷（mm→米换算、与真机 GUI manualPose 口径一致）、canDrag 场景锁/工作台锁两级拖拽判定。
- `panel_logic.test.mjs` — panel_logic.js 拖拽会话核心（issue #487 + #441/#443 回归）：抓取偏移 = 对象中心 − 按下点（中心不吸附鼠标、多次 move 不累计漂移、z 全程不置 0）、submitLocal 工作台 yaw 刚体变换（与 SimWorld.base_to_table 一致）、shouldApplyPoll 轮询冻结/epoch 作废、shouldFinalizeDrag 提交收尾判定（嵌套拖拽 epoch 已变时不收尾，issue #1107）、骑板判定（镜像后端 TRAY_RIDE_Z_TOL=5e-3、gripped 不算骑板）。
- `panel_mount.test.mjs` — panel_logic.js 工具头调参纯逻辑（issue #469）：MOUNT_GROUPS camera 六参 + suction 四参（与 simulator.yaml/ADR 0018 同构，camera.rz 全角度合法 ±π #533）、mountRequest 平铺 values → 两节请求体、flattenMountResponse 回显铺平。
- `panel_ux.test.mjs` — panel_logic.js 点选/钳制/吸盘纯逻辑（issue #503/#508）：clampToFence/dragHalfSize/clampDragPreview 前端钳制镜像（与服务端 SimWorld.clamp_point_to_fence 同语义，yaw≠0 经局部系换算）、selectionActions 按钮可用性矩阵、rotateYawRequest 载荷、shouldRunSuctionPump 泵态唯一真源。
- `post.test.mjs` — scene/post/（finish.js + tone_map.js）中间缓冲类型契约（#1110）：finishTarget 默认 UnsignedByteType+MSAA 4×（光栅场景目标档，raster 末档不保证浮点扩展）、PT 链传 HalfFloatType（降噪线性 HDR 不被定点钳 [0,1]）、缓存键含 type（同尺寸不同类型重建）、toneTarget 恒 HalfFloatType；需 vendor 在场（skip 守卫）。
- `scene_camera_box.test.mjs` — scene/camera_box.js 相机盒安装姿态四元数（#1113）：`cameraBoxQuaternion = Rz(rz)⊗Ry(ry)⊗Rx(rx)` 与 Python `robot_protocol.pose.rpy_to_quaternion`（Z-Y-X 序）逐用例对拍（rz≈-90° 真机拍照位 + 非零倾角交叉，独立 oracle 不互引用）；`applyView` 只乘 Ry⊗Rx 时代相机盒在 rz≠0 不转的回归锁；静态 import three，需 vendor 在场（skip 守卫）。
- `scene_entities.test.mjs` — scene/entities.js 实体构建契约（#1421 九色）：buildEntities 按 view 逐块建网格且边长取 blocks[].edge（几何公开 parameters 锁 0.03/0.028 两档，与 OptiX 实例缩放同源）、槽色块只按 view.tray.slots 构建（三色无槽位）、COLOR_RGB 九键完备、贴纸 v2/槽色块 v1 打印斑驳调制图分叉挂接 + 白坯本体保留 grain（#1417 + 2026-09 渲染对齐，纹理经表面纹理缓存替身预置）；方块细颗粒纹理的 canvas 2d 以最小 I/O 替身伪造（噪声数学不在断言面）；静态 import three，需 vendor 在场（skip 守卫）。
- `scene_math.test.mjs` — scene/camera_math.js 相机矩阵数学（issue #752）：投影矩阵按 fx/fy/cx/cy/近远面组装（针孔公式，JS 不含内参推导）、近远面 NDC z 映射（OpenGL 深度约定）、视锥体边由内参反推、主点方向投图像中心；Python 侧对防线为 render/webgl/test_protocol.py。
- `surface_texture.test.mjs` — scene/surface_texture.js 表面纹理缓存（#956/#1112）：R8 → RGBA(v,v,v,255) 展开（值复制进 G 通道——roughnessMap 两引擎采样 .g，RedFormat 的 G 恒 0 会致粗糙度归零成镜面；与 OptiX create_texture_resource 打包同构）、RGB8 → RGBA 通道序/alpha/行序预翻转回归锁、同 id 幂等/换指纹替换并 dispose、refs 缓存缺失/指纹不匹配/未知编码/长度不匹配抛错；THREE 经依赖注入 fake。
- `textures.test.mjs` — scene/textures/ 纯逻辑（拟真渲染）：prng.js（mulberry32 同种子确定性、hash2i 坐标无关确定性、valueNoise/fbm 值域）与 tray_print.js 版式数学 trayRingLayout（槽位局部坐标与 applyView 槽色块同一变换、环矩形清单）；canvas 栅格化外观由人眼把关（#743 口径）。
- `tray_line_width.test.mjs` — panel_logic.js 托盘框线线宽纯逻辑（#1350）：TRAY_LINE_WIDTH_UI 范围/默认与服务端 config/mount.py 同口径（0.1~0.6mm、默认 0.2mm）、trayLineWidthRequest 毫米→米载荷、flattenTrayLineWidthResponse 米→毫米回显。
- `three_vendor_loader.mjs` — node ESM resolve 钩子：把 scene 模块的裸导入 "three" 映射到 vendor 相对路径（浏览器侧同一映射由 index.html importmap 完成）；lights/card_texture/post/scene_entities 测试注册后动态 import；不判 vendor 存在性（skip 守卫在各测试文件自带）。
- `tone_map.test.mjs` — scene/post/tone_map_math.js neutralToneMap 固定向量基准（#908/#923，three r170 NeutralToneMapping 同公式）：暗部直通/黑恒等/强光压缩去饱和/纯白 shoulder 曲线/固定输入输出向量组——改公式必须 GLSL 两处同改并更新本测试；OptiX/CUDA 镜像对拍基准；测试只锁向量不复刻公式。

---
写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
