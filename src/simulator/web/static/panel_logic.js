// SPDX-License-Identifier: Apache-2.0
// 仿真 Web 面板纯逻辑模块（issue #487）：拖拽交互中不依赖 three.js / DOM 的部分。
// 无任何外部依赖，node 可直接 import 做单测（本目录 package.json 声明 type:module）；
// 浏览器端由 app.js 经相对路径 import。three.js 对象操作（mesh/quaternion/raycast/
// 渲染）留在 app.js 壳层：事件监听 → 调本模块纯函数 → 摆 three 对象。
//
// 抽取范围（issue #487 定案，行为防护由 node 单测承担）：
// - 抓取偏移计算（对象中心跟随鼠标 + 抓取偏移，#441）
// - 拖拽全程 z 保持（#443 回归核心：pointermove 不得把 z 置 0）
// - 松手提交换算 submitLocal（基系点 + 工作台位姿 → 局部系 x/y，对象 yaw 原样保留）
// - 冻结/epoch 作废语义（#437 的纯判定：拖拽期间发出的在途轮询在解冻后作废）

// ---------- 抓取偏移（issue #441） ----------

// 抓取偏移：对象中心（基系）− 鼠标按下点（基系）。拖动全程保持该偏移，让对象
// 跟随鼠标移动而中心不吸附到鼠标上（#441 语义）。
export function computeGrabOffset(centerX, centerY, pointerX, pointerY) {
  return { x: centerX - pointerX, y: centerY - pointerY };
}

// 拖拽预览中心：对象中心（基系）= 鼠标点 + 按下时的抓取偏移。直接按偏移摆绝对
// 位置、不累计增量——增量累加会随每次 pointermove 漂移（#441）。
export function dragPreviewCenter(pointerX, pointerY, offset) {
  return { x: pointerX + offset.x, y: pointerY + offset.y };
}

// ---------- 拖拽会话状态机（#443 回归核心） ----------

// pointerdown 建立拖拽会话：记录抓取偏移 + 按下时对象的 z。z 全程保持按下值，
// pointermove 不得把 z 置 0（#443：旧实现 pointermove 把 z 强置 0，方块拖拽下沉
// 半个边长；松手后由视图重摆回真实值）。
export function createDragSession(kind, centerX, centerY, pointerX, pointerY, z) {
  return {
    kind,
    offset: computeGrabOffset(centerX, centerY, pointerX, pointerY),
    z,
  };
}

// pointermove 预览位置：对象中心 = 鼠标点 + 抓取偏移，z 原样保留（#443 回归）。
export function dragMove(session, pointerX, pointerY) {
  const center = dragPreviewCenter(pointerX, pointerY, session.offset);
  return { x: center.x, y: center.y, z: session.z };
}

// ---------- 松手提交换算（#441） ----------

// 基系点 → 工作台局部系 x/y：工作台 yaw 平面刚体变换，与 SimWorld.base_to_table
// 一致（POST 载荷 = 工作台局部系）。对象 yaw 由调用方原样保留（不在此换算内）。
export function submitLocal(workbench, basePoint) {
  const c = Math.cos(workbench.yaw);
  const s = Math.sin(workbench.yaw);
  const dx = basePoint.x - workbench.x;
  const dy = basePoint.y - workbench.y;
  return { x: c * dx + s * dy, y: -s * dx + c * dy };
}

// ---------- 冻结/epoch 作废语义（issue #437） ----------

// 轮询结果是否应当应用到场景：force 强制应用；冻结期间不应用；解冻后 epoch
// 不一致（请求在拖拽期间发出）作废，防止旧视图延后到达覆盖新状态（#437）。
export function shouldApplyPoll({ epoch, currentEpoch, frozen, force = false }) {
  if (force) return true;
  if (frozen) return false;
  return epoch === currentEpoch;
}

// 拖拽提交收尾判定（issue #1107）：pointerup 提交 `await postView` 期间若插入了新
// 拖拽（其 pointerdown 已递增 viewEpoch），旧提交的 tail 不得强制应用/解冻——否则
// 会作废新拖拽的冻结/epoch 保护，使其被 10Hz 轮询反复覆盖（#437 闪动回归）。提交
// 开始时记下 epochAtSubmit，恢复后比较：epoch 未变 = 无嵌套拖拽，照常收尾；已变 =
// 交给新拖拽自己的 pointerup 收尾。单拖拽路径下恒相等，行为零变化。
export function shouldFinalizeDrag({ epochAtSubmit, currentEpoch }) {
  return currentEpoch === epochAtSubmit;
}

// ---------- 机械臂控制纯逻辑（issue #457） ----------

// 速度挡位（与 simulator.motion.motion_executor.MOTION_PROFILES 对齐，默认 MEDIUM）。
// 步长预设与 CONTEXT.md「人工六自由度点动」对齐：平移 0.1/0.5/1/2/5/10 mm、
// 旋转 0.1/0.5/1/2/5°，默认 0.5。
export const GEARS = ["VERY_SLOW", "SLOW", "MEDIUM", "FAST", "VERY_FAST"];
export const DEFAULT_GEAR = "MEDIUM";
export const JOG_AXES = ["x", "y", "z", "rx", "ry", "rz"];
export const TRANS_AXES = ["x", "y", "z"];
export const TRANS_STEP_PRESETS = [0.1, 0.5, 1, 2, 5, 10];
export const ROT_STEP_PRESETS = [0.1, 0.5, 1, 2, 5];
export const DEFAULT_TRANS_STEP = 0.5;
export const DEFAULT_ROT_STEP = 0.5;

// 点动步长：平移轴用平移步长（mm），旋转轴用旋转步长（°）。
export function jogStepFor(axis, transStep, rotStep) {
  return TRANS_AXES.includes(axis) ? transStep : rotStep;
}

// 点动请求载荷（REST POST /api/arm/jog）：step 平移 mm / 旋转 °，dir ∈ {+1, -1}。
export function jogRequest(axis, dir, transStep, rotStep, gear = DEFAULT_GEAR) {
  return { axis, dir, step: jogStepFor(axis, transStep, rotStep), gear };
}

// 直达请求载荷（REST POST /api/arm/goto）：manualPose.x/y/z 为 mm、rx/ry/rz 为 °，
// 服务端载荷 x/y/z 为米（与其余 sim REST 端点米制一致）、rx/ry/rz 为度。
export function gotoRequest(manualPose) {
  return {
    x: manualPose.x / 1000,
    y: manualPose.y / 1000,
    z: manualPose.z / 1000,
    rx: manualPose.rx,
    ry: manualPose.ry,
    rz: manualPose.rz,
  };
}

// ---------- 拖拽允许判定（issue #457 场景锁） ----------

// 场景锁 = 总闸（锁全部拖拽）；workbench.locked 只锁工作台。返回 false 时拖拽
// 不建立会话（前端禁拖 + 服务端 409 兜底）。
export function canDrag(kind, { sceneLocked, workbenchLocked }) {
  if (sceneLocked) return false;
  if (kind === "workbench" && workbenchLocked) return false;
  return true;
}

// ---------- 工具头安装参数调参纯逻辑（issue #469） ----------

// 参数分组（camera 六参 / suction 四参，与 simulator.yaml / ADR 0018 同构）：
// 每参数含键、展示标签与滑块宽松范围（min/max/step）。**不预设硬边界**——滑块只给
// 宽松刻度，数值输入可超出滑块范围，非法值由服务端 SuctionSpring 构造校验经
// 409/422 透出显示（相机参数无校验，直写即生效）。camera.rz 为绕法兰安装轴的
// 物理安装转角（全角度合法，issue #533），滑块给 ±π 宽松刻度。
export const MOUNT_GROUPS = [
  {
    key: "camera",
    title: "相机（法兰局部系：位置偏移 米 / 安装姿态角 弧度）",
    params: [
      { key: "dx", label: "dx", min: -0.3, max: 0.3, step: 0.001 },
      { key: "dy", label: "dy", min: -0.3, max: 0.3, step: 0.001 },
      { key: "dz", label: "dz", min: -0.3, max: 0.3, step: 0.001 },
      { key: "rx", label: "rx", min: -0.5, max: 0.5, step: 0.001 },
      { key: "ry", label: "ry", min: -0.5, max: 0.5, step: 0.001 },
      { key: "rz", label: "rz", min: -3.1416, max: 3.1416, step: 0.001 },
    ],
  },
  {
    key: "suction",
    title: "吸盘（法兰局部系：安装点下垂 米 / 倾角 弧度 / 静止长度 米）",
    params: [
      { key: "mount_drop", label: "mount_drop", min: 0.0, max: 0.2, step: 0.001 },
      { key: "tilt_sx", label: "tilt_sx", min: -0.5, max: 0.5, step: 0.001 },
      { key: "tilt_sy", label: "tilt_sy", min: -0.5, max: 0.5, step: 0.001 },
      { key: "rest_length", label: "rest_length", min: 0.01, max: 0.2, step: 0.001 },
    ],
  },
];

// 载荷组装：当前各参数值（键 = `camera.dx` 平铺形式）→ REST POST /api/toolhead/mount
// 请求体。groups = 本次发送的分组键（缺省全量）——面板按「变更分组」只发送发生过变更
// 的分组（issue #1106）：仅 camera 节时服务端走字段直写不重建引擎，含 suction 节才
// rematerialize（ADR 0018 分治）；恒发全量会把相机微调也打进重建重路径。未知分组键
// 抛错（错误该抛就抛，不静默产出非法请求体）。
export function mountRequest(values, groups = MOUNT_GROUPS.map((g) => g.key)) {
  const body = {};
  for (const key of groups) {
    const group = MOUNT_GROUPS.find((g) => g.key === key);
    if (!group) throw new Error(`未知工具头安装参数分组: ${key}`);
    const section = {};
    for (const p of group.params) {
      section[p.key] = Number(values[`${group.key}.${p.key}`]);
    }
    body[group.key] = section;
  }
  return body;
}

// 回显铺平：GET /api/toolhead/mount 响应（camera/suction 两节）→ 平铺 values
// （键 = `camera.dx` 形式），供滑块/数值输入初始化。调用方只消费一个平铺 map。
export function flattenMountResponse(data) {
  const values = {};
  for (const group of MOUNT_GROUPS) {
    for (const p of group.params) {
      values[`${group.key}.${p.key}`] = data[group.key][p.key];
    }
  }
  return values;
}

// ---------- 拖拽钳制前端镜像（issue #503，服务端 clamp_point_to_fence 为权威） ----------

// 工作台局部系点 → 基坐标系点（submitLocal 的逆变换，与 SimWorld.table_to_base 一致）。
// 钳制后的局部落点换回基系摆对象预览用；z 不在平面变换内（由调用方/视图保持）。
export function tableToBase(workbench, localPoint) {
  const c = Math.cos(workbench.yaw);
  const s = Math.sin(workbench.yaw);
  return {
    x: workbench.x + c * localPoint.x - s * localPoint.y,
    y: workbench.y + s * localPoint.x + c * localPoint.y,
  };
}

// 拖拽钳制纯函数（与服务端 SimWorld.clamp_point_to_fence 同语义）：工作台局部系点
// 每轴钳到 [−extent+half, extent−half]。围栏 = 以工作台为中心、随 yaw 旋转、半边长
// extent 的正方形；落点在局部系里正是轴对齐正方形（纯 yaw 刚体变换下「局部系轴对齐
// 正方形 ⇔ 基系正方形」严格成立），故每轴独立钳制即可。extent 由调用方从视图
// geometry.table_half_extent 传入（不写死数字）。
export function clampToFence(x, y, halfX, halfY, extent) {
  return {
    x: Math.min(Math.max(x, halfX - extent), extent - halfX),
    y: Math.min(Math.max(y, halfY - extent), extent - halfY),
  };
}

// 对象半尺寸（工作台局部系，米，按拖拽/点选 kind 读视图）：方块 = 半边长
// blockEdge/2（调用方按被拖块从 view.blocks[].edge 取——六色 30mm、青/粉/棕
// 28mm，#1421）、托盘 = 板半宽/半高 plate_half_x/y、任务卡 = 卡半宽/半高
// card_half_x/y；工作台自身无半尺寸（不钳制）返回 null。
export function dragHalfSize(kind, geometry, blockEdge) {
  if (kind === "block") {
    const half = blockEdge / 2;
    return { x: half, y: half };
  }
  if (kind === "tray") return { x: geometry.plate_half_x, y: geometry.plate_half_y };
  if (kind === "card") return { x: geometry.card_half_x, y: geometry.card_half_y };
  return null;
}

// 拖拽预览钳制（issue #503 前端镜像）：基系预览中心 → 工作台局部系钳到围栏内 →
// 换回基系。服务端为权威（POST 落点由服务端再钳一次，语义幂等），本函数保证拖拽
// 过程中/松手前所见即最终落点，消除"拖出去了又弹回来"的跳变。half = dragHalfSize
// 的结果（工作台为 null → 原值返回）；z 若在 basePoint 上则原样透传（#443 z 保持）。
export function clampDragPreview(workbench, basePoint, half, extent) {
  if (!half) return { x: basePoint.x, y: basePoint.y, ...(basePoint.z !== undefined ? { z: basePoint.z } : {}) };
  const local = submitLocal(workbench, basePoint);
  const clamped = clampToFence(local.x, local.y, half.x, half.y, extent);
  const base = tableToBase(workbench, clamped);
  return { x: base.x, y: base.y, ...(basePoint.z !== undefined ? { z: basePoint.z } : {}) };
}

// 托盘拖拽"骑板方块"随动预览（issue #549，服务端为权威）

// 托盘拖拽期间"骑在托盘板上"的方块：返回 { [color]: { dx, dy } }——每个骑板方块
// 中心（基系）相对托盘中心（基系）的偏移，pointermove 时按偏移把方块 mesh 随托盘
// 实时平移预览。判定口径 = 服务端权威语义的前端镜像（服务端在松手提交时做权威
// 随动）：① state !== "gripped"（不被吸着，避免跟拖被吸方块）；② 方块中心在托盘板
// 矩形内——托盘基系朝向 = tray.yaw + workbench.yaw（与后端 table_yaw_to_base 同语义，
// 视图已给局部 yaw 与工作台 yaw，直接相加不重算旋转数学），换算到托盘局部系后
// |tx| ≤ plate_half_x、|ty| ≤ plate_half_y；③ 方块中心 z 贴板面：
// |pose3d.z − (plate_thickness + block.height/2)| ≤ 1e-3（镜像后端 world.py
// TRAY_RIDE_Z_TOL=1e-3，服务端权威；直立方块静置时中心高 = 板厚 + 半高——#1422
// 高度 per-block，半高按块取 blocks[].height；翻倒方块为预览近似，服务端权威）。
// 几何尺寸一律读视图（单一事实源），不写死常量。
export function trayRiderOffsets(view) {
  const tray = view.tray;
  const wb = view.workbench;
  const geometry = view.geometry;
  // 托盘基系朝向 yaw = 局部 yaw + 工作台基系 yaw（SimWorld.table_yaw_to_base 同语义）；
  // 视图已给两者，直接相加，不重复实现四元数旋转数学
  const yaw = tray.yaw + wb.yaw;
  const c = Math.cos(yaw);
  const s = Math.sin(yaw);
  const halfX = geometry.plate_half_x;
  const halfY = geometry.plate_half_y;
  const riders = {};
  for (const block of view.blocks) {
    if (block.state === "gripped") continue; // ① 不被吸着
    // ③ 中心 z 贴板面（不在板面上/被抬起都排除）：板厚 + 半高（#1422 按块取）
    const restZ = geometry.plate_thickness + block.height / 2;
    if (Math.abs(block.pose3d.z - restZ) > 1e-3) continue;
    const dx = block.pose3d.x - tray.pose3d.x;
    const dy = block.pose3d.y - tray.pose3d.y;
    // 基系差 → 托盘局部系（绕托盘 yaw 逆旋转，与 base_to_table 同型）：② 板内判定
    const tx = c * dx + s * dy;
    const ty = -s * dx + c * dy;
    if (Math.abs(tx) > halfX || Math.abs(ty) > halfY) continue;
    riders[block.color] = { dx, dy };
  }
  return riders;
}

// ---------- 点选对象操作纯逻辑（issue #503） ----------

// 点选对象 → 按钮可用性矩阵：方块选中 = 单块扶正 + 全部扶正 + yaw；托盘/任务卡选中
// = 仅 yaw（单块扶正禁用）；**无选中 = 仅全部扶正可用**（"一键把所有方块立正"是全局
// 操作，不依赖选中态，issue #503 US 18）；场景锁定时扶正/yaw 全部禁用（与拖拽禁用
// 同一锁定态来源：锁定场景不锁臂，但锁姿态人工干预）。持有中方块由后端拒绝并返回
// reason（前端 postPanelAction 提示，与吸盘按钮失败提示同款风格）。
export function selectionActions(selection, { sceneLocked }) {
  if (sceneLocked) {
    return { rightBlock: false, rightAllBlocks: false, rotateYaw: false };
  }
  if (!selection) {
    return { rightBlock: false, rightAllBlocks: true, rotateYaw: false };
  }
  return {
    rightBlock: selection.kind === "block",
    rightAllBlocks: true,
    rotateYaw: selection.kind === "block" || selection.kind === "tray" || selection.kind === "card",
  };
}

// rotate_yaw 请求载荷（POST /api/panel/rotate_yaw 契约）：target = block:<color> /
// tray / card:<slot> + delta_deg（度，±5/±45 档位由 UI 按钮决定）。未知类型抛错
// （错误该抛就抛，不静默产出非法 target）。
export function rotateYawRequest(selection, deltaDeg) {
  const kind = selection.kind;
  const target =
    kind === "block" ? `block:${selection.color}` : kind === "tray" ? "tray" : kind === "card" ? `card:${selection.slot}` : null;
  if (target === null) throw new Error(`未知点选对象类型: ${kind}`);
  return { target, delta_deg: deltaDeg };
}

// 吸盘工作音播停判定（issue #508）：以面板视图 toolhead.pump_on（泵态真源）为唯一
// 判定——真泵开着就抽气、关了就停，与是否已持有无关（泵开未吸到同样响）。TCP 协议
// 侧造成的开关经视图轮询同样进入本判定，无需依赖 grip/release 响应。
export function shouldRunSuctionPump(pumpOn) {
  return pumpOn === true;
}

// ---------- 环境光档纯逻辑（#795 双光源模型；原 #752 PR-2 / #747 整档光影模式） ----------

// 环境光档展示文案覆盖。**选项集合（存在哪些档）不由本表决定**——由调用方从
// scene/lights.js 的 LIGHTING_PRESETS 键传入（唯一数据源，app.js 传
// Object.keys），本表只是 label 文案覆盖、缺省回落键名（新增档位不写本表也能
// 在下拉显示）——面板不硬编码第二份预设清单。腕部光无下拉：开关由 DO_00 协议
// 独占（面板只读，状态栏灯光行反映 toolhead.light_on）。
export const LIGHTING_LABELS = {
  default: "标准顶光",
  dim: "压暗",
  ambient_only: "残余环境光",
};

// 预设键数组 → 下拉选项 [{value, label}]：value = lights.js 预设键（POST 载荷原样
// 使用），label = 展示文案（LIGHTING_LABELS 覆盖，缺省回落键名）。
export function lightingOptions(presetIds) {
  return presetIds.map((value) => ({ value, label: LIGHTING_LABELS[value] ?? value }));
}

// 切换请求载荷（POST /api/render/lighting 契约）：{preset: <lights.js 环境光档键>}。
export function lightingRequest(presetId) {
  return { preset: presetId };
}

// ---------- 镜头畸变调参纯逻辑（#795） ----------

// 五系数定义（OpenCV 惯例，与设备档案 camera.distortion 节 / project_camera / GLSL
// 后处理同序）：每参数含键、展示标签与**逐参数注释**（说明该参数扭的是哪种形变、
// 正/负值各是什么视觉效果——owner 要求面板注释到每个参数）。纯数值输入，无硬边界
// （任何实数都有数学意义，极端值只是画面难看；非法输入由 pydantic 422 透出）。
export const DISTORTION_PARAMS = [
  {
    key: "k1",
    label: "k1",
    note: "一阶径向畸变主项：离画面中心越远，像素被拉/压得越狠。负值=桶形（直边中部向外鼓，广角镜头常见）；正值=枕形（四角向外拉）",
  },
  {
    key: "k2",
    label: "k2",
    note: "二阶径向修正（r⁴ 项）：主要修正画面边缘区域的弯曲程度，配合 k1 细调",
  },
  {
    key: "p1",
    label: "p1",
    note: "切向畸变 x 分量：镜头与传感器不平行导致的图像单向歪斜（沿水平方向的剪切感）",
  },
  {
    key: "p2",
    label: "p2",
    note: "切向畸变 y 分量：同 p1，沿垂直方向的剪切感",
  },
  {
    key: "k3",
    label: "k3",
    note: "三阶径向修正（r⁶ 项）：只管最极端的画面边缘，广角/鱼眼镜头才用得到",
  },
];

// 调参请求载荷（POST /api/camera/distortion 契约）：五系数全量（服务端全量必填）。
export function distortionRequest(values) {
  const body = {};
  for (const p of DISTORTION_PARAMS) {
    body[p.key] = Number(values[p.key]);
  }
  return body;
}

// 回显铺平：GET /api/camera/distortion 响应 → 平铺 values（键 = 系数名），
// 供数值输入初始化；null（渲染器无畸变能力）原样透传为 0 显示前的判定依据。
export function flattenDistortionResponse(data) {
  const values = {};
  for (const p of DISTORTION_PARAMS) {
    values[p.key] = data[p.key];
  }
  return values;
}

// ---------- 相机视场角调参纯逻辑（#1413：物理变焦语义） ----------

// 面板显示单位 = 度，协议/档案单位同构（horizontal_fov_deg 度）。可调范围与
// 默认值与服务端 config/mount.py（CAMERA_FOV_MIN/MAX_DEG、DEFAULT_CAMERA_FOV_DEG）
// 同口径——服务端校验是权威，本表只作 UI 约束（40~80°，物理变焦语义：出图视场
// 随动，fx 由快照侧按 fov 重算）。
export const CAMERA_FOV_UI = { minDeg: 40, maxDeg: 80, stepDeg: 1, defaultDeg: 60 };

// 调参请求载荷（POST /api/camera/fov 契约）：度，数值化。
export function cameraFovRequest(fovDeg) {
  return { horizontal_fov_deg: Number(fovDeg) };
}

// 回显铺平：GET /api/camera/fov 响应 → 数值输入显示值（度）。
export function flattenCameraFovResponse(data) {
  return data.horizontal_fov_deg;
}

// ---------- 通光量调参纯逻辑（#1414：线性域曝光增益） ----------

// 面板显示单位 = 协议/档案单位（线性增益倍数，无量纲）。可调范围与默认值与
// 服务端 config/mount.py（EXPOSURE_MIN/MAX、DEFAULT_EXPOSURE）同口径——服务端
// 校验是权威，本表只作 UI 约束（0.25~4.0 通光量量程；不做自动曝光模拟）。
export const EXPOSURE_UI = { min: 0.25, max: 4, step: 0.05, default: 1 };

// 调参请求载荷（POST /api/camera/exposure 契约）：倍数，数值化。
export function exposureRequest(exposure) {
  return { exposure: Number(exposure) };
}

// 回显铺平：GET /api/camera/exposure 响应 → 数值输入显示值（倍数）。
export function flattenExposureResponse(data) {
  return data.exposure;
}

// ---------- 出图颗粒调参纯逻辑（#1419：线性域均匀亮度噪声 ±） ----------

// 面板显示单位 = 协议/档案单位（线性域幅度，无量纲）。可调范围与默认值与
// 服务端 config/mount.py（GRAIN_MIN/MAX、DEFAULT_GRAIN）同口径——服务端校验
// 是权威，本表只作 UI 约束（0.0~0.05 颗粒量程，0 = 关闭；默认 0.012 对齐
// 真机实测）。
export const GRAIN_UI = { min: 0, max: 0.05, step: 0.001, default: 0.012 };

// 调参请求载荷（POST /api/camera/grain 契约）：线性域幅度，数值化。
export function grainRequest(grain) {
  return { grain: Number(grain) };
}

// 回显铺平：GET /api/camera/grain 响应 → 数值输入显示值（线性域幅度）。
export function flattenGrainResponse(data) {
  return data.grain;
}

// ---------- 托盘框线线宽调参纯逻辑（#1350） ----------

// 面板显示单位毫米，协议/yaml 单位米（换算唯一实现在本节，业务代码不各自乘除）。
// 可调范围与默认值与服务端 config/mount.py（TRAY_LINE_WIDTH_MIN/MAX_M、
// DEFAULT_TRAY_LINE_WIDTH_M）同口径——服务端校验是权威，本表只作 UI 约束。
export const TRAY_LINE_WIDTH_UI = { minMm: 0.1, maxMm: 0.6, stepMm: 0.05, defaultMm: 0.2 };

// 调参请求载荷（POST /api/tray-print/line-width 契约）：毫米 → 米。
export function trayLineWidthRequest(widthMm) {
  return { ring_line_width: Number(widthMm) / 1000 };
}

// 回显铺平：GET 响应（米）→ 数值输入显示值（毫米）。
export function flattenTrayLineWidthResponse(data) {
  return data.ring_line_width * 1000;
}

// ---------- 方块高度调参纯逻辑（#1422：逐块高度可调） ----------

// 面板显示单位毫米，协议/档案单位米（换算唯一实现在本节，业务代码不各自乘除，
// 与 TRAY_LINE_WIDTH_UI 同模式）。可调范围与默认值与服务端 world/entities.py
// （BLOCK_HEIGHT_MIN/MAX = 10~60mm，taskbook 无硬口径取保守区间）同口径——
// 服务端校验是权威，本表只作 UI 约束（步进 1mm；数值真值一律从
// GET /api/blocks/height 回读世界，无常量初值）。
export const BLOCK_HEIGHT_UI = { minMm: 10, maxMm: 60, stepMm: 1 };

// 调参请求载荷（POST /api/blocks/height 契约）：毫米 → 米（height 米 = 档案
// blocks 节单位）。
export function blockHeightRequest(color, heightMm) {
  return { color, height: Number(heightMm) / 1000 };
}

// 回显铺平：GET /api/blocks/height 响应（米）→ {color: 毫米}（键序 = 世界块序，
// 前端按该序建逐块输入行，不硬编码第二份颜色清单）。
export function flattenBlockHeightsResponse(data) {
  const heights = {};
  for (const [color, heightM] of Object.entries(data.heights)) {
    heights[color] = heightM * 1000;
  }
  return heights;
}

// ---------- 表面材质纯逻辑（issue #742 / #752 PR-3） ----------

// 材质下拉选项映射：档案名 + label 对（[{name, label}]，由调用方从材质档案组装——
// available 清单来自 GET /api/materials、label 来自档案 JSON 的 label 字段，经
// scene/materials.js fetchProfile 取得）→ [{value, label}]（value = 档案名，POST
// 载荷原样使用）。**本表不硬编码档案清单**——面板不维护第二份清单，缺 label
// 回落档案名。
export function materialOptions(profiles) {
  return profiles.map((p) => ({ value: p.name, label: p.label ?? p.name }));
}

// 切换请求载荷（POST /api/materials/activate 契约）：{surface, material}。
export function materialRequest(surface, materialName) {
  return { surface, material: materialName };
}

// 材质下拉 DOM id（#1415）：id 命名契约 `materialSelect-<surface>` 的唯一实现——
// index.html 的 `<select id>`、observers 构建/同步、render_controls 绑 change 共
// 用本函数，禁止第二处手写拼接（同一功能禁止重复实现；命名是前后端契约一部分）。
export function materialSelectId(surface) {
  return `materialSelect-${surface}`;
}

// 材质下拉元素获取（存在性显式错误）：双源残余（服务端 data.surfaces 键与
// materials.js SURFACES 由两侧各自维护）一侧扩充而 index.html 未同步时，缺失
// 元素抛带 surface 名的显式 Error（不裸 TypeError——init 失败可定位，不静默）。
export function materialSelectEl(surface) {
  const element = document.getElementById(materialSelectId(surface));
  if (!element) {
    throw new Error(`材质下拉不存在: surface=${surface}（index.html 缺少 <select id="${materialSelectId(surface)}">）`);
  }
  return element;
}

// ---------- OptiX 渲染档纯逻辑（#961 / ADR 0025 决策 8） ----------

// 档位展示文案覆盖（与 LIGHTING_LABELS 同模式）：**选项集合不由本表决定**——由
// 调用方从 GET /api/render/optix-profile 的 profiles 字段传入（服务端白名单唯一
// 数据源，面板不硬编码第二份清单），本表只是 label 文案覆盖、缺省回落键名。
// full_resolution 固定显示「全分辨率」（正式术语，见 CONTEXT.md：避免称直出）。
export const OPTIX_PROFILE_LABELS = {
  performance: "性能",
  balanced: "均衡",
  quality: "画质",
  full_resolution: "全分辨率",
};

// 档位 id 数组 → 下拉选项 [{value, label}]：value = 四档命名档（POST 载荷原样
// 使用），label = 展示文案（OPTIX_PROFILE_LABELS 覆盖，缺省回落键名）。
export function optixProfileOptions(ids) {
  return ids.map((value) => ({ value, label: OPTIX_PROFILE_LABELS[value] ?? value }));
}

// 应用请求载荷（POST /api/render/optix-profile 契约）：{profile: <命名档>}。
export function optixProfileRequest(profile) {
  return { profile };
}

// 回显规整：GET/POST /api/render/optix-profile 响应 → 视图对象（available/active/
// saved/switching 规整为可判定值；profiles 原样透传供下拉构建）。
export function flattenOptixProfileResponse(data) {
  return {
    available: data.available === true,
    active: data.active ?? null,
    saved: data.saved ?? null,
    profiles: Array.isArray(data.profiles) ? data.profiles : [],
    switching: data.switching === true,
  };
}
