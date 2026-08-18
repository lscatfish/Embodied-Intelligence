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

// ---------- 机械臂控制纯逻辑（issue #457） ----------

// 速度挡位（与 simulator.motion_executor.MOTION_PROFILES 对齐，默认 MEDIUM）。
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

// 参数分组（camera 五参 / suction 四参，与 simulator.yaml / ADR 0018 同构）：
// 每参数含键、展示标签与滑块宽松范围（min/max/step）。**不预设硬边界**——滑块只给
// 宽松刻度，数值输入可超出滑块范围，非法值由服务端 SuctionSpring 构造校验经
// 409/422 透出显示（相机参数无校验，直写即生效）。
export const MOUNT_GROUPS = [
  {
    key: "camera",
    title: "相机（法兰局部系：位置偏移 米 / 光轴倾角 弧度）",
    params: [
      { key: "dx", label: "dx", min: -0.3, max: 0.3, step: 0.001 },
      { key: "dy", label: "dy", min: -0.3, max: 0.3, step: 0.001 },
      { key: "dz", label: "dz", min: -0.3, max: 0.3, step: 0.001 },
      { key: "rx", label: "rx", min: -0.5, max: 0.5, step: 0.001 },
      { key: "ry", label: "ry", min: -0.5, max: 0.5, step: 0.001 },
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
// 请求体（camera/suction 两节，全量九参——服务端支持部分字段，全量发送更直观）。
export function mountRequest(values) {
  const body = {};
  for (const group of MOUNT_GROUPS) {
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
