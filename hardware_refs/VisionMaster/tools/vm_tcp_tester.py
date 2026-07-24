from __future__ import annotations

import os
import socket
import threading
import queue
import time
import tkinter as tk
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText


CAPTURE_COMMAND = "CAPTURE"
DEFAULT_CAPTURE_DIR = Path(r"D:\TaskCardImages")
CAPTURE_POLL_INTERVAL_SECONDS = 0.1


class ConnectionState(Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    WAITING = "waiting"
    CAPTURING = "capturing"


@dataclass(frozen=True)
class FileStamp:
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class PresetCommand:
    label: str
    command: str
    color: str
    text_color: str = "#ffffff"


PRESET_COMMANDS = (
    PresetCommand("红色方块", "B_RED", "#dc2626"),
    PresetCommand("橙色方块", "B_ORANGE", "#ea580c"),
    PresetCommand("黄色方块", "B_YELLOW", "#eab308", "#111827"),
    PresetCommand("绿色方块", "B_GREEN", "#16a34a"),
    PresetCommand("蓝色方块", "B_BLUE", "#2563eb"),
    PresetCommand("紫色方块", "B_PURPLE", "#9333ea"),
    PresetCommand("红色托盘", "T_RED", "#dc2626"),
    PresetCommand("橙色托盘", "T_ORANGE", "#ea580c"),
    PresetCommand("黄色托盘", "T_YELLOW", "#eab308", "#111827"),
    PresetCommand("绿色托盘", "T_GREEN", "#16a34a"),
    PresetCommand("蓝色托盘", "T_BLUE", "#2563eb"),
    PresetCommand("紫色托盘", "T_PURPLE", "#9333ea"),
)


def snapshot_jpeg_files(directory: Path) -> dict[Path, FileStamp]:
    result: dict[Path, FileStamp] = {}
    for path in directory.iterdir():
        if not path.is_file() or path.suffix.lower() not in {".jpg", ".jpeg"}:
            continue
        stat = path.stat()
        result[path] = FileStamp(stat.st_size, stat.st_mtime_ns)
    return result


def select_stable_new_image(
    baseline: dict[Path, FileStamp],
    previous: dict[Path, FileStamp],
    current: dict[Path, FileStamp],
) -> Path | None:
    stable = [
        path
        for path, stamp in current.items()
        if path not in baseline
        and stamp.size > 0
        and previous.get(path) == stamp
    ]
    if not stable:
        return None
    return max(stable, key=lambda path: current[path].mtime_ns)


def wait_for_new_capture(
    directory: Path,
    baseline: dict[Path, FileStamp],
    timeout: float,
    poll_interval: float = CAPTURE_POLL_INTERVAL_SECONDS,
) -> Path | None:
    deadline = time.monotonic() + timeout
    previous: dict[Path, FileStamp] = {}
    while time.monotonic() < deadline:
        current = snapshot_jpeg_files(directory)
        selected = select_stable_new_image(baseline, previous, current)
        if selected is not None:
            return selected
        previous = {
            path: stamp for path, stamp in current.items() if path not in baseline
        }
        time.sleep(poll_interval)
    return None


def format_log_line(
    kind: str,
    message: str,
    now: datetime | None = None,
) -> str:
    timestamp = now or datetime.now()
    return f"[{timestamp:%H:%M:%S}] [{kind}] {message}\n"


class ProtocolError(ValueError):
    """Raised when a command or response violates the VM text protocol."""


@dataclass(frozen=True)
class ParsedResponse:
    status: str
    command: str
    x: float
    y: float
    raw: str
    warnings: tuple[str, ...] = ()


def validate_command(command: str) -> str:
    normalized = command.strip()
    if not normalized:
        raise ProtocolError("指令不能为空")
    try:
        normalized.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ProtocolError("指令只能包含 ASCII 字符") from exc
    if "\r" in normalized or "\n" in normalized:
        raise ProtocolError("指令中不能包含换行符，程序会自动追加 CRLF")
    return normalized


def encode_request(command: str) -> bytes:
    return (validate_command(command) + "\r\n").encode("ascii")


def parse_response(
    raw: str,
    expected_command: str | None = None,
) -> ParsedResponse:
    text = raw.rstrip("\r\n")
    fields = text.split(";")
    if fields and fields[-1] == "":
        fields.pop()
    if len(fields) < 4:
        raise ProtocolError(f"响应字段不足：预期至少4项，实际{len(fields)}项")

    status, command = fields[0].strip(), fields[1].strip()
    if not status or not command:
        raise ProtocolError("响应中的状态或命令为空")

    try:
        x, y = float(fields[2]), float(fields[3])
    except ValueError as exc:
        raise ProtocolError("响应中的 X 或 Y 不是有效数字") from exc

    warnings: list[str] = []
    if expected_command is not None and command != expected_command:
        warnings.append(f"返回命令 {command} 与请求 {expected_command} 不一致")
    if len(fields) > 4:
        warnings.append(f"响应包含 {len(fields) - 4} 个额外字段")

    return ParsedResponse(
        status=status,
        command=command,
        x=x,
        y=y,
        raw=text,
        warnings=tuple(warnings),
    )


def parse_port(text: str) -> int:
    try:
        port = int(text.strip())
    except ValueError as exc:
        raise ValueError("端口必须是整数") from exc
    if not 1 <= port <= 65535:
        raise ValueError("端口范围必须是 1 到 65535")
    return port


def parse_timeout(text: str) -> float:
    try:
        timeout = float(text.strip())
    except ValueError as exc:
        raise ValueError("超时必须是数字") from exc
    if timeout <= 0:
        raise ValueError("超时必须大于 0 秒")
    return timeout


class VmTcpClient:
    MAX_RESPONSE_BYTES = 4096

    def __init__(self) -> None:
        self._socket: socket.socket | None = None
        self._receive_buffer = bytearray()
        self._state_lock = threading.RLock()
        self._request_lock = threading.Lock()

    @property
    def connected(self) -> bool:
        with self._state_lock:
            return self._socket is not None

    def connect(self, host: str, port: int, timeout: float) -> None:
        self.disconnect()
        sock = socket.create_connection((host, port), timeout=timeout)
        sock.settimeout(timeout)
        with self._state_lock:
            self._socket = sock
            self._receive_buffer.clear()

    def request(self, command: str) -> str:
        payload = encode_request(command)
        with self._request_lock:
            with self._state_lock:
                sock = self._socket
            if sock is None:
                raise ConnectionError("尚未连接 VisionMaster")

            try:
                sock.sendall(payload)
                data = self._readline(sock)
                return data.decode("ascii").rstrip("\r\n")
            except (OSError, UnicodeDecodeError, ProtocolError, ValueError):
                self.disconnect()
                raise

    def send_only(self, command: str) -> None:
        payload = encode_request(command)
        with self._request_lock:
            with self._state_lock:
                sock = self._socket
            if sock is None:
                raise ConnectionError("尚未连接 VisionMaster")
            try:
                sock.sendall(payload)
            except OSError:
                self.disconnect()
                raise

    def _readline(self, sock: socket.socket) -> bytes:
        while True:
            newline_index = self._receive_buffer.find(b"\n")
            if newline_index >= 0:
                end = newline_index + 1
                if end > self.MAX_RESPONSE_BYTES:
                    raise ProtocolError("响应超过 4096 字节")
                line = bytes(self._receive_buffer[:end])
                del self._receive_buffer[:end]
                return line

            if len(self._receive_buffer) > self.MAX_RESPONSE_BYTES:
                raise ProtocolError("响应超过 4096 字节")

            chunk = sock.recv(1024)
            if not chunk:
                if self._receive_buffer:
                    raise ProtocolError("响应缺少换行结束符")
                raise ConnectionError("VisionMaster 已关闭连接")
            self._receive_buffer.extend(chunk)

    def disconnect(self) -> None:
        with self._state_lock:
            sock = self._socket
            self._socket = None
            self._receive_buffer.clear()

        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()


class VisionMasterTesterApp:
    BACKGROUND = "#f3f6fb"
    CARD = "#ffffff"
    BORDER = "#dbe3ee"
    TEXT = "#172033"
    MUTED = "#64748b"
    ACCENT = "#2563eb"

    STATE_APPEARANCE = {
        ConnectionState.DISCONNECTED: ("●  未连接", "#dc2626"),
        ConnectionState.CONNECTING: ("●  连接中…", "#d97706"),
        ConnectionState.CONNECTED: ("●  已连接", "#16a34a"),
        ConnectionState.WAITING: ("●  等待响应…", "#2563eb"),
        ConnectionState.CAPTURING: ("●  等待任务卡图片…", "#7c3aed"),
    }

    LOG_TAGS = {
        "连接": "connection",
        "发送": "send",
        "接收": "receive",
        "拍照": "capture",
        "警告": "warning",
        "错误": "error",
    }

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.client = VmTcpClient()
        self.events: queue.Queue[dict[str, object]] = queue.Queue()
        self.state = ConnectionState.DISCONNECTED
        self._session_id = 0
        self._closing = False

        self.host_var = tk.StringVar(value="172.20.10.7")
        self.port_var = tk.StringVar(value="8000")
        self.timeout_var = tk.StringVar(value="5.0")
        self.command_var = tk.StringVar(value="B_RED")
        self.raw_response_var = tk.StringVar(value="等待接收 VisionMaster 返回数据")
        self.result_status_var = tk.StringVar(value="—")
        self.result_command_var = tk.StringVar(value="—")
        self.result_x_var = tk.StringVar(value="—")
        self.result_y_var = tk.StringVar(value="—")
        self.capture_dir_var = tk.StringVar(value=str(DEFAULT_CAPTURE_DIR))
        self.capture_status_var = tk.StringVar(value="尚未拍照")
        self.capture_file_var = tk.StringVar(value="—")

        self.endpoint_entries: list[ttk.Entry] = []
        self.preset_buttons: list[tk.Button] = []
        self.capture_buttons: list[ttk.Button] = []

        self._configure_window()
        self._configure_styles()
        self._build_ui()
        self._set_state(ConnectionState.DISCONNECTED)
        self._log("连接", "联调工具已启动，请确认 VisionMaster TCP 服务端配置")
        self.root.after(50, self._poll_events)

    def _configure_window(self) -> None:
        self.root.title("VisionMaster TCP 联调工具")
        self.root.geometry("1180x960")
        self.root.minsize(1020, 800)
        self.root.configure(background=self.BACKGROUND)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        style.configure("App.TFrame", background=self.BACKGROUND)
        style.configure("Card.TFrame", background=self.CARD)
        style.configure(
            "Title.TLabel",
            background=self.BACKGROUND,
            foreground=self.TEXT,
            font=("Microsoft YaHei UI", 20, "bold"),
        )
        style.configure(
            "Subtitle.TLabel",
            background=self.BACKGROUND,
            foreground=self.MUTED,
            font=("Microsoft YaHei UI", 9),
        )
        style.configure(
            "CardTitle.TLabel",
            background=self.CARD,
            foreground=self.TEXT,
            font=("Microsoft YaHei UI", 11, "bold"),
        )
        style.configure(
            "Field.TLabel",
            background=self.CARD,
            foreground=self.MUTED,
            font=("Microsoft YaHei UI", 9),
        )
        style.configure(
            "Value.TLabel",
            background=self.CARD,
            foreground=self.TEXT,
            font=("Consolas", 11, "bold"),
        )
        style.configure(
            "Accent.TButton",
            background=self.ACCENT,
            foreground="#ffffff",
            padding=(14, 8),
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        style.map(
            "Accent.TButton",
            background=[("active", "#1d4ed8"), ("disabled", "#a8b8d5")],
            foreground=[("disabled", "#eef2f8")],
        )
        style.configure(
            "Secondary.TButton",
            padding=(12, 8),
            font=("Microsoft YaHei UI", 9),
        )
        style.configure("TEntry", padding=7, font=("Consolas", 10))

    def _card(self, parent: tk.Misc) -> tk.Frame:
        return tk.Frame(
            parent,
            background=self.CARD,
            highlightbackground=self.BORDER,
            highlightthickness=1,
            bd=0,
        )

    def _build_ui(self) -> None:
        main = ttk.Frame(self.root, style="App.TFrame", padding=20)
        main.grid(row=0, column=0, sticky="nsew")
        main.columnconfigure(0, weight=1)
        main.rowconfigure(3, weight=1)

        self._build_header(main)
        self._build_connection_card(main)

        middle = ttk.Frame(main, style="App.TFrame")
        middle.grid(row=2, column=0, sticky="nsew", pady=(14, 14))
        middle.columnconfigure(0, weight=1, uniform="middle")
        middle.columnconfigure(1, weight=1, uniform="middle")
        middle.rowconfigure(0, weight=1)
        self._build_preset_card(middle)
        self._build_interaction_card(middle)

        self._build_log_card(main)

    def _build_header(self, parent: ttk.Frame) -> None:
        header = ttk.Frame(parent, style="App.TFrame")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        header.columnconfigure(0, weight=1)

        ttk.Label(
            header,
            text="VisionMaster TCP 联调工具",
            style="Title.TLabel",
        ).grid(row=0, column=0, sticky="w")
        ttk.Label(
            header,
            text="Windows 总控端 · 识别指令等待响应 · CAPTURE 只发送并监控本地图片",
            style="Subtitle.TLabel",
        ).grid(row=1, column=0, sticky="w", pady=(4, 0))

        self.status_label = tk.Label(
            header,
            bg=self.BACKGROUND,
            fg="#dc2626",
            font=("Microsoft YaHei UI", 11, "bold"),
            padx=8,
        )
        self.status_label.grid(row=0, column=1, rowspan=2, sticky="e")

    def _build_connection_card(self, parent: ttk.Frame) -> None:
        card = self._card(parent)
        card.grid(row=1, column=0, sticky="ew")
        card.columnconfigure(1, weight=1)
        card.columnconfigure(3, weight=0)
        card.columnconfigure(5, weight=0)

        ttk.Label(card, text="连接设置", style="CardTitle.TLabel").grid(
            row=0,
            column=0,
            columnspan=8,
            sticky="w",
            padx=16,
            pady=(14, 8),
        )

        ttk.Label(card, text="IP / 主机", style="Field.TLabel").grid(
            row=1, column=0, sticky="w", padx=(16, 7), pady=(0, 14)
        )
        host_entry = ttk.Entry(card, textvariable=self.host_var, width=25)
        host_entry.grid(row=1, column=1, sticky="ew", pady=(0, 14))

        ttk.Label(card, text="端口", style="Field.TLabel").grid(
            row=1, column=2, sticky="w", padx=(16, 7), pady=(0, 14)
        )
        port_entry = ttk.Entry(card, textvariable=self.port_var, width=9)
        port_entry.grid(row=1, column=3, sticky="w", pady=(0, 14))

        ttk.Label(card, text="超时(s)", style="Field.TLabel").grid(
            row=1, column=4, sticky="w", padx=(16, 7), pady=(0, 14)
        )
        timeout_entry = ttk.Entry(card, textvariable=self.timeout_var, width=8)
        timeout_entry.grid(row=1, column=5, sticky="w", pady=(0, 14))

        self.connect_button = ttk.Button(
            card,
            text="连接",
            style="Accent.TButton",
            command=self.start_connect,
        )
        self.connect_button.grid(row=1, column=6, padx=(18, 8), pady=(0, 14))
        self.disconnect_button = ttk.Button(
            card,
            text="断开",
            style="Secondary.TButton",
            command=self.disconnect,
        )
        self.disconnect_button.grid(row=1, column=7, padx=(0, 16), pady=(0, 14))
        self.endpoint_entries = [host_entry, port_entry, timeout_entry]

    def _build_preset_card(self, parent: ttk.Frame) -> None:
        card = self._card(parent)
        card.grid(row=0, column=0, sticky="nsew", padx=(0, 7))
        for column in range(3):
            card.columnconfigure(column, weight=1)

        ttk.Label(card, text="快捷识别指令", style="CardTitle.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w", padx=16, pady=(14, 2)
        )
        ttk.Label(
            card,
            text="前两行：物料方块    后两行：托盘",
            style="Field.TLabel",
        ).grid(row=1, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 10))

        for index, item in enumerate(PRESET_COMMANDS):
            row = 2 + index // 3
            column = index % 3
            button = tk.Button(
                card,
                text=f"{item.label}\n{item.command}",
                command=lambda command=item.command: self.send_command(command),
                bg=item.color,
                fg=item.text_color,
                activebackground=item.color,
                activeforeground=item.text_color,
                disabledforeground="#d7dce5",
                relief="flat",
                bd=0,
                cursor="hand2",
                font=("Microsoft YaHei UI", 9, "bold"),
                padx=8,
                pady=7,
            )
            button.grid(
                row=row,
                column=column,
                sticky="ew",
                padx=(16 if column == 0 else 5, 16 if column == 2 else 5),
                pady=5,
            )
            self.preset_buttons.append(button)

        ttk.Label(
            card,
            text="程序自动在指令末尾添加真实的 \\r\\n",
            style="Field.TLabel",
        ).grid(row=6, column=0, columnspan=3, sticky="w", padx=16, pady=(8, 14))

    def _build_interaction_card(self, parent: ttk.Frame) -> None:
        card = self._card(parent)
        card.grid(row=0, column=1, sticky="nsew", padx=(7, 0))
        card.columnconfigure(0, weight=1)

        ttk.Label(card, text="请求与返回", style="CardTitle.TLabel").grid(
            row=0, column=0, sticky="w", padx=16, pady=(14, 8)
        )

        command_row = ttk.Frame(card, style="Card.TFrame")
        command_row.grid(row=1, column=0, sticky="ew", padx=16)
        command_row.columnconfigure(0, weight=1)
        self.command_entry = ttk.Entry(command_row, textvariable=self.command_var)
        self.command_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.command_entry.bind("<Return>", lambda _event: self.send_command())
        self.send_button = ttk.Button(
            command_row,
            text="发送指令",
            style="Accent.TButton",
            command=self.send_command,
        )
        self.send_button.grid(row=0, column=1)

        ttk.Label(card, text="原始响应", style="Field.TLabel").grid(
            row=2, column=0, sticky="w", padx=16, pady=(14, 4)
        )
        raw_entry = ttk.Entry(
            card,
            textvariable=self.raw_response_var,
            state="readonly",
        )
        raw_entry.grid(row=3, column=0, sticky="ew", padx=16)

        results = ttk.Frame(card, style="Card.TFrame")
        results.grid(row=4, column=0, sticky="ew", padx=16, pady=(16, 14))
        for column in range(4):
            results.columnconfigure(column, weight=1)

        result_items = (
            ("状态", self.result_status_var),
            ("命令", self.result_command_var),
            ("X", self.result_x_var),
            ("Y", self.result_y_var),
        )
        for column, (label, variable) in enumerate(result_items):
            ttk.Label(results, text=label, style="Field.TLabel").grid(
                row=0, column=column, sticky="w"
            )
            ttk.Label(results, textvariable=variable, style="Value.TLabel").grid(
                row=1, column=column, sticky="w", pady=(5, 0)
            )

        ttk.Separator(card, orient="horizontal").grid(
            row=5, column=0, sticky="ew", padx=16, pady=(2, 12)
        )
        ttk.Label(card, text="任务卡拍照", style="CardTitle.TLabel").grid(
            row=6, column=0, sticky="w", padx=16, pady=(0, 6)
        )
        ttk.Label(
            card,
            text="发送 CAPTURE 后不读取 TCP；转而等待保存目录中出现新 JPG/JPEG",
            style="Field.TLabel",
        ).grid(row=7, column=0, sticky="w", padx=16, pady=(0, 8))

        capture_path_row = ttk.Frame(card, style="Card.TFrame")
        capture_path_row.grid(row=8, column=0, sticky="ew", padx=16)
        capture_path_row.columnconfigure(0, weight=1)
        self.capture_dir_entry = ttk.Entry(
            capture_path_row,
            textvariable=self.capture_dir_var,
        )
        self.capture_dir_entry.grid(row=0, column=0, sticky="ew", padx=(0, 7))
        choose_button = ttk.Button(
            capture_path_row,
            text="选择目录",
            style="Secondary.TButton",
            command=self.choose_capture_directory,
        )
        choose_button.grid(row=0, column=1, padx=(0, 7))
        open_button = ttk.Button(
            capture_path_row,
            text="打开",
            style="Secondary.TButton",
            command=self.open_capture_directory,
        )
        open_button.grid(row=0, column=2)

        capture_action_row = ttk.Frame(card, style="Card.TFrame")
        capture_action_row.grid(row=9, column=0, sticky="ew", padx=16, pady=(10, 6))
        capture_action_row.columnconfigure(1, weight=1)
        self.capture_button = ttk.Button(
            capture_action_row,
            text="拍摄任务卡（CAPTURE）",
            style="Accent.TButton",
            command=self.start_capture,
        )
        self.capture_button.grid(row=0, column=0, padx=(0, 12))
        ttk.Label(
            capture_action_row,
            textvariable=self.capture_status_var,
            style="Field.TLabel",
        ).grid(row=0, column=1, sticky="w")

        ttk.Label(card, text="最新图片", style="Field.TLabel").grid(
            row=10, column=0, sticky="w", padx=16, pady=(4, 3)
        )
        ttk.Entry(
            card,
            textvariable=self.capture_file_var,
            state="readonly",
        ).grid(row=11, column=0, sticky="ew", padx=16, pady=(0, 14))
        self.capture_buttons = [self.capture_button]

    def _build_log_card(self, parent: ttk.Frame) -> None:
        card = self._card(parent)
        card.grid(row=3, column=0, sticky="nsew")
        card.columnconfigure(0, weight=1)
        card.rowconfigure(1, weight=1)

        toolbar = ttk.Frame(card, style="Card.TFrame")
        toolbar.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 8))
        toolbar.columnconfigure(0, weight=1)
        ttk.Label(toolbar, text="状态日志", style="CardTitle.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Button(
            toolbar,
            text="清空",
            style="Secondary.TButton",
            command=self.clear_log,
        ).grid(row=0, column=1, padx=(0, 8))
        ttk.Button(
            toolbar,
            text="保存日志",
            style="Secondary.TButton",
            command=self.save_log,
        ).grid(row=0, column=2)

        self.log_text = ScrolledText(
            card,
            height=11,
            wrap="word",
            bg="#0f172a",
            fg="#dbeafe",
            insertbackground="#ffffff",
            relief="flat",
            bd=0,
            padx=12,
            pady=10,
            font=("Consolas", 10),
            state="disabled",
        )
        self.log_text.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
        self.log_text.tag_configure("connection", foreground="#93c5fd")
        self.log_text.tag_configure("send", foreground="#fbbf24")
        self.log_text.tag_configure("receive", foreground="#86efac")
        self.log_text.tag_configure("capture", foreground="#c4b5fd")
        self.log_text.tag_configure("warning", foreground="#fdba74")
        self.log_text.tag_configure("error", foreground="#fca5a5")

    def _set_state(self, state: ConnectionState) -> None:
        self.state = state
        status_text, status_color = self.STATE_APPEARANCE[state]
        self.status_label.configure(text=status_text, fg=status_color)

        endpoint_state = "normal" if state is ConnectionState.DISCONNECTED else "disabled"
        for entry in self.endpoint_entries:
            entry.configure(state=endpoint_state)

        self.connect_button.configure(
            state="normal" if state is ConnectionState.DISCONNECTED else "disabled"
        )
        self.disconnect_button.configure(
            state="normal"
            if state
            in (
                ConnectionState.CONNECTED,
                ConnectionState.WAITING,
                ConnectionState.CAPTURING,
            )
            else "disabled"
        )
        send_state = "normal" if state is ConnectionState.CONNECTED else "disabled"
        self.send_button.configure(state=send_state)
        for button in self.preset_buttons:
            button.configure(state=send_state)
        for button in self.capture_buttons:
            button.configure(state=send_state)

    def start_connect(self) -> None:
        if self.state is not ConnectionState.DISCONNECTED:
            return
        host = self.host_var.get().strip()
        try:
            if not host:
                raise ValueError("IP或主机名不能为空")
            host.encode("ascii")
            port = parse_port(self.port_var.get())
            timeout = parse_timeout(self.timeout_var.get())
        except (ValueError, UnicodeEncodeError) as exc:
            self._log("错误", f"连接参数无效：{exc}")
            messagebox.showwarning("连接参数无效", str(exc), parent=self.root)
            return

        self._session_id += 1
        session = self._session_id
        self._set_state(ConnectionState.CONNECTING)
        self._log("连接", f"正在连接 {host}:{port}，超时 {timeout:g} 秒")
        threading.Thread(
            target=self._connect_worker,
            args=(session, host, port, timeout),
            daemon=True,
        ).start()

    def _connect_worker(
        self,
        session: int,
        host: str,
        port: int,
        timeout: float,
    ) -> None:
        try:
            self.client.connect(host, port, timeout)
        except Exception as exc:
            self.events.put(
                {"type": "connect_error", "session": session, "message": str(exc)}
            )
        else:
            self.events.put(
                {
                    "type": "connected",
                    "session": session,
                    "host": host,
                    "port": port,
                }
            )

    def disconnect(self) -> None:
        if self.state is ConnectionState.DISCONNECTED:
            return
        self._session_id += 1
        self.client.disconnect()
        self._set_state(ConnectionState.DISCONNECTED)
        self._log("连接", "连接已由用户断开")

    def send_command(self, command: str | None = None) -> None:
        if self.state is not ConnectionState.CONNECTED:
            self._log("警告", "尚未连接，无法发送指令")
            return

        try:
            normalized = validate_command(command or self.command_var.get())
        except ProtocolError as exc:
            self._log("错误", str(exc))
            messagebox.showwarning("指令无效", str(exc), parent=self.root)
            return

        self.command_var.set(normalized)
        if normalized == CAPTURE_COMMAND:
            self.start_capture()
            return

        self._set_state(ConnectionState.WAITING)
        self._log("发送", f"{normalized}  [自动追加 0D 0A]")
        session = self._session_id
        threading.Thread(
            target=self._request_worker,
            args=(session, normalized),
            daemon=True,
        ).start()

    def choose_capture_directory(self) -> None:
        initial = self.capture_dir_var.get().strip() or str(DEFAULT_CAPTURE_DIR)
        path = filedialog.askdirectory(
            parent=self.root,
            title="选择 VisionMaster 任务卡图片保存目录",
            initialdir=initial,
            mustexist=False,
        )
        if path:
            self.capture_dir_var.set(path)

    def open_capture_directory(self) -> None:
        raw_path = self.capture_dir_var.get().strip()
        if not raw_path:
            messagebox.showwarning(
                "目录无效",
                "任务卡图片保存目录不能为空",
                parent=self.root,
            )
            return
        directory = Path(raw_path)
        try:
            directory.mkdir(parents=True, exist_ok=True)
            os.startfile(directory)
        except OSError as exc:
            self._log("错误", f"无法打开任务卡图片目录：{exc}")
            messagebox.showerror("打开目录失败", str(exc), parent=self.root)

    def start_capture(self) -> None:
        if self.state is not ConnectionState.CONNECTED:
            self._log("警告", "尚未连接，无法发送 CAPTURE")
            return

        raw_path = self.capture_dir_var.get().strip()
        try:
            if not raw_path:
                raise ValueError("任务卡图片保存目录不能为空")
            timeout = parse_timeout(self.timeout_var.get())
            directory = Path(raw_path)
            directory.mkdir(parents=True, exist_ok=True)
            baseline = snapshot_jpeg_files(directory)
        except (ValueError, OSError) as exc:
            self._log("错误", f"任务卡拍照参数无效：{exc}")
            messagebox.showwarning("拍照参数无效", str(exc), parent=self.root)
            return

        self.command_var.set(CAPTURE_COMMAND)
        self.capture_status_var.set("正在等待新图片…")
        self.capture_file_var.set("—")
        self._set_state(ConnectionState.CAPTURING)
        self._log("拍照", "CAPTURE  [自动追加 0D 0A，不等待 TCP 响应]")
        self._log("拍照", f"监控目录：{directory}；超时：{timeout:g} 秒")
        session = self._session_id
        threading.Thread(
            target=self._capture_worker,
            args=(session, directory, baseline, timeout),
            daemon=True,
        ).start()

    def _capture_worker(
        self,
        session: int,
        directory: Path,
        baseline: dict[Path, FileStamp],
        timeout: float,
    ) -> None:
        try:
            self.client.send_only(CAPTURE_COMMAND)
        except Exception as exc:
            self.events.put(
                {
                    "type": "capture_send_error",
                    "session": session,
                    "message": str(exc),
                }
            )
            return

        try:
            captured = wait_for_new_capture(directory, baseline, timeout)
        except OSError as exc:
            self.events.put(
                {
                    "type": "capture_monitor_error",
                    "session": session,
                    "message": str(exc),
                }
            )
        else:
            if captured is None:
                self.events.put({"type": "capture_timeout", "session": session})
            else:
                self.events.put(
                    {
                        "type": "capture_success",
                        "session": session,
                        "path": str(captured.resolve()),
                    }
                )

    def _request_worker(self, session: int, command: str) -> None:
        try:
            raw = self.client.request(command)
        except Exception as exc:
            self.events.put(
                {
                    "type": "request_error",
                    "session": session,
                    "command": command,
                    "message": str(exc),
                }
            )
        else:
            self.events.put(
                {
                    "type": "response",
                    "session": session,
                    "command": command,
                    "raw": raw,
                }
            )

    def _poll_events(self) -> None:
        if self._closing:
            return
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            event_session = event.get("session")
            if event_session is not None and event_session != self._session_id:
                continue
            self._handle_event(event)
        self.root.after(50, self._poll_events)

    def _handle_event(self, event: dict[str, object]) -> None:
        event_type = event["type"]
        if event_type == "connected":
            self._set_state(ConnectionState.CONNECTED)
            self._log("连接", f"已连接 {event['host']}:{event['port']}")
        elif event_type == "connect_error":
            self.client.disconnect()
            self._set_state(ConnectionState.DISCONNECTED)
            self._log("错误", f"连接失败：{event['message']}")
        elif event_type == "response":
            self._handle_response(str(event["command"]), str(event["raw"]))
        elif event_type == "request_error":
            self.client.disconnect()
            self._set_state(ConnectionState.DISCONNECTED)
            self._log(
                "错误",
                f"指令 {event['command']} 通信失败：{event['message']}，连接已关闭",
            )
        elif event_type == "capture_success":
            path = str(event["path"])
            self.capture_status_var.set("拍照成功")
            self.capture_file_var.set(path)
            self._log("拍照", f"已检测到新图片：{path}")
            self._restore_connected_state()
        elif event_type == "capture_timeout":
            self.capture_status_var.set("等待图片超时（TCP 连接保留）")
            self._log(
                "警告",
                "CAPTURE 已发送，但超时前未检测到稳定的新 JPG/JPEG；TCP 连接未关闭",
            )
            self._restore_connected_state()
        elif event_type == "capture_monitor_error":
            self.capture_status_var.set("监控目录失败")
            self._log("错误", f"监控任务卡图片目录失败：{event['message']}")
            self._restore_connected_state()
        elif event_type == "capture_send_error":
            self.client.disconnect()
            self.capture_status_var.set("CAPTURE 发送失败")
            self._set_state(ConnectionState.DISCONNECTED)
            self._log(
                "错误",
                f"CAPTURE 发送失败：{event['message']}，连接已关闭",
            )

    def _restore_connected_state(self) -> None:
        if self.client.connected:
            self._set_state(ConnectionState.CONNECTED)
        else:
            self._set_state(ConnectionState.DISCONNECTED)

    def _handle_response(self, command: str, raw: str) -> None:
        self.raw_response_var.set(raw)
        self._log("接收", raw)
        try:
            parsed = parse_response(raw, expected_command=command)
        except ProtocolError as exc:
            self._clear_parsed_result()
            self._log("警告", f"响应解析失败：{exc}；原始数据已保留")
        else:
            self.result_status_var.set(parsed.status)
            self.result_command_var.set(parsed.command)
            self.result_x_var.set(f"{parsed.x:g}")
            self.result_y_var.set(f"{parsed.y:g}")
            for warning in parsed.warnings:
                self._log("警告", warning)

        if self.client.connected:
            self._set_state(ConnectionState.CONNECTED)
        else:
            self._set_state(ConnectionState.DISCONNECTED)

    def _clear_parsed_result(self) -> None:
        self.result_status_var.set("—")
        self.result_command_var.set("—")
        self.result_x_var.set("—")
        self.result_y_var.set("—")

    def _log(self, kind: str, message: str) -> None:
        tag = self.LOG_TAGS.get(kind, "connection")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", format_log_line(kind, message), tag)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def save_log(self) -> None:
        path = filedialog.asksaveasfilename(
            parent=self.root,
            title="保存 VisionMaster 联调日志",
            defaultextension=".txt",
            filetypes=(("文本文件", "*.txt"), ("所有文件", "*.*")),
            initialfile=f"vm_tcp_log_{datetime.now():%Y%m%d_%H%M%S}.txt",
        )
        if not path:
            return
        content = self.log_text.get("1.0", "end-1c")
        try:
            with open(path, "w", encoding="utf-8") as file:
                file.write(content)
        except OSError as exc:
            self._log("错误", f"日志保存失败：{exc}")
            messagebox.showerror("保存失败", str(exc), parent=self.root)
        else:
            self._log("连接", f"日志已保存到 {path}")

    def on_close(self) -> None:
        self._closing = True
        self._session_id += 1
        self.client.disconnect()
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    app = VisionMasterTesterApp(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
