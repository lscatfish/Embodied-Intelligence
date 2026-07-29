"""视觉服务对象：检测路由 + 同色消歧。

对上（任务对象）只暴露简单方法，内部按 vision_backend 路由到检测适配器
（VmDetectAdapter / OpenCVDetectBackend）。两适配器都输出绝对坐标（米），
消歧/占用比较在机器人基坐标系进行（不同拍照位姿下相机坐标不可比）。
"""

from __future__ import annotations

from embodied_agent.logging_utils import logged
from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.backend import DetectBackend
from embodied_agent.vision.colors import to_zh
from embodied_agent.vision.models import BlockObject, TrayObject, VisionObject
from embodied_agent.vision.vm_client import VmClient

# 消歧距离阈值（基坐标，米）：已放置方块 20mm 内的同色物体判定为"已放置的方块"
DISAMBIGUATE_THRESHOLD_M = 0.02


class WorldState:
    """已放置状态（基坐标系）。占用检查与消歧的唯一事实来源。"""

    def __init__(self) -> None:
        self.placed: dict[str, str] = {}  # 方块色(中文) -> 托盘色(中文)
        self.placed_positions: list[tuple[float, float]] = []  # 已放置方块的基坐标 (x, y)
        self.mapped: dict[str, tuple[float, float]] = {}  # 建图缓存："B_红"/"T_黄" -> 平均基坐标

    def mark_placed(self, block: BlockObject, tray: TrayObject, tray_base: tuple[float, float]) -> None:
        """放置成功后记录。"""
        self.placed[to_zh(block.color)] = to_zh(tray.color)
        self.placed_positions.append(tray_base)

    def is_occupied(self, tray_color: str) -> bool:
        """目标托盘是否已被（自己）放置的方块占用。"""
        return to_zh(tray_color) in self.placed.values()

    def is_near_placed(self, base_xy: tuple[float, float], threshold: float = DISAMBIGUATE_THRESHOLD_M) -> bool:
        """某基坐标是否靠近已放置方块（用于排除同色误检）。"""
        return any((base_xy[0] - px) ** 2 + (base_xy[1] - py) ** 2 < threshold**2 for px, py in self.placed_positions)

    def set_mapped(self, key: str, base_xy: tuple[float, float]) -> None:
        """写入建图平均位置。key: "B_红"（方块）或 "T_黄"（托盘）。"""
        self.mapped[key] = base_xy

    def mapped_xy(self, key: str) -> tuple[float, float] | None:
        return self.mapped.get(key)

    def reset(self) -> None:
        """清空（新一局装配开始前调用）。"""
        self.placed.clear()
        self.placed_positions.clear()
        self.mapped.clear()


class VisionService:
    """视觉服务。任务对象只调这里的方法，不关心后端与消歧细节。"""

    def __init__(self, vm: VmClient, backend: DetectBackend, world: WorldState, logger=None):
        self._vm = vm  # 共享连接层：拍照 / 探活 / 裸检测（两后端都走 VM TCP）
        self._backend = backend  # 检测接缝：VmDetectAdapter / OpenCVDetectBackend
        self._world = world
        self._logger = logger  # AgentLogger | None

    @property
    def is_connected(self) -> bool:
        return self._vm.is_connected

    @property
    def opencv_backend(self):
        """OpenCV 后端（调试路由/标定页取颜色档案用）；非 opencv 后端时返回 None。"""
        from embodied_agent.vision.opencv.backend import OpenCVDetectBackend

        return self._backend if isinstance(self._backend, OpenCVDetectBackend) else None

    async def apply_config(self, *, host: str, port: int, timeout: float, image_dir: str) -> None:
        """热更新视觉连接参数（透传 VmClient；host/port 变化自动重连一次）。"""
        await self._vm.apply_config(host=host, port=port, timeout=timeout, image_dir=image_dir)

    async def probe(self) -> bool:
        """探活：透传 VmClient（复用业务连接主动往返）。"""
        return await self._vm.probe()

    async def detect_raw(self, color: str):
        """裸检测（调试用）：不做区域包装与消歧，直接返回 VM 的 DetectResult（相机系 mm）。"""
        return await self._vm.detect_objects(color)

    # ─── 拍照 ───

    @logged("vision")
    async def capture_task_card(self) -> str:
        """触发任务卡拍照，返回新图片路径。"""
        return await self._vm.capture_task_card()

    # ─── 检测（原始列表，物体已带绝对坐标与 capture_pose） ───

    @logged("vision")
    async def detect_blocks(
        self, color: str, capture_pose: RobotPose, *, waypoint: str, layer: str | None = None
    ) -> list[BlockObject]:
        """检测源区指定颜色方块（绝对坐标，米）。waypoint 必填（选标定层 / 路由依据）。"""
        objects = await self._backend.detect(color, waypoint, capture_pose, layer=layer)
        return [self._wrap(obj, BlockObject, color, capture_pose) for obj in objects]

    @logged("vision")
    async def detect_trays(
        self, color: str, capture_pose: RobotPose, *, waypoint: str, layer: str | None = None
    ) -> list[TrayObject]:
        """检测目标区指定颜色托盘（绝对坐标，米）。layer 语义同 detect_blocks。"""
        objects = await self._backend.detect(color, waypoint, capture_pose, layer=layer)
        return [self._wrap(obj, TrayObject, color, capture_pose) for obj in objects]

    @logged("vision")
    async def detect_blocks_with_evidence(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        layer: str | None = None,
    ):
        """OpenCV 检测方块，并返回同次拍照的世界对象、像素检测与图片路径。"""
        backend = self.opencv_backend
        if backend is None:
            raise RuntimeError("带图像证据的检测仅支持 OpenCV 视觉后端")
        batch = await backend.detect_with_evidence(color, waypoint, capture_pose, layer=layer)
        batch.objects = [self._wrap(obj, BlockObject, color, capture_pose) for obj in batch.objects]
        return batch

    @logged("vision")
    async def detect_trays_with_evidence(
        self,
        color: str,
        capture_pose: RobotPose,
        *,
        waypoint: str,
        layer: str | None = None,
    ):
        """OpenCV 检测托盘，并返回同次拍照的世界对象、像素检测与图片路径。"""
        backend = self.opencv_backend
        if backend is None:
            raise RuntimeError("带图像证据的检测仅支持 OpenCV 视觉后端")
        batch = await backend.detect_with_evidence(color, waypoint, capture_pose, layer=layer)
        batch.objects = [self._wrap(obj, TrayObject, color, capture_pose) for obj in batch.objects]
        return batch

    # ─── 高阶：消歧 + 绝对坐标，一步到位 ───

    @logged("vision")
    async def find_block(
        self, color: str, capture_pose: RobotPose, *, waypoint: str, layer: str | None = None
    ) -> BlockObject | None:
        """找到源区目标方块（已排除已放置同色物体的误检）。找不到返回 None。"""
        blocks = await self.detect_blocks(color, capture_pose, waypoint=waypoint, layer=layer)
        return self._disambiguate(blocks, hint_key=f"B_{to_zh(color)}")

    @logged("vision")
    async def find_tray(
        self, color: str, capture_pose: RobotPose, *, waypoint: str, layer: str | None = None
    ) -> TrayObject | None:
        """找到真正的托盘色块（已排除已放置同色方块的误检）。找不到返回 None。"""
        trays = await self.detect_trays(color, capture_pose, waypoint=waypoint, layer=layer)
        return self._disambiguate(trays, hint_key=f"T_{to_zh(color)}")

    @logged("vision")
    async def confirm_placed(
        self, tray_color: str, capture_pose: RobotPose, *, waypoint: str, layer: str | None = None
    ) -> bool:
        """放置后复测：T_ 色块被遮挡/消失 = 放置成功；仍清晰可见 = 疑似未放上。"""
        tray = await self.find_tray(tray_color, capture_pose, waypoint=waypoint, layer=layer)
        return tray is None

    # ─── 标定热更新（九点标定完成/删层/切默认后由路由调用） ───

    def reload_calibration(self, waypoint: str) -> None:
        """热更新指定观察位的标定层（透传后端；VM 后端空实现）。"""
        self._backend.reload(waypoint)

    def remove_calibration(self, waypoint: str) -> None:
        """移除指定观察位的全部标定层（透传后端；VM 后端空实现）。"""
        self._backend.remove(waypoint)

    # ─── 内部 ───

    @staticmethod
    def _wrap(obj: VisionObject, cls, color: str, capture_pose: RobotPose):
        """绝对坐标包装为业务对象（带颜色与拍照位姿）。"""
        return cls(x=obj.x, y=obj.y, z=obj.z, angle=obj.angle, color=to_zh(color), capture_pose=capture_pose)

    def _disambiguate(self, objects: list, hint_key: str | None = None):
        """同色消歧（基坐标系）：排除已放置位置附近的物体；
        仍有多个候选且有建图提示时，取离建图位置最近的。"""
        if not objects:
            return None
        candidates = [obj for obj in objects if not self._world.is_near_placed(self._base_xy(obj))]
        if not candidates:
            return None
        if len(candidates) > 1 and hint_key:
            hint = self._world.mapped_xy(hint_key)
            if hint:
                candidates.sort(
                    key=lambda o: (self._base_xy(o)[0] - hint[0]) ** 2 + (self._base_xy(o)[1] - hint[1]) ** 2
                )
        return candidates[0]

    @staticmethod
    def _base_xy(obj: VisionObject) -> tuple[float, float]:
        """物体基坐标 (x_m, y_m)：适配器已输出绝对坐标米。"""
        return (obj.x, obj.y)

    def base_position(self, obj: VisionObject) -> tuple[float, float]:
        """公开：物体基坐标（WorldState.mark_placed 用）。"""
        return self._base_xy(obj)
