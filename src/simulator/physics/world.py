# SPDX-License-Identifier: Apache-2.0
"""物理引擎服务对象 PhysicsWorld（mujoco 封装，issue #444 票 02 / ADR 0019）。

定位：仿真物理引擎的独立服务对象包。mujoco 原生对象（MjSpec/MjModel/MjData/...）
一律不进入包外可见的签名与返回值，对外只有高阶服务对象方法（add_box / add_plane /
add_mocap / set_mocap / add_spring_slider / get_spring_compression / step / get_pose /
set_pose / set_velocity / weld / unweld / contacts），返回仓库自有类型
（RobotPose / ContactReport）——引擎可替换，符合「服务对象暴露高阶方法」的仓库范式。

工具头建模（票 04，ADR 0019 决策 7）：法兰 = add_mocap 运动学体（无几何，由
set_mocap 外部位姿驱动，不受动力学影响但其子体几何可推动/压迫其他刚体）；吸盘 =
add_spring_slider 弹簧滑块子体（挂在法兰下，沿吸盘轴滑动，携带圆柱碰撞体，关节带
线性弹簧刚度/阻尼与行程限位）。吸盘弹簧语义与旧解析模型（ADR 0018）的参数映射见
`simulator/world/spring.py` 模块 docstring。

纪律：纯 Python、无 I/O、无 asyncio，与 entities/world 同级（src/simulator/AGENTS.md）。

坐标约定：引擎世界系 = 机器人基坐标系（docs/design/coordinate-system.md），右手系、
Z 轴向上、单位米；位姿复用 robot_protocol 的 RobotPose（x/y/z 米 + 四元数
qw,qx,qy,qz，与 mujoco 的 (w,x,y,z) 顺序一致）。

确定性与步进：mujoco 固定步长求解器无随机源，同初始状态 + 同步数 → 位姿逐位一致
（测试断言）。固定内部 timestep 由构造参数给定（默认 0.002s = 500Hz）；step() 为纯同步
步进原语（测试直接驱动），常驻后台步进由薄驱动类 PhysicsTicker（ticker.py）提供，
默认不启动——世界连续演进由 SimWorld 的 runner（run_sim）在启动时 start，测试用
SimWorld.step() 同步驱动（03 票定稿：并发策略见类 docstring）。

weld 实现与取舍：mjEQ_WELD 的参考位姿由编译时 spec 等式里的 eq_data 编码
（anchor 锚点 + relpose 相对四元数，实测验证；缺省时按 spec 初始刚体位姿推算，对动态
吸附场景是垃圾值）。**每次 weld 都用当前运行时位姿显式计算参考**（anchor 取 name1 刚体
中心、relpose 取两刚体相对四元数）写入 spec 等式并带状态重编译，使参考对准当前相对
位姿——这是吸附场景（每次抓取相对位姿不同）所必需；**不改动任何 spec 刚体位姿**
（改滑块 spec 位姿会连带改 slide 关节 qpos0，导致滑块实际位置漂移，实测排除）。
首次焊接某对刚体时在 MjSpec 里补建 weld 等式，之后同对的 weld/unweld 切换运行时
eq_active 标志；重编译只增不改，qpos/qvel/eq_active/mocap 位姿由 _structural_change
全部保留。weld 是等式（软）约束：整体平移时相对位姿锁定到 ~1e-6；需要跨体传力拉扯时
有有限 compliance（约束越硬 compliance 越小）——下游吸取（05 票）按此取舍设定 solref
（本模块 WELD_SOLREF 默认已取较硬值，拖拽跟随实测 ~1e-6 满足测试 1e-4 容差）。

contacts 取舍（对外契约）：报告正在接触/穿透的接触（过滤 mujoco 的接近接触 dist>0），
每条含接触点（基坐标系）、法向（从 geom_a 指向 geom_b）、穿透深度（>0 为穿透）与
法向接触力（牛顿，取自当前解算周期；静止无穿透时趋近 0，仅供参考不做力学精度承诺）。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

import mujoco
import numpy as np

from robot_protocol.pose import RobotPose, quaternion_inverse, quaternion_multiply, rotate_vector

# 默认内部固定步长（秒）：500Hz
DEFAULT_TIMESTEP = 0.002
# 默认摩擦系数（滑动, 扭转, 滚动）
DEFAULT_FRICTION = (0.8, 0.2, 0.001)
# 默认刚体密度（kg/m³）：近似水的密度，30mm 方块质量 0.027kg
DEFAULT_DENSITY = 1000.0
# weld 等式刚度（solref 时间常数越小约束越硬，越接近刚体锁定）
WELD_SOLREF = (0.0001, 1.0)
# 默认接触刚度（solref 时间常数/阻尼比）：比 mujoco 默认 (0.02, 1) 更硬的刚体接触——
# 方块静置台面/板面沉陷 ~0.1mm，被吸盘下压时也不会明显穿透接触面（票 04 验收
# 「方块被压但不穿透台面/板面」）。过软（默认 0.02）在 ~2N 压力下方块可沉 4mm。
DEFAULT_SOLREF = (0.005, 1.0)
# 隐形围栏（issue #503）：墙体碰撞组位 1（contype=conaffinity=WALL_COLLISION=2）。
# 只与 conaffinity 含位 1 的动态刚体（方块/托盘板，add_box 传 conaffinity=3）接触；
# 工具头（吸盘滑块 contype/conaffinity=1）与台面（contype=1）不含位 1 → 不与墙接触，
# 工具头在围栏内活动不受墙影响、台面与墙之间也无接触力问题。
WALL_COLLISION = 2
# 墙体接触刚度（solref 时间常数/阻尼比）：比方块/台面接触（0.005）更软——撞墙
# 软接触吸收冲量，碰撞不反弹飞出感；墙体运动学体不受动力学影响（撞不动）。
WALL_SOLREF = (0.05, 1.0)


@dataclass(frozen=True)
class ContactReport:
    """一次接触报告（对外值对象，不含 mujoco 原生对象）。

    - geom_a/geom_b：参与接触的两个几何名（add_box / add_plane 传入的用户名）。
    - position：接触点（引擎世界系 = 机器人基坐标系，米）。
    - normal：接触法向，从 geom_a 指向 geom_b 的单位向量（基坐标系）。
    - penetration：穿透深度（米），>0 表示两几何当前互相穿透。
    - normal_force：法向接触力（牛顿，>0 为受压），取自当前解算周期；
      静止无穿透时为 0，仅供参考。
    """

    geom_a: str
    geom_b: str
    position: tuple[float, float, float]
    normal: tuple[float, float, float]
    penetration: float
    normal_force: float


class PhysicsWorld:
    """物理引擎服务对象：程序化建模 + 固定 dt 步进 + 位姿读写 + weld 约束管理 + 接触查询。

    - 程序化建模：add_plane / add_box 往内部 MjSpec 里建几何，不引 MJCF XML 文件进仓库。
    - 惰性编译：首次需要编译（step / get_pose / ...）时才编译；此后再 add_box /
      add_plane / weld 新对引发的结构变更会带状态（qpos / qvel / time / eq_active）
      重编译，对外无感。
    - 并发策略（03 票定稿，一把锁、不过度设计）：内部一把 threading.Lock 串行化
      tick 步进（step）与位姿/约束写操作（set_pose / set_velocity / weld /
      unweld），读操作（get_pose / contacts / sim_time）同锁避免撕裂读——后台
      PhysicsTicker 与调用方线程（asyncio 事件循环等）并发安全，同一时刻只有一个
      线程进入引擎内部。结构变更（add_*/weld 新对）同锁；因无公开方法互相调用
      内部亦不重复加锁，无重入问题。
    """

    def __init__(self, timestep: float = DEFAULT_TIMESTEP, seed: int | None = None) -> None:
        """构造空场景的物理世界。

        timestep：固定内部步长（秒），mujoco 建议 0.002（500Hz）。
        seed：保留参数以对齐全局共识「固定 dt + seed 可复现」；mujoco 固定步长求解器
        无随机源，当前 seed 不影响动力学（确定性由固定 dt 保证），供未来随机化特性预留。
        """
        if timestep <= 0:
            raise ValueError(f"timestep 必须为正数: {timestep}")
        self._timestep = float(timestep)
        self._seed = seed
        self._spec = mujoco.MjSpec()
        self._spec.modelname = "simulator-physics"
        self._spec.option.timestep = self._timestep
        self._model: mujoco.MjModel | None = None
        self._data: mujoco.MjData | None = None
        # 并发锁：tick 步进与 set_pose/weld 等写操作、位姿/接触读操作统一串行化
        self._lock = threading.Lock()
        # 动态刚体名（add_box 创建）→ 该体唯一 geom 名（当前同名，保留映射供解耦）
        self._geom_of_body: dict[str, str] = {}
        # 全部几何名（add_box / add_plane / add_mocap / add_spring_slider 的用户名），用于查重
        self._names: set[str] = set()
        # 已注册的 weld：归一化 (a, b) → 模型中的等式 id
        self._welds: dict[tuple[str, str], int] = {}
        # 已注册的 weld spec 等式对象：归一化 (a, b) → MjsEquality（重抓取时更新 eq_data 参考）
        self._weld_eqs: dict[tuple[str, str], mujoco.MjsEquality] = {}
        # 运动学（mocap）刚体名（add_mocap 创建，无几何、由 set_mocap 驱动）
        self._mocaps: set[str] = set()
        # 弹簧滑块子体名（add_spring_slider 创建）→ 其 slide 关节的弹簧参考位（qpos=0）
        self._sliders: dict[str, float] = {}

    # ---------- 场景构建 ----------

    def add_plane(
        self,
        name: str,
        size: tuple[float, float, float] = (0.5, 0.5, 0.01),
        pose: RobotPose | None = None,
        friction: tuple[float, float, float] = DEFAULT_FRICTION,
    ) -> None:
        """添加静态台面地面。

        无限大平面，size 仅作渲染半宽/厚度；默认 pose 为 z=0 水平平面（法向 +Z），
        即世界系台面（台面 z=0 口径与 world/world.py 的 TABLE_SURFACE_Z 一致）。
        静态几何不可被移动/焊接，get_pose 对它抛 KeyError。
        """
        with self._lock:
            self._check_new_name(name)
            pose = pose if pose is not None else RobotPose()
            self._spec.worldbody.add_geom(
                name=name,
                type=mujoco.mjtGeom.mjGEOM_PLANE,
                size=list(size),
                pos=[pose.x, pose.y, pose.z],
                quat=[pose.qw, pose.qx, pose.qy, pose.qz],
                friction=list(friction),
                solref=list(DEFAULT_SOLREF),
            )
            self._names.add(name)
            self._structural_change()

    def add_box(
        self,
        name: str,
        size: tuple[float, float, float],
        pose: RobotPose | None = None,
        density: float = DEFAULT_DENSITY,
        friction: tuple[float, float, float] = DEFAULT_FRICTION,
        contype: int = 1,
        conaffinity: int = 1,
    ) -> None:
        """添加自由刚体方块（自带 free joint，参与碰撞与动力学）。

        size = 半边长 (half_x, half_y, half_z)，米；默认密度 1000 kg/m³
        （30mm 方块质量 0.027kg）。方块落台面静止后中心 z ≈ half_z，顶面 z ≈ 边长。

        contype/conaffinity（issue #503）：碰撞组位掩码，默认 (1,1) 与既有全部
        几何（台面/工具头）互通；方块与托盘板传 conaffinity=3（位 0 + 位 1）——
        位 0 与台面/工具头接触（默认），位 1 与隐形围栏墙体（WALL_COLLISION=2）接触。
        """
        with self._lock:
            self._check_new_name(name)
            pose = pose if pose is not None else RobotPose()
            body = self._spec.worldbody.add_body(
                name=name,
                pos=[pose.x, pose.y, pose.z],
                quat=[pose.qw, pose.qx, pose.qy, pose.qz],
            )
            body.add_freejoint(name=f"{name}_joint")
            body.add_geom(
                name=name,
                type=mujoco.mjtGeom.mjGEOM_BOX,
                size=list(size),
                density=density,
                friction=list(friction),
                solref=list(DEFAULT_SOLREF),
                contype=contype,
                conaffinity=conaffinity,
            )
            self._geom_of_body[name] = name
            self._names.add(name)
            self._structural_change()

    def bodies(self) -> list[str]:
        """当前全部动态刚体名（add_box 创建，按添加顺序）。"""
        return list(self._geom_of_body)

    def add_mocap(self, name: str, pose: RobotPose | None = None) -> None:
        """添加运动学（mocap）刚体：无几何、无质量，不受动力学影响，位姿由
        set_mocap 外部位姿驱动（move_flange 的挂点）；其子体（弹簧滑块等）随它移动，
        挂在其上的几何可推动/压迫其他刚体。可作为父体承载带关节的子体。
        """
        with self._lock:
            self._check_new_name(name)
            pose = pose if pose is not None else RobotPose()
            body = self._spec.worldbody.add_body(
                name=name,
                pos=[pose.x, pose.y, pose.z],
                quat=[pose.qw, pose.qx, pose.qy, pose.qz],
            )
            body.mocap = True
            self._mocaps.add(name)
            self._names.add(name)
            self._structural_change()

    def add_wall(
        self,
        name: str,
        size: tuple[float, float, float],
        pose: RobotPose | None = None,
    ) -> None:
        """添加隐形围栏墙体：mocap 运动学体 + 盒碰撞几何，位姿由 set_mocap 驱动。

        墙体不受动力学影响（运动学体，撞不动、不穿透视觉上也不可见），其盒几何可
        挡住/推挤动态刚体（方块/托盘板）。size = 半边长 (half_x, half_y, half_z)，
        米。碰撞组隔离（contype=conaffinity=WALL_COLLISION，issue #503）：只与
        conaffinity 含位 1 的动态刚体（add_box 传 conaffinity=3 的方块/托盘板）接触，
        不与工具头（吸盘滑块 contype/conaffinity=1）与台面（contype=1）接触——工具头
        在围栏内活动不受墙影响，台面与墙之间也无接触力问题。墙体接触刚度取 WALL_SOLREF
        （比刚体接触软），撞墙不反弹飞出感。
        """
        with self._lock:
            self._check_new_name(name)
            pose = pose if pose is not None else RobotPose()
            body = self._spec.worldbody.add_body(
                name=name,
                pos=[pose.x, pose.y, pose.z],
                quat=[pose.qw, pose.qx, pose.qy, pose.qz],
            )
            body.mocap = True
            body.add_geom(
                name=name,
                type=mujoco.mjtGeom.mjGEOM_BOX,
                size=list(size),
                friction=list(DEFAULT_FRICTION),
                solref=list(WALL_SOLREF),
                contype=WALL_COLLISION,
                conaffinity=WALL_COLLISION,
            )
            self._mocaps.add(name)
            self._names.add(name)
            self._structural_change()

    def set_mocap(self, name: str, pose: RobotPose) -> None:
        """驱动运动学（mocap）刚体位姿（基坐标系 RobotPose），瞬时写入并 mj_forward。

        非 mocap 刚体抛 KeyError。本方法只写运动学体位姿，不推进仿真（弹簧随
        step 沉降由调用方 SimWorld.move_flange 负责）。
        """
        if name not in self._mocaps:
            raise KeyError(f"不是运动学（mocap）刚体，无法驱动位姿: {name}")
        with self._lock:
            model, data = self._compiled()
            body_id = self._body_id(model, name)
            mocap_id = model.body_mocapid[body_id]
            data.mocap_pos[mocap_id] = [pose.x, pose.y, pose.z]
            data.mocap_quat[mocap_id] = [pose.qw, pose.qx, pose.qy, pose.qz]
            mujoco.mj_forward(model, data)

    def add_spring_slider(
        self,
        name: str,
        parent: str,
        axis: tuple[float, float, float],
        *,
        ref_pos: tuple[float, float, float],
        ref_quat: tuple[float, float, float, float],
        geom_size: tuple[float, float, float],
        geom_pos: tuple[float, float, float],
        geom_quat: tuple[float, float, float, float],
        range_: tuple[float, float],
        stiffness: float,
        damping: float,
        springref: float = 0.0,
        density: float = DEFAULT_DENSITY,
    ) -> None:
        """添加弹簧滑块子体：name 挂在 parent（mocap/动态刚体）下，经 slide 关节沿
        axis（父体局部系单位向量）滑动，携带一个圆柱几何参与碰撞（如吸盘碰撞体）。

        - ref_pos/ref_quat：qpos=0 时子体相对父体的参考位姿（父体局部系）。
        - geom_*：几何相对子体的位置/姿态；圆柱柱轴 = 几何局部 +Z。
        - range_：slide 行程限位（qpos 最小值/最大值，硬限位带轻微软性过冲）。
        - stiffness/damping/springref：关节线性弹簧 F = −stiffness·(qpos − springref)
          − damping·qvel（吸盘弹簧语义，见 world/spring.py 参数映射 docstring）。
        - 压缩量（get_spring_compression）= max(0, springref − qpos)。

        parent 必须是已存在刚体（add_box / add_mocap），否则抛 KeyError。
        """
        if not axis:
            raise ValueError(f"弹簧滑块轴不能为零向量: {name}")
        with self._lock:
            self._check_new_name(name)
            if parent not in self._geom_of_body and parent not in self._mocaps:
                raise KeyError(f"父刚体不存在: {parent}")
            parent_body = self._spec.body(parent)
            body = parent_body.add_body(name=name, pos=list(ref_pos), quat=list(ref_quat))
            joint = body.add_joint(
                type=mujoco.mjtJoint.mjJNT_SLIDE,
                axis=list(axis),
                name=f"{name}_slide",
            )
            joint.stiffness = np.array([float(stiffness), 0.0, 0.0])
            joint.damping = np.array([float(damping), 0.0, 0.0])
            joint.springref = float(springref)
            joint.range = [float(range_[0]), float(range_[1])]
            joint.ref = 0.0
            body.add_geom(
                name=name,
                type=mujoco.mjtGeom.mjGEOM_CYLINDER,
                size=list(geom_size),
                pos=list(geom_pos),
                quat=list(geom_quat),
                density=density,
                solref=list(DEFAULT_SOLREF),
            )
            self._sliders[name] = float(springref)
            self._names.add(name)
            self._structural_change()

    def get_spring_compression(self, name: str) -> float:
        """读取弹簧滑块压缩量（米，≥0）：qpos 在 springref 之下（压缩）为
        springref − qpos，之上（未压缩/伸展）为 0。非滑块刚体抛 KeyError。
        """
        if name not in self._sliders:
            raise KeyError(f"不是弹簧滑块刚体: {name}")
        with self._lock:
            model, data = self._compiled()
            qadr = self._qpos_adr(model, name)
            return max(0.0, self._sliders[name] - float(data.qpos[qadr]))

    def set_spring_compression(self, name: str, compression: float) -> None:
        """设置弹簧滑块压缩量（米，≥0）并清零滑块速度（重物化恢复吸盘状态，issue #485）。

        与 get_spring_compression 对称：qpos = springref − compression，压缩量超过
        行程限位时钳到限位内（超限不带软性过冲，直接钳位）。非滑块刚体抛 KeyError。
        """
        if name not in self._sliders:
            raise KeyError(f"不是弹簧滑块刚体: {name}")
        with self._lock:
            model, data = self._compiled()
            body_id = self._body_id(model, name)
            joint_id = model.body_jntadr[body_id]
            lo, hi = model.jnt_range[joint_id]
            qpos = self._sliders[name] - max(0.0, compression)
            qpos = min(max(qpos, lo), hi)
            data.qpos[self._qpos_adr(model, name)] = qpos
            data.qvel[model.jnt_dofadr[joint_id]] = 0.0
            mujoco.mj_forward(model, data)

    def clear_scene(self) -> None:
        """清空场景（重物化支撑，issue #485）：把引擎场景重置为空的空 MjSpec。

        保持本对象身份与锁/时间步长/种子——PhysicsTicker 与外部注入的 PhysicsWorld
        引用不失效；_model/_data 置空（下次访问惰性重编译），全部注册表（刚体/几何/
        滑块/弹簧/weld 约束/mocap）清空——调用方重新 add_plane / add_box / add_mocap /
        add_spring_slider 建模即可完整重建场景（SimWorld.rematerialize 复用
        _build_physics_scene 的重入性）。重建期间调用方应保证无在途运动（见
        SimWorld.rematerialize docstring 前提）。
        """
        with self._lock:
            self._spec = mujoco.MjSpec()
            self._spec.modelname = "simulator-physics"
            self._spec.option.timestep = self._timestep
            self._model = None
            self._data = None
            self._geom_of_body = {}
            self._names = set()
            self._welds = {}
            self._weld_eqs = {}
            self._mocaps = set()
            self._sliders = {}

    # ---------- 步进 ----------

    def step(self, n: int = 1) -> None:
        """推进 n 个固定内部步长（同步，测试直接驱动；后台 tick 走 PhysicsTicker）。

        n 必须为正整数；每个步长 = 构造时固定 timestep。
        """
        if n < 1:
            raise ValueError(f"步数必须为正整数: {n}")
        with self._lock:
            model, data = self._compiled()
            for _ in range(n):
                mujoco.mj_step(model, data)

    @property
    def timestep(self) -> float:
        """固定内部步长（秒）。"""
        return self._timestep

    @property
    def sim_time(self) -> float:
        """累计仿真时间（秒）。"""
        with self._lock:
            _, data = self._compiled()
            return float(data.time)

    # ---------- 位姿 / 速度 ----------

    def get_pose(self, name: str) -> RobotPose:
        """读取刚体位姿（基坐标系 RobotPose，与 set_pose 互逆）。

        支持三类刚体：动态刚体（add_box，读 qpos）；运动学 mocap 刚体
        （add_mocap，读 mocap_pos/quat）；弹簧滑块子体（add_spring_slider，
        读全局位姿 xpos/xquat）。静态几何（add_plane 的台面）不可读，抛 KeyError。
        """
        with self._lock:
            model, data = self._compiled()
            if name in self._mocaps:
                body_id = self._body_id(model, name)
                mocap_id = model.body_mocapid[body_id]
                return RobotPose(
                    x=float(data.mocap_pos[mocap_id, 0]),
                    y=float(data.mocap_pos[mocap_id, 1]),
                    z=float(data.mocap_pos[mocap_id, 2]),
                    qw=float(data.mocap_quat[mocap_id, 0]),
                    qx=float(data.mocap_quat[mocap_id, 1]),
                    qy=float(data.mocap_quat[mocap_id, 2]),
                    qz=float(data.mocap_quat[mocap_id, 3]),
                )
            if name in self._sliders:
                body_id = self._body_id(model, name)
                return RobotPose(
                    x=float(data.xpos[body_id, 0]),
                    y=float(data.xpos[body_id, 1]),
                    z=float(data.xpos[body_id, 2]),
                    qw=float(data.xquat[body_id, 0]),
                    qx=float(data.xquat[body_id, 1]),
                    qy=float(data.xquat[body_id, 2]),
                    qz=float(data.xquat[body_id, 3]),
                )
            if name not in self._geom_of_body:
                raise KeyError(f"不是可读位姿的刚体: {name}")
            qadr = self._qpos_adr(model, name)
            qpos = data.qpos
            return RobotPose(
                x=float(qpos[qadr]),
                y=float(qpos[qadr + 1]),
                z=float(qpos[qadr + 2]),
                qw=float(qpos[qadr + 3]),
                qx=float(qpos[qadr + 4]),
                qy=float(qpos[qadr + 5]),
                qz=float(qpos[qadr + 6]),
            )

    def set_pose(self, name: str, pose: RobotPose) -> None:
        """瞬移动态刚体到指定姿态并清零其速度（动力学状态归零，避免残余速度）。

        静态几何不可移动，抛 KeyError。
        """
        if name not in self._geom_of_body:
            raise KeyError(f"不是动态刚体，无法设置位姿: {name}")
        with self._lock:
            model, data = self._compiled()
            body_id = self._body_id(model, name)
            qadr = model.jnt_qposadr[model.body_jntadr[body_id]]
            dadr = model.jnt_dofadr[model.body_jntadr[body_id]]
            data.qpos[qadr : qadr + 3] = [pose.x, pose.y, pose.z]
            data.qpos[qadr + 3 : qadr + 7] = [pose.qw, pose.qx, pose.qy, pose.qz]
            data.qvel[dadr : dadr + 6] = 0.0
            mujoco.mj_forward(model, data)

    def set_velocity(
        self,
        name: str,
        linear: tuple[float, float, float] = (0.0, 0.0, 0.0),
        angular: tuple[float, float, float] = (0.0, 0.0, 0.0),
    ) -> None:
        """设置动态刚体的广义速度（线性 m/s + 角速度 rad/s，基坐标系）。

        供测试注入水平速度等初始条件（如摩擦滑动测试）；速度由求解器积分。
        静态几何不可设速，抛 KeyError。
        """
        if name not in self._geom_of_body:
            raise KeyError(f"不是动态刚体，无法设置速度: {name}")
        with self._lock:
            model, data = self._compiled()
            body_id = self._body_id(model, name)
            dadr = model.jnt_dofadr[model.body_jntadr[body_id]]
            data.qvel[dadr : dadr + 3] = linear
            data.qvel[dadr + 3 : dadr + 6] = angular
            mujoco.mj_forward(model, data)

    # ---------- weld 约束 ----------

    def weld(self, a: str, b: str) -> None:
        """把两个动态刚体焊成刚体对：相对位姿锁定（移除全部相对自由度）。

        mjEQ_WELD 的参考位姿由编译时 spec 等式的 eq_data 编码（anchor + relpose），
        故每次调用都先用当前运行时位姿显式计算参考（anchor 取 name1 刚体中心、
        relpose = 两刚体相对四元数）写入 spec 等式并带状态重编译，使参考对准当前
        相对位姿——吸附场景每次抓取相对位姿不同，必须重定向；不改动任何 spec 刚体
        位姿（避免连带改 slide 关节 qpos0 等副作用）。首次焊接某对刚体时在 MjSpec
        里补建 weld 等式，之后同对的 weld/unweld 仅切换运行时 eq_active 标志。
        任一体为静态几何/未知名抛 KeyError，同一刚体自焊抛 ValueError。
        """
        if a == b:
            raise ValueError(f"不能把刚体焊到自己: {a}")
        with self._lock:
            model, data = self._compiled()
            self._body_id(model, a)
            self._body_id(model, b)
            key = self._weld_key(a, b)
            name = f"weld_{key[0]}_{key[1]}"
            # 参考对准当前相对位姿：anchor 取 name1 刚体中心，relpose = q1⁻¹·q2
            p1 = self._read_pose(model, data, key[0])
            p2 = self._read_pose(model, data, key[1])
            offset = (p1.x - p2.x, p1.y - p2.y, p1.z - p2.z)
            anchor2 = rotate_vector(quaternion_inverse((p2.qw, p2.qx, p2.qy, p2.qz)), offset)
            relpose = quaternion_multiply(
                quaternion_inverse((p1.qw, p1.qx, p1.qy, p1.qz)),
                (p2.qw, p2.qx, p2.qy, p2.qz),
            )
            eq_data = [
                anchor2[0],
                anchor2[1],
                anchor2[2],  # anchor in name2 帧
                0.0,
                0.0,
                0.0,  # anchor in name1 帧 = name1 中心
                relpose[0],
                relpose[1],
                relpose[2],
                relpose[3],
                1.0,  # torquescale
            ]
            if key not in self._weld_eqs:
                self._weld_eqs[key] = self._spec.add_equality(
                    name=name,
                    type=int(mujoco.mjtEq.mjEQ_WELD),
                    name1=key[0],
                    name2=key[1],
                    objtype=int(mujoco.mjtObj.mjOBJ_BODY),
                    active=0,
                    solref=list(WELD_SOLREF),
                    data=eq_data,
                )
            else:
                self._weld_eqs[key].data = eq_data
            self._structural_change()
            model, data = self._compiled()
            self._welds[key] = self._eq_id(model, name)
            data.eq_active[self._welds[key]] = 1
            mujoco.mj_forward(model, data)

    def unweld(self, a: str, b: str) -> None:
        """解除两刚体间的焊死约束，恢复相对自由（删约束后自由落体）。

        该对从未焊接过时抛 ValueError。
        """
        if a == b:
            raise ValueError(f"不存在自焊约束可解除: {a}")
        with self._lock:
            model, data = self._compiled()
            self._body_id(model, a)
            self._body_id(model, b)
            key = self._weld_key(a, b)
            if key not in self._welds:
                raise ValueError(f"未焊接的刚体对，无法解除: {a} ↔ {b}")
            data.eq_active[self._welds[key]] = 0
            mujoco.mj_forward(model, data)

    # ---------- 接触查询 ----------

    def contacts(self) -> list[ContactReport]:
        """当前解算周期的接触列表（方块-台面、方块-方块等），按 solver 顺序。

        取舍（docstring 契约）：报告正在接触/穿透的接触（过滤 mujoco 的接近接触
        dist>0），每条含接触点、法向（geom_a→geom_b）、穿透深度与法向接触力
        （上一步求解结果，静止无穿透时趋近 0，仅供参考）。
        """
        with self._lock:
            model, data = self._compiled()
            reports: list[ContactReport] = []
            for i in range(data.ncon):
                contact = data.contact[i]
                if contact.dist > 0:
                    continue  # 尚未接触（接近中）
                force = np.zeros(6)
                mujoco.mj_contactForce(model, data, i, force)
                reports.append(
                    ContactReport(
                        geom_a=self._name_of_geom(model, contact.geom1),
                        geom_b=self._name_of_geom(model, contact.geom2),
                        position=tuple(float(v) for v in contact.pos),
                        normal=tuple(float(v) for v in contact.frame[0:3]),
                        penetration=float(-contact.dist),
                        normal_force=float(force[0]),
                    )
                )
            return reports

    # ---------- 内部工具 ----------

    def _read_pose(self, model: mujoco.MjModel, data: mujoco.MjData, name: str) -> RobotPose:
        """读取刚体当前世界位姿（不重新加锁，供持锁上下文内部调用）。

        mocap 刚体读 mocap_pos/quat；其余（动态刚体/弹簧滑块）读 xpos/xquat（全局位姿，
        与关节类型无关）。调用方须已持有 _lock。
        """
        body_id = self._body_id(model, name)
        if name in self._mocaps:
            mocap_id = model.body_mocapid[body_id]
            return RobotPose(
                x=float(data.mocap_pos[mocap_id, 0]),
                y=float(data.mocap_pos[mocap_id, 1]),
                z=float(data.mocap_pos[mocap_id, 2]),
                qw=float(data.mocap_quat[mocap_id, 0]),
                qx=float(data.mocap_quat[mocap_id, 1]),
                qy=float(data.mocap_quat[mocap_id, 2]),
                qz=float(data.mocap_quat[mocap_id, 3]),
            )
        return RobotPose(
            x=float(data.xpos[body_id, 0]),
            y=float(data.xpos[body_id, 1]),
            z=float(data.xpos[body_id, 2]),
            qw=float(data.xquat[body_id, 0]),
            qx=float(data.xquat[body_id, 1]),
            qy=float(data.xquat[body_id, 2]),
            qz=float(data.xquat[body_id, 3]),
        )

    @staticmethod
    def _eq_id(model: mujoco.MjModel, name: str) -> int:
        eq_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_EQUALITY, name)
        if eq_id < 0:
            raise KeyError(f"引擎中不存在等式约束: {name}")
        return eq_id

    def _check_new_name(self, name: str) -> None:
        if not name:
            raise ValueError("几何名不能为空")
        if name in self._names:
            raise ValueError(f"几何名重复: {name}")

    def _compiled(self) -> tuple[mujoco.MjModel, mujoco.MjData]:
        if self._model is None or self._data is None:
            self._model = self._spec.compile()
            self._data = mujoco.MjData(self._model)
            mujoco.mj_forward(self._model, self._data)
        assert self._model is not None and self._data is not None
        return self._model, self._data

    def _structural_change(self) -> None:
        """场景结构变更后处理：未编译则无需动作（惰性编译时生效）；已编译则带状态重编译。

        重编译只增体/几何/等式，不改变既有体与等式的 id，也不改变既有 qpos 布局；
        新自由体（add_box）的 qpos/qvel 落在数组尾部，保持 spec 初始位姿。
        状态保留：qpos/qvel/time/eq_active/mocap_pos/mocap_quat 全部复制回新 data——
        mocap 位姿若不保留会回退到 spec 初始位姿（结构性变更导致工具头跳回原位）。
        """
        if self._model is None:
            return
        qpos = self._data.qpos.copy()
        qvel = self._data.qvel.copy()
        time = self._data.time
        eq_active = self._data.eq_active.copy()
        mocap_pos = self._data.mocap_pos.copy()
        mocap_quat = self._data.mocap_quat.copy()
        self._model = self._spec.compile()
        self._data = mujoco.MjData(self._model)
        self._data.qpos[: qpos.size] = qpos
        self._data.qvel[: qvel.size] = qvel
        self._data.time = time
        self._data.eq_active[: eq_active.size] = eq_active
        self._data.mocap_pos[:] = mocap_pos
        self._data.mocap_quat[:] = mocap_quat
        mujoco.mj_forward(self._model, self._data)

    @staticmethod
    def _weld_key(a: str, b: str) -> tuple[str, str]:
        return (a, b) if a <= b else (b, a)

    @staticmethod
    def _body_id(model: mujoco.MjModel, name: str) -> int:
        body_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, name)
        if body_id < 0:
            raise KeyError(f"引擎中不存在刚体: {name}")
        return body_id

    @staticmethod
    def _qpos_adr(model: mujoco.MjModel, name: str) -> int:
        body_id = PhysicsWorld._body_id(model, name)
        return model.jnt_qposadr[model.body_jntadr[body_id]]

    @staticmethod
    def _name_of_geom(model: mujoco.MjModel, geom_id: int) -> str:
        body_id = model.geom_bodyid[geom_id]
        if body_id == 0:
            # worldbody 上的几何（如 add_plane 的台面）：用几何名
            return mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_GEOM, geom_id)
        return mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_BODY, body_id)
