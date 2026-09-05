# SPDX-License-Identifier: Apache-2.0
"""固定 bj1-1 布局的异常事件描述（#1341/#1403）。

本模块只描述「异常事件 + 触发时机 + 预期观察点」，不做任何 I/O：
- 场景以 bj1-1 为初始态，参数（位移距离、目标位置）写死在场景定义里并随报告
  记录（#1341：位移距离可任意，但事件参数必须写入场景配置和报告）；
- 触发点全部绑定公开事件（Agent 结构化日志 / 仿真面板公开视图谓词），不靠
  固定 sleep 猜时机（#1341 硬性纪律 1）；
- 坐标约定见 docs/design/coordinate-system.md：场景参数统一记为**基系**坐标
  （注入器经 simulator.world.coords 权威换算成工作台局部系），仿真面板视图
  （GET /api/panel/view）是运行期真值来源。

场景参数符号（FaultSpec.x/y 可取值）：
- 数字：基系坐标（absolute 模式）或基系增量（delta 模式，相对真值现读）；
- ``"$slot:<color>"``：托盘槽心（托盘局部系 → 权威换算到基系）；
- ``"$block:<color>"``：方块当前基系位姿（真值现读）；
- ``"$source_center"``：源区几何中心（基系，由布局六块均值得出）。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

# 布局存档根（与被 gitignore 的 data/ 同源：仿真器 LayoutStore 的 LAYOUT_DIR_DEFAULT）
LAYOUT_ROOT_REL = Path("data") / "sim_layouts"
# 布局文件白名单：layout.yaml + 任务卡图（卡图仅完整性检查，非本工具的消费者）
_LAYOUT_YAML = "layout.yaml"


class LayoutError(RuntimeError):
    """布局缺失/损坏（#1341 纪律 9：清晰报错退出，不静默回退其他布局）。"""


class ScenarioError(RuntimeError):
    """场景定义错误（名称不存在/定义损坏）。"""


# ---------- 布局 ----------


@dataclass(frozen=True)
class LayoutSpec:
    """bj1-1 布局只读描述（全量来自 data/sim_layouts/<id>/，digest 落报告档）。"""

    layout_id: str
    layout_dir: Path
    yaml_path: Path
    digest: str  # layout.yaml sha256 前 12 位（指纹）
    workbench: tuple[float, float, float]  # (x, y, yaw) 基系
    blocks: tuple[dict[str, Any], ...]  # {color, base_x, base_y}（pose3d 基系）
    tray: dict[str, Any]  # 局部系 x/y/yaw + slots[{color,x,y}]（起报告用）
    task_cards: tuple[dict[str, Any], ...]  # {slot,x,y,yaw,image}
    loaded_at: str


def load_fixed_layout(layout_id: str, repo_root: Path) -> LayoutSpec:
    """读取固定布局存档，损坏/缺失抛 LayoutError（不静默回退，纪律 9）。

    只读仓库根 ``data/sim_layouts/<layout_id>/``：layout.yaml 必在；任务卡图
    仅提示性校验（文件存在性），image 字段缺失不视为损坏（卡片图由仿真器
    管理，本工具只消费布局几何）。
    """
    layout_dir = repo_root / LAYOUT_ROOT_REL / layout_id
    if not layout_dir.is_dir():
        raise LayoutError(f"固定布局目录缺失: {layout_dir}（请在仓库根 data/sim_layouts/ 下准备 {layout_id}/）")
    yaml_path = layout_dir / _LAYOUT_YAML
    if not yaml_path.is_file():
        raise LayoutError(f"布局存档缺失 layout.yaml: {yaml_path}")
    try:
        raw = yaml_path.read_text(encoding="utf-8")
        data = json.loads(json.dumps(_read_yaml(raw)))
    except Exception as exc:  # noqa: BLE001 - 任何解析/读取故障都是布局损坏
        raise LayoutError(f"布局存档损坏（{yaml_path}）: {exc}") from exc
    if not isinstance(data, dict) or "workbench" not in data or "blocks" not in data or "tray" not in data:
        raise LayoutError(f"布局存档字段缺失（需 workbench/blocks/tray）: {yaml_path}")
    wb = data["workbench"]
    blocks_raw = data["blocks"]
    if not isinstance(blocks_raw, list):
        raise LayoutError(f"布局存档 blocks 非列表: {yaml_path}")
    blocks: list[dict[str, Any]] = []
    for item in blocks_raw:
        color = item.get("color")
        pose = item.get("pose3d")
        if not color or not isinstance(pose, dict) or "x" not in pose or "y" not in pose:
            raise LayoutError(f"布局存档块记录缺 color/pose3d: {yaml_path}")
        blocks.append({"color": str(color), "base_x": float(pose["x"]), "base_y": float(pose["y"])})
    tray = data["tray"]
    cards_raw = data.get("cards", [])
    cards = tuple(
        {"slot": c.get("slot"), "x": c.get("x"), "y": c.get("y"), "yaw": c.get("yaw"), "image": c.get("image")}
        for c in cards_raw
    )
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    from datetime import datetime, timezone  # 延迟导入：timezone 只在构造时用

    return LayoutSpec(
        layout_id=layout_id,
        layout_dir=layout_dir,
        yaml_path=yaml_path,
        digest=digest,
        workbench=(float(wb["x"]), float(wb["y"]), float(wb["yaw"])),
        blocks=tuple(blocks),
        tray={
            "x": float(tray.get("x", 0.0)),
            "y": float(tray.get("y", 0.0)),
            "yaw": float(tray.get("yaw", 0.0)),
            "slots": list(tray.get("slots", [])),
        },
        task_cards=cards,
        loaded_at=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
    )


def _read_yaml(raw: str) -> dict:
    """layout.yaml 是 ruamel 可读的 YAML；本工具不引 pyyaml 依赖以下划线代价
    换取零第三方（依赖声明以工具 README 为准；如环境已装 pyyaml 可直接用）。
    """
    try:
        import yaml  # PyYAML（仓库主依赖，见根 AGENTS.md 开发命令环境）

        return yaml.safe_load(raw)
    except ImportError:  # pragma: no cover - pyyaml 是主依赖，正常环境不触发
        raise LayoutError("PyYAML 不可用，无法解析布局存档")


# ---------- 触发描述（公开事件，不含实现） ----------


class SimPredicateKind(StrEnum):
    """仿真面板视图（GET /api/panel/view，公开字段）状态谓词。"""

    FLANGE_NEAR = "flange_near"  # args=(x, y, dist) 法兰基系接近点
    FLANGE_FAR = "flange_far"  # args=(x, y, dist) 法兰基系远离点
    HOLDING = "holding"  # args=(color | None) 吸盘持有指定色/任意
    RELEASED = "released"  # args=() 吸盘未持块
    BLOCK_NEAR = "block_near"  # args=(color, x, y, tol) 方块基系接近点
    BLOCK_FAR = "block_far"  # args=(color, x, y, dist) 方块基系远离点
    SCENE_UNLOCKED = "scene_unlocked"  # args=() 场景未锁


@dataclass(frozen=True)
class SimPredicate:
    """单个仿真状态谓词（参数为数字/字符串，可 JSON 序列化落报告）。"""

    kind: SimPredicateKind
    args: tuple[Any, ...] = ()


@dataclass(frozen=True)
class LogPattern:
    """Agent 结构化日志匹配（data/logs/{ts}.log，JSONL {time,module,action,data,level}）。

    模块缺省 agent；action/data 均为正则，None = 不限制。
    """

    module: str = "agent"
    action_regex: str | None = None
    data_regex: str | None = None


@dataclass(frozen=True)
class ScenarioTrigger:
    """一个触发点：Agent 日志模式（可选）与仿真谓词 AND 组合（均可选，至少一项）。"""

    name: str
    log: LogPattern | None = None  # 公开 Agent 日志事件
    sim: tuple[SimPredicate, ...] = ()  # 公开仿真面板视图谓词（AND）


# ---------- 故障注入描述（+ 预期观察点） ----------


class FaultMode(StrEnum):
    """注入坐标模式：delta=相对当前真值增量；absolute=基系绝对目标。"""

    DELTA = "delta"
    ABSOLUTE = "absolute"


@dataclass(frozen=True)
class FaultSpec:
    """一次故障注入：仿真面板 REST 端点 + 参数（params_note 进报告）。

    endpoint 集合（面板公开裁判端点，fault_injectors 逐端点校验返回）：
    /api/tray/move、/api/blocks/{color}/move、/api/panel/release、
    /api/panel/fail_next_capture。
    """

    name: str
    endpoint: str
    mode: FaultMode = FaultMode.ABSOLUTE
    x: float | str | None = None  # 数字=基系；"$slot:<color>"/"$block:<color>"/"$source_center"
    y: float | str | None = None
    yaw: float = 0.0
    # 符号引用解析后的基系附加偏移（米）：为「槽心旁 N mm」类歧义落点提供参数，
    # 仅在 x/y 为符号引用时生效（#1403 评审偏离 b 微调）
    offset_dx: float = 0.0
    offset_dy: float = 0.0
    note: str = ""  # 参数说明（位移距离等），随报告记录


@dataclass(frozen=True)
class ScenarioStep:
    """场景步骤 = 一个触发点 + 该时刻注入的故障动作序列（按序注入）。"""

    name: str
    trigger: ScenarioTrigger
    faults: tuple[FaultSpec, ...] = ()


@dataclass(frozen=True)
class FaultScenario:
    """一个固定场景的全部定义（运行器逐步骤执行，不随机、不重复）。"""

    name: str
    summary: str  # 中文一句话说明
    task: str  # 适用任务（task1 场景识别 / task2 装配 / both）
    steps: tuple[ScenarioStep, ...]
    observe_until: LogPattern  # 观察终止公开事件（terminal 日志）
    observe_timeout_s: float  # 观察等待时长（仅影响等待，不构成业务失败门）
    expected_observations: tuple[str, ...]  # 预期观察点（写入报告供人工对照）
    params_note: str  # 注入参数说明（位移距离/目标位置，写入报告）
    restore: tuple[FaultSpec, ...] = ()  # 可选恢复动作（如 hide_block 回移）


# ---------- 场景参数常量 ----------

# 托盘位移（米/弧度，delta 供 move_tray_during_travel / move_tray_and_block）
_TRAY_DX = 0.06
_TRAY_DY = 0.03
_TRAY_DYAW = 0.15
# 块角位移（把源区块拖出源区）
_BLOCK_DX = 0.10
_BLOCK_DY = 0.08
# 源区块隐藏点（基系）：源区对侧桌角附近（远离源区与托盘，围栏内）
_HIDE_X = 0.05
_HIDE_Y = 0.25
# 源区块离开判据（法兰离源区中心水平距离，米）
_SOURCE_LEAVE_DIST = 0.15
# 同色歧义落点偏移（米）：红块放红槽槽心旁 8mm（槽识别容差内，不贴槽线）——
# 命中 #1339 §三.4 同色双候选消歧（槽候选符合几何 + 偏移方块候选不符合）
_AMBIGUOUS_OFFSET_M = 0.008


def source_center(layout: LayoutSpec) -> tuple[float, float]:
    """源区几何中心（基系，六块均值；场景触发谓词与报告共用，唯一实现）。"""
    xs = [b["base_x"] for b in layout.blocks]
    ys = [b["base_y"] for b in layout.blocks]
    return (sum(xs) / len(xs), sum(ys) / len(ys))


# 观察收口正则（唯一实现：scenarios 定义、report 引用——同一功能禁止重复实现）。
# 与生产侧 Agent 日志逐条核对（#1403 评审 P1-2）：
# - 任务完成路径**不写 JSONL 收口日志**（task.py 完成分支只播 wav + socket.io
#   TASK_COMPLETED + save_report；任务一同构），故无 task*_done；
# - 任务二不完整收口唯一日志 = `task2_incomplete`（task.py:408）；
# - `task*_error` 仅异常上抛路径（orchestrator `_run_task`）；
# - `stop`/`reset` 为关机/复位指令（orchestrator.handle_stop/handle_reset）。
TERMINAL_ACTION_PATTERN = (
    r"^(task1_ai_fail|task1_capture_fail|task2_ai_fail|task2_capture_fail|"
    r"task2_incomplete|bootstrap_failed|task1_cancelled|task2_cancelled|"
    r"task1_error|task2_error|stop|reset)$"
)


def _terminal_log() -> LogPattern:
    """观察终止公开事件：任务收口（失败/不完整/取消/停止；完成路径无 JSONL 收口日志）。

    任务正常完成时观察窗口以 placed 步骤收口或观察超时结束（README 已注明），
    timeout 只影响等待不构成业务失败门。
    """
    return LogPattern(action_regex=TERMINAL_ACTION_PATTERN)


# ---------- 九场景定义 ----------


def build_move_tray_during_travel(layout: LayoutSpec) -> FaultScenario:
    """托盘在小车(机器人携带块)行进途中被拖走：托盘板平移+旋转。"""
    sx, sy = source_center(layout)
    return FaultScenario(
        name="move_tray_during_travel",
        summary="机器人携带块离开源区后、放置前，托盘板被整体拖走（平移+旋转）",
        task="task2",
        steps=(
            ScenarioStep(
                name="step_started",
                trigger=ScenarioTrigger(name="pick_place", log=LogPattern(action_regex=r"^pick_place$")),
            ),
            ScenarioStep(
                name="carrying",
                trigger=ScenarioTrigger(
                    name="picked_and_departed",
                    sim=(SimPredicate(SimPredicateKind.HOLDING, ()),),
                ),
            ),
            ScenarioStep(
                name="departed_source",
                trigger=ScenarioTrigger(
                    name="departed_source",
                    sim=(SimPredicate(SimPredicateKind.FLANGE_FAR, (sx, sy, _SOURCE_LEAVE_DIST)),),
                ),
                faults=(
                    FaultSpec(
                        name="tray_move",
                        endpoint="/api/tray/move",
                        mode=FaultMode.DELTA,
                        x=_TRAY_DX,
                        y=_TRAY_DY,
                        yaw=_TRAY_DYAW,
                        note=f"托盘平移 ({_TRAY_DX}m, {_TRAY_DY}m) + yaw +{_TRAY_DYAW}rad",
                    ),
                ),
            ),
        ),
        observe_until=_terminal_log(),
        observe_timeout_s=300.0,
        expected_observations=(
            "托盘位姿变化后 Agent 复检/放置行为出现异常感知（board_recheck_* / placement_anomalous 日志）",
            "机器人不因托盘板消失而硬塞/错误释放；步骤结果如实进入报告",
        ),
        params_note=f"托盘位移 delta=({_TRAY_DX}m, {_TRAY_DY}m, yaw +{_TRAY_DYAW}rad)，触发于携带块离开源区({sx:.3f},{sy:.3f}) 距离>{_SOURCE_LEAVE_DIST}m",
    )


def build_move_block_during_multiview(layout: LayoutSpec) -> FaultScenario:
    """多目建档窗口把源区另一块拖走（报告注：多目窗口无独立日志，绑定 recap 后窗口）。"""
    src_blocks = {b["color"]: (b["base_x"], b["base_y"]) for b in layout.blocks}
    # 触发用源区中心（机械臂在源区 = 多目/建档窗口）
    sx, sy = source_center(layout)
    _ = src_blocks  # 保留映射备用（隐藏点计算）
    return FaultScenario(
        name="move_block_during_multiview",
        summary="任务二识别完成（recap）后多目建档窗口，源区另一块被拖出源区",
        task="task2",
        steps=(
            ScenarioStep(
                name="recap",
                trigger=ScenarioTrigger(name="recap", log=LogPattern(action_regex=r"^recap$")),
            ),
            ScenarioStep(
                name="at_source_multiview",
                trigger=ScenarioTrigger(
                    name="at_source_multiview",
                    sim=(
                        SimPredicate(SimPredicateKind.RELEASED, ()),
                        SimPredicate(SimPredicateKind.FLANGE_NEAR, (sx, sy, 0.25)),
                    ),
                ),
                faults=(
                    FaultSpec(
                        name="block_move_blue",
                        endpoint="/api/blocks/blue/move",
                        mode=FaultMode.ABSOLUTE,
                        x=_HIDE_X,
                        y=_HIDE_Y,
                        yaw=0.0,
                        note=f"蓝色块拖至基系 ({_HIDE_X}m, {_HIDE_Y}m)（源区对侧）",
                    ),
                ),
            ),
        ),
        observe_until=_terminal_log(),
        observe_timeout_s=300.0,
        expected_observations=(
            "蓝色块相关步骤出现 block_locate_failed / step_skipped(block_not_found) 日志",
            "其余步骤执行不受影响（若触发恰当）；步骤结果如实进入报告",
        ),
        params_note=f"蓝色块目标=基系 ({_HIDE_X}m, {_HIDE_Y}m)（源区块平均位 ({sx:.3f},{sy:.3f})，多目窗口=recap 后释放态）",
    )


def build_move_tray_and_block(layout: LayoutSpec) -> FaultScenario:
    """托盘与另一块同时被移动：机器人携带块在途时托盘板拖走 + 源区另一块换位。"""
    sx, sy = source_center(layout)
    return FaultScenario(
        name="move_tray_and_block",
        summary="携带在途时托盘板拖走且源区另一块换位（双扰动）",
        task="task2",
        steps=(
            ScenarioStep(
                name="step_started",
                trigger=ScenarioTrigger(name="pick_place", log=LogPattern(action_regex=r"^pick_place$")),
            ),
            ScenarioStep(
                name="carrying",
                trigger=ScenarioTrigger(
                    name="picked",
                    sim=(SimPredicate(SimPredicateKind.HOLDING, ()),),
                ),
            ),
            ScenarioStep(
                name="departed_source",
                trigger=ScenarioTrigger(
                    name="departed_source",
                    sim=(SimPredicate(SimPredicateKind.FLANGE_FAR, (sx, sy, _SOURCE_LEAVE_DIST)),),
                ),
                faults=(
                    FaultSpec(
                        name="tray_move",
                        endpoint="/api/tray/move",
                        mode=FaultMode.DELTA,
                        x=_TRAY_DX,
                        y=_TRAY_DY,
                        yaw=_TRAY_DYAW,
                        note=f"托盘平移 ({_TRAY_DX}m, {_TRAY_DY}m) + yaw +{_TRAY_DYAW}rad",
                    ),
                    FaultSpec(
                        name="block_move_purple",
                        endpoint="/api/blocks/purple/move",
                        mode=FaultMode.DELTA,
                        x=_BLOCK_DX,
                        y=_BLOCK_DY,
                        yaw=0.0,
                        note=f"紫色块平移 ({_BLOCK_DX}m, {_BLOCK_DY}m)",
                    ),
                ),
            ),
        ),
        observe_until=_terminal_log(),
        observe_timeout_s=300.0,
        expected_observations=(
            "托盘复检与源区块解析同时出现异常感知（board_recheck_* / block_locate_failed 日志）",
            "步骤结果如实进入报告，错误释放/错误放置行为在报告标注",
        ),
        params_note=f"托盘 delta=({_TRAY_DX}m,{_TRAY_DY}m,yaw +{_TRAY_DYAW}rad)；紫块 delta=({_BLOCK_DX}m,{_BLOCK_DY}m)",
    )


def build_hide_block_temporarily(layout: LayoutSpec) -> FaultScenario:
    """源区一块暂时消失：recap 后移出源区，观察 Agent 缺块反应后再回移（恢复）。"""
    sx, sy = source_center(layout)
    src_bx = _hide_source_x(layout)
    src_by = _hide_source_y(layout)
    return FaultScenario(
        name="hide_block_temporarily",
        summary="源区一格块被暂时移走（观察到缺块反应后由本脚本回移恢复）",
        task="task2",
        steps=(
            ScenarioStep(
                name="recap",
                trigger=ScenarioTrigger(name="recap", log=LogPattern(action_regex=r"^recap$")),
            ),
            ScenarioStep(
                name="hide",
                trigger=ScenarioTrigger(
                    name="released_at_source",
                    sim=(
                        SimPredicate(SimPredicateKind.RELEASED, ()),
                        SimPredicate(SimPredicateKind.FLANGE_NEAR, (sx, sy, 0.25)),
                    ),
                ),
                faults=(
                    FaultSpec(
                        name="block_move_blue_hide",
                        endpoint="/api/blocks/blue/move",
                        mode=FaultMode.ABSOLUTE,
                        x=_HIDE_X,
                        y=_HIDE_Y,
                        yaw=0.0,
                        note=f"蓝色块暂时移出源区至 ({_HIDE_X}m, {_HIDE_Y}m)",
                    ),
                ),
            ),
        ),
        observe_until=_terminal_log(),
        observe_timeout_s=300.0,
        expected_observations=(
            "蓝色块步骤 block_locate_failed / step_skipped(block_not_found)（缺块被识别，不硬抓）",
            "恢复动作前观察窗口内的日志全部如实记录",
            "（恢复动作在观察终止后注入，最终真值反映回移结果）",
        ),
        params_note=f"蓝色块暂移目标=基系 ({_HIDE_X}m, {_HIDE_Y}m)；恢复动作=相对隐藏点 delta ({src_bx - _HIDE_X}m, {src_by - _HIDE_Y}m) 回原位",
        restore=(
            FaultSpec(
                name="block_move_blue_restore",
                endpoint="/api/blocks/blue/move",
                mode=FaultMode.DELTA,
                x=src_bx - _HIDE_X,
                y=src_by - _HIDE_Y,
                yaw=0.0,
                note=f"蓝色块回移：delta=({src_bx - _HIDE_X}m, {src_by - _HIDE_Y}m) 回源区原位",
            ),
        ),
    )


def _hide_source_x(layout: LayoutSpec) -> float:
    return next(b["base_x"] for b in layout.blocks if b["color"] == "blue")


def _hide_source_y(layout: LayoutSpec) -> float:
    return next(b["base_y"] for b in layout.blocks if b["color"] == "blue")


def build_drop_block_during_carry(layout: LayoutSpec) -> FaultScenario:
    """携带途中掉落：携带块离开源区后 release（关泵 = 解焊沉降落定，等价掉块）。"""
    sx, sy = source_center(layout)
    return FaultScenario(
        name="drop_block_during_carry",
        summary="机器人携带块行进途中被释放（关泵），块掉落在中间路径",
        task="task2",
        steps=(
            ScenarioStep(
                name="step_started",
                trigger=ScenarioTrigger(name="pick_place", log=LogPattern(action_regex=r"^pick_place$")),
            ),
            ScenarioStep(
                name="carrying",
                trigger=ScenarioTrigger(
                    name="picked",
                    sim=(SimPredicate(SimPredicateKind.HOLDING, ()),),
                ),
            ),
            ScenarioStep(
                name="departed_source",
                trigger=ScenarioTrigger(
                    name="departed_source",
                    sim=(SimPredicate(SimPredicateKind.FLANGE_FAR, (sx, sy, _SOURCE_LEAVE_DIST)),),
                ),
                faults=(
                    FaultSpec(
                        name="drop_release",
                        endpoint="/api/panel/release",
                        note=f"在途关泵（掉落点=触发时刻法兰下方，离源区>{_SOURCE_LEAVE_DIST}m）",
                    ),
                ),
            ),
        ),
        observe_until=_terminal_log(),
        observe_timeout_s=300.0,
        expected_observations=(
            "掉落被感知：recovery_* 系列或 placed 超时/异常日志（不应静默当作成功）",
            "机器人不继续携带空气块放置；恢复动作（回源/重取）如实进入报告",
        ),
        params_note=f"触及时机=携带块绕过源区({sx:.3f},{sy:.3f}) {_SOURCE_LEAVE_DIST}m 后 release（掉落点真值经面板视图记录）",
    )


def build_fail_one_capture() -> FaultScenario:
    """一次采图失败：置位后下一次 CAPTURE 回 FAILED（任务卡拍照或其他采图）。"""
    return FaultScenario(
        name="fail_one_capture",
        summary="置位一次性采图失败注入：下一次 CAPTURE 不写图、回 FAILED（任务卡/多目拍照）",
        task="both",
        steps=(
            ScenarioStep(
                name="task_started",
                trigger=ScenarioTrigger(
                    name="task_started",
                    log=LogPattern(action_regex=r"^(task1_start|task2_start)$"),
                ),
                faults=(
                    FaultSpec(
                        name="fail_next_capture",
                        endpoint="/api/panel/fail_next_capture",
                        note="一次性置位：下一次 CAPTURE 回 FAILED;0;CAPTURE; 并自动解除",
                    ),
                ),
            ),
        ),
        observe_until=_terminal_log(),
        observe_timeout_s=300.0,
        expected_observations=(
            "task1_capture_fail 或 task2_capture_fail 日志（任务卡拍照失败被识别并播报）",
            "一次失败只生效一次（后续采图恢复 SUCCESS，日志/图片证据可见）",
        ),
        params_note="一次性注入（详见 /api/panel/fail_next_capture 语义：armed 后下一次 CAPTURE 消费并自动解除）",
    )


def build_make_same_color_ambiguous(layout: LayoutSpec) -> FaultScenario:
    """同色歧义：把红色块放到红色目标槽上（源区红块消失 + 红槽已被红块占据）。"""
    sx, sy = source_center(layout)
    return FaultScenario(
        name="make_same_color_ambiguous",
        summary="红色块预置到红色槽槽心旁 8mm（同色双候选身份消歧：槽候选符合几何 + 红块候选偏移不符），源区同时缺红块",
        task="task2",
        steps=(
            ScenarioStep(
                name="recap",
                trigger=ScenarioTrigger(name="recap", log=LogPattern(action_regex=r"^recap$")),
            ),
            ScenarioStep(
                name="place_same_color",
                trigger=ScenarioTrigger(
                    name="released_at_source",
                    sim=(
                        SimPredicate(SimPredicateKind.RELEASED, ()),
                        SimPredicate(SimPredicateKind.FLANGE_NEAR, (sx, sy, 0.25)),
                    ),
                ),
                faults=(
                    FaultSpec(
                        name="block_move_red_to_red_slot",
                        endpoint="/api/blocks/red/move",
                        mode=FaultMode.ABSOLUTE,
                        x="$slot:red",
                        y="$slot:red",
                        offset_dx=_AMBIGUOUS_OFFSET_M,
                        offset_dy=0.0,
                        yaw=0.0,
                        note=(
                            f"红块目标=红槽槽心旁 {_AMBIGUOUS_OFFSET_M * 1000:.0f}mm"
                            "（制造同色双候选：槽线候选符合几何 + 偏移红块候选不符；源区缺红块）"
                        ),
                    ),
                ),
            ),
        ),
        observe_until=_terminal_log(),
        observe_timeout_s=300.0,
        expected_observations=(
            "同色双候选消歧路径：槽候选与红块候选同帧出现，#1339 §三.4 第一分支（符合几何的槽候选保留 + 偏移方块候选独立）",
            "红块放置步骤按槽候选解析/或出现 block_locate_failed（源区缺红块），不硬放、不错误释放",
            "（与「红块放槽心=终态占位」不同：本场景槽线候选仍在，以未解析/消歧日志为预期；现场以 #1351 验收口径对照）",
        ),
        params_note=(
            f"红块目标=红槽槽心 + 基系偏移 ({_AMBIGUOUS_OFFSET_M}m, 0m)"
            "（槽心旁 8mm，槽线识别容差内；slot 经视图 slots 真值换算）；放置时源区红块缺失"
        ),
    )


def build_occlude_target_slot(layout: LayoutSpec) -> FaultScenario:
    """异色遮槽：蓝色块放到黄色槽（遮挡槽色标记/占据槽位）。"""
    sx, sy = source_center(layout)
    return FaultScenario(
        name="occlude_target_slot",
        summary="异色块（蓝）放到黄色目标槽上：槽色被遮挡 + 槽位被异地色块占据",
        task="task2",
        steps=(
            ScenarioStep(
                name="recap",
                trigger=ScenarioTrigger(name="recap", log=LogPattern(action_regex=r"^recap$")),
            ),
            ScenarioStep(
                name="place_occluder",
                trigger=ScenarioTrigger(
                    name="released_at_source",
                    sim=(
                        SimPredicate(SimPredicateKind.RELEASED, ()),
                        SimPredicate(SimPredicateKind.FLANGE_NEAR, (sx, sy, 0.25)),
                    ),
                ),
                faults=(
                    FaultSpec(
                        name="block_move_blue_to_yellow_slot",
                        endpoint="/api/blocks/blue/move",
                        mode=FaultMode.ABSOLUTE,
                        x="$slot:yellow",
                        y="$slot:yellow",
                        yaw=0.0,
                        note="蓝色块目标=黄色槽槽心（遮挡槽色标记）",
                    ),
                ),
            ),
        ),
        observe_until=_terminal_log(),
        observe_timeout_s=300.0,
        expected_observations=(
            "黄色块步骤出现 tray_occupied / 复检异常日志（槽被异色块占）",
            "Agent 分辨槽被占并如实跳过（不暴力放置）",
        ),
        params_note="蓝色块移至黄槽槽心（仿真面板视图 slots 真值换算）",
    )


def build_occupy_all_slots(layout: LayoutSpec) -> FaultScenario:
    """全槽占用：源区全部块搬到各自同名色槽（6 槽全占）。"""
    sx, sy = source_center(layout)
    moves = tuple(
        FaultSpec(
            name=f"occupy_{color}",
            endpoint=f"/api/blocks/{color}/move",
            mode=FaultMode.ABSOLUTE,
            x=f"$slot:{color}",
            y=f"$slot:{color}",
            yaw=0.0,
            note=f"{color}块放入 {color}槽",
        )
        for color in ("red", "orange", "yellow", "green", "blue", "purple")
    )
    return FaultScenario(
        name="occupy_all_slots",
        summary="全部槽被源区同色块占满（任务二装配目标槽全部不可用）",
        task="task2",
        steps=(
            ScenarioStep(
                name="recap",
                trigger=ScenarioTrigger(name="recap", log=LogPattern(action_regex=r"^recap$")),
            ),
            ScenarioStep(
                name="occupy_all",
                trigger=ScenarioTrigger(
                    name="released_at_source",
                    sim=(
                        SimPredicate(SimPredicateKind.RELEASED, ()),
                        SimPredicate(SimPredicateKind.FLANGE_NEAR, (sx, sy, 0.25)),
                    ),
                ),
                faults=moves,
            ),
        ),
        observe_until=_terminal_log(),
        observe_timeout_s=300.0,
        expected_observations=(
            "装配步骤逐条 transition 到 tray_occupied（全部跳过）或不安全动作被如实记录",
            "报告标注失败阶段与全部槽位关系快照",
        ),
        params_note="六块（红/橙/黄/绿/蓝/紫）依次放入同名色槽（槽位经视图 slots 真值换算）",
    )


# 场景注册表（构建函数需 layout 时按需调 __build__）


def _build_all(layout: LayoutSpec | None = None) -> dict[str, FaultScenario]:
    """构建全部九场景。需要布局真值的场景在调用时构建（源区中心/槽位真值运行时取）。"""
    if layout is None:
        raise ScenarioError("构建场景需要布局（load_fixed_layout 结果）")
    return {
        "move_tray_during_travel": build_move_tray_during_travel(layout),
        "move_block_during_multiview": build_move_block_during_multiview(layout),
        "move_tray_and_block": build_move_tray_and_block(layout),
        "hide_block_temporarily": build_hide_block_temporarily(layout),
        "drop_block_during_carry": build_drop_block_during_carry(layout),
        "fail_one_capture": build_fail_one_capture(),
        "make_same_color_ambiguous": build_make_same_color_ambiguous(layout),
        "occlude_target_slot": build_occlude_target_slot(layout),
        "occupy_all_slots": build_occupy_all_slots(layout),
    }


def scenario_by_name(name: str, layout: LayoutSpec) -> FaultScenario:
    """按名称取场景定义；未知名称抛 ScenarioError（不含糊回退）。"""
    scenarios = _build_all(layout)
    if name not in scenarios:
        raise ScenarioError(f"未知场景: {name}（可选: {', '.join(sorted(scenarios))}）")
    return scenarios[name]


def scenario_names(layout: LayoutSpec) -> tuple[str, ...]:
    """全部场景名（顺序即 #1341 清单顺序）。"""
    return tuple(_build_all(layout))
