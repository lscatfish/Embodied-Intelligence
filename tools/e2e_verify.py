"""端到端验证脚本（自包含，跑完即退出）。

在线程内启动 mock VM / mock AUBO，通过真实 TCP 驱动新架构（服务对象 + 任务对象）：
  1. 意图识别（真实 LM Studio）
  2. 单条抓取-放置流程（真实 TCP + 基坐标解算 + 消歧）
  3. 同色消歧（T_RED 返回 2 个物体）
  4. 停止/复位流程

用法：
    uv run python tools/e2e_verify.py
"""

from __future__ import annotations

import asyncio
import socket
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mock.vm_server import build_response  # noqa: E402

from embodied_agent.agent.context import AgentContext  # noqa: E402
from embodied_agent.agent.evidence import EvidenceStore  # noqa: E402
from embodied_agent.agent.intent import judge_intent  # noqa: E402
from embodied_agent.agent.orchestrator import AgentOrchestrator  # noqa: E402
from embodied_agent.agent.state import AgentState  # noqa: E402
from embodied_agent.agent.tasks import AssemblyTaskRunner  # noqa: E402
from embodied_agent.ai.client import AIClient  # noqa: E402
from embodied_agent.ai.models import AssemblyTask  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.gui.waypoint import WaypointManager  # noqa: E402
from embodied_agent.robot.client import RobotClient  # noqa: E402
from embodied_agent.robot.service import RobotService  # noqa: E402
from embodied_agent.transform.coordinate import CoordinateTransform  # noqa: E402
from embodied_agent.vision.service import VisionService, WorldState  # noqa: E402
from embodied_agent.vision.vm_client import VmClient  # noqa: E402

# ─── 线程内 mock 服务 ───

class MockVmServer:
    def __init__(self):
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(1)
        self.port = self._srv.getsockname()[1]
        self._stop = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self._stop.set()
        try:
            self._srv.close()
        except OSError:
            pass

    def _run(self):
        self._srv.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except (socket.timeout, OSError):
                continue
            with conn:
                conn.settimeout(0.2)
                buf = b""
                while not self._stop.is_set():
                    try:
                        chunk = conn.recv(4096)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not chunk:
                        break
                    buf += chunk
                    while b"\r\n" in buf:
                        line, buf = buf.split(b"\r\n", 1)
                        cmd = line.decode("ascii", errors="replace").strip()
                        if cmd:
                            conn.sendall(build_response(cmd).encode("ascii"))


class MockAuboDevice:
    POSE = "POSE,0.300000,-0.200000,0.150000,1.000000,0.000000,0.000000,0.000000"

    def __init__(self, port):
        self._port = port
        self._stop = threading.Event()
        self._sock = None
        self.received: list[str] = []
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass

    def _run(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.connect(("127.0.0.1", self._port))
        self._sock = sock
        sock.settimeout(0.2)
        buf = ""
        while not self._stop.is_set():
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            buf += chunk.decode("ascii", errors="replace")
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                cmd = line.rstrip("\r")
                if not cmd:
                    continue
                self.received.append(cmd)
                if cmd.startswith("GETPOSE"):
                    sock.sendall((self.POSE + "\n").encode("ascii"))
                else:
                    sock.sendall(b"OK\n")
        sock.close()


class FakeSpeech:
    """内存语音客户端：记录播报调用，不依赖真实语音服务。"""

    def __init__(self):
        self.spoken: list[str] = []

    @property
    def is_connected(self):
        return True

    def on_wakeup(self, cb):
        pass

    def on_asr_result(self, cb):
        pass

    async def speak(self, text):
        self.spoken.append(text)
        print(f"  [TTS] {text}")

    async def speak_file(self, path):
        self.spoken.append(f"__file__:{Path(path).name}")
        print(f"  [TTS 文件] {Path(path).name}")

    async def wait_for_tts_done(self, timeout=30.0):
        return True

    async def cancel_speak(self):
        pass


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ─── 验证主流程 ───

async def async_main() -> int:
    print("=" * 60)
    print("端到端验证（异步架构 + 服务对象/任务对象）")
    print("=" * 60)

    config = AppConfig()
    config.capture_positions = 1
    passed = 0
    failed = 0
    tmp = Path(tempfile.mkdtemp(prefix="e2e_"))

    # 1. 启动 mock VM
    vm_server = MockVmServer()
    vm_client = VmClient(host="127.0.0.1", port=vm_server.port, timeout=2.0, image_dir=config.image_dir)
    assert await vm_client.connect(), "VM 连接失败"
    print(f"[OK] mock VM 已连接 (端口 {vm_server.port})")

    # 2. 启动 RobotClient 服务端 + mock AUBO
    robot_port = _free_port()
    robot_client = RobotClient(host="127.0.0.1", port=robot_port, timeout=3.0)
    await robot_client.establish()
    device = MockAuboDevice(robot_port)
    for _ in range(500):
        if robot_client.is_connected:
            break
        await asyncio.sleep(0.01)
    assert robot_client.is_connected, "Robot 连接失败"
    print(f"[OK] mock AUBO 已连接 (端口 {robot_port})")

    # 3. 组装服务对象 + 上下文 + orchestrator
    transform = CoordinateTransform(config)
    world = WorldState()
    vision = VisionService(vm_client, transform, world)
    robot = RobotService(robot_client, WaypointManager(str(tmp / "waypoints.json")), config)
    speech = FakeSpeech()
    ai = AIClient(base_url=config.ai_base_url, model=config.ai_model,
                  max_tokens=config.ai_max_tokens, timeout_s=config.ai_timeout_s)
    ctx = AgentContext(
        config=config, speech=speech, vision=vision, robot=robot, ai=ai,
        world=world, evidence=EvidenceStore(str(tmp / "evidence")), transform=transform,
        gui=None, logger=None,
    )
    orch = AgentOrchestrator(ctx)

    # ── 验证 1: 意图识别（真实 LM Studio） ──
    print("\n[验证 1] 意图识别（真实 LM Studio）...")
    try:
        intent = await judge_intent("启动装配任务", ai)
        if intent == "task2":
            print(f"[PASS] '启动装配任务' → {intent}")
            passed += 1
        else:
            print(f"[FAIL] '启动装配任务' → {intent} (期望 task2)")
            failed += 1
    except Exception as exc:
        print(f"[FAIL] 意图识别异常: {exc}")
        failed += 1

    # ── 验证 2: 单条抓取-放置流程（真实 TCP + 基坐标解算） ──
    print("\n[验证 2] 单条抓取-放置流程（真实 TCP）...")
    device.received.clear()
    runner = AssemblyTaskRunner(ctx)
    task = AssemblyTask(seq=1, block_color="红", target_color="黄")
    try:
        await runner._execute_one(task, total=1)
        cmds = device.received
        checks = {
            "LIGHT_ON": "LIGHT_ON" in cmds,
            "MOVEJ(观察位/抓取)": any(c.startswith("MOVEJ") for c in cmds),
            "DESCEND": any(c.startswith("DESCEND") for c in cmds),
            "GRIP": "GRIP" in cmds,
            "ASCEND": any(c.startswith("ASCEND") for c in cmds),
            "RELEASE": "RELEASE" in cmds,
            "GETPOSE": "GETPOSE" in cmds,
            "已放置状态记录": world.placed.get("红") == "黄",
        }
        all_ok = all(checks.values())
        for name, ok_flag in checks.items():
            print(f"  {'[PASS]' if ok_flag else '[FAIL]'} {name}")
        if all_ok:
            print(f"[PASS] 抓取-放置流程完整（共 {len(cmds)} 条机器人命令）")
            passed += 1
        else:
            print("[FAIL] 抓取-放置流程不完整")
            failed += 1
    except Exception as exc:
        import traceback
        traceback.print_exc()
        print(f"[FAIL] 抓取-放置异常: {exc}")
        failed += 1

    # ── 验证 3: 同色消歧（T_RED 返回 2 个物体，基坐标系） ──
    print("\n[验证 3] 同色消歧（基坐标系）...")
    try:
        from embodied_agent.robot.pose import RobotPose

        pose = await robot.get_pose()
        # world 里已有 红→黄 的放置记录（验证 2），红方块放在黄托盘基坐标上
        # T_RED 返回 2 个物体：真红托盘 + 已放置的红方块
        tray = await vision.find_tray("红", pose)
        if tray is not None:
            base = vision.base_position(tray)
            print(f"[PASS] 消歧选中真红托盘，基坐标 ({base[0]:.4f}, {base[1]:.4f})")
            passed += 1
        else:
            print("[FAIL] 消歧后未找到红托盘")
            failed += 1
        assert isinstance(pose, RobotPose)
    except Exception as exc:
        print(f"[FAIL] 消歧验证异常: {exc}")
        failed += 1

    # ── 验证 4: 停止/复位流程 ──
    print("\n[验证 4] 停止流程...")
    try:
        device.received.clear()
        await orch.handle_stop()
        cmds = device.received
        if "STOP" in cmds and "RELEASE" in cmds and "HOME" in cmds and orch.state == AgentState.IDLE:
            print("[PASS] 停止流程：STOP + RELEASE + HOME，状态回到 IDLE")
            passed += 1
        else:
            print(f"[FAIL] 停止流程不完整: {cmds}, state={orch.state}")
            failed += 1
    except Exception as exc:
        print(f"[FAIL] 停止流程异常: {exc}")
        failed += 1

    # 清理
    device.stop()
    await robot_client.disconnect()
    await vm_client.disconnect()
    vm_server.stop()

    print("\n" + "=" * 60)
    print(f"结果: {passed} 通过, {failed} 失败")
    print("=" * 60)
    return 1 if failed else 0


def main() -> None:
    sys.exit(asyncio.run(async_main()))


if __name__ == "__main__":
    main()
