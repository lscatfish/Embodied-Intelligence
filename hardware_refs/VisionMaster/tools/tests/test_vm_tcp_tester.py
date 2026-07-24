import socketserver
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from vm_tcp_tester import (
    CAPTURE_COMMAND,
    DEFAULT_CAPTURE_DIR,
    ConnectionState,
    FileStamp,
    PRESET_COMMANDS,
    ProtocolError,
    VisionMasterTesterApp,
    VmTcpClient,
    encode_request,
    format_log_line,
    main,
    parse_port,
    parse_response,
    parse_timeout,
    select_stable_new_image,
    snapshot_jpeg_files,
    validate_command,
    wait_for_new_capture,
)


class MockHandler(socketserver.StreamRequestHandler):
    def handle(self):
        while True:
            try:
                line = self.rfile.readline()
            except OSError:
                return
            if not line:
                return
            self.server.received.append(line)
            if self.server.delay:
                time.sleep(self.server.delay)
            if self.server.response is None:
                return
            try:
                self.wfile.write(self.server.response)
                self.wfile.flush()
            except OSError:
                return
            if self.server.close_after_response:
                return


class MockVmServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        response=b"BRANCH;B_RED;1.25;2.5;\r\n",
        delay=0.0,
        close_after_response=False,
    ):
        super().__init__(("127.0.0.1", 0), MockHandler)
        self.response = response
        self.delay = delay
        self.close_after_response = close_after_response
        self.received = []


@contextmanager
def running_server(
    response=b"BRANCH;B_RED;1.25;2.5;\r\n",
    delay=0.0,
    close_after_response=False,
):
    server = MockVmServer(response, delay, close_after_response)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=1.0)


class ProtocolTests(unittest.TestCase):
    def test_encode_request_adds_crlf(self):
        self.assertEqual(encode_request("B_RED"), b"B_RED\r\n")

    def test_validate_command_strips_outer_spaces(self):
        self.assertEqual(validate_command("  T_BLUE  "), "T_BLUE")

    def test_validate_command_rejects_empty_command(self):
        with self.assertRaisesRegex(ProtocolError, "不能为空"):
            validate_command("   ")

    def test_validate_command_rejects_non_ascii_command(self):
        with self.assertRaisesRegex(ProtocolError, "ASCII"):
            validate_command("红色")

    def test_validate_command_rejects_embedded_newline(self):
        with self.assertRaisesRegex(ProtocolError, "换行符"):
            validate_command("B_RED\nT_BLUE")

    def test_parse_standard_response(self):
        parsed = parse_response("BRANCH;B_RED;40.156;10.392;", "B_RED")

        self.assertEqual(parsed.status, "BRANCH")
        self.assertEqual(parsed.command, "B_RED")
        self.assertAlmostEqual(parsed.x, 40.156)
        self.assertAlmostEqual(parsed.y, 10.392)
        self.assertEqual(parsed.raw, "BRANCH;B_RED;40.156;10.392;")
        self.assertEqual(parsed.warnings, ())

    def test_parse_accepts_response_without_trailing_semicolon(self):
        parsed = parse_response("BRANCH;T_GREEN;1;2", "T_GREEN")

        self.assertEqual((parsed.x, parsed.y), (1.0, 2.0))

    def test_parse_rejects_insufficient_fields(self):
        with self.assertRaisesRegex(ProtocolError, "字段不足"):
            parse_response("BRANCH;B_RED;1")

    def test_parse_rejects_nonnumeric_coordinates(self):
        with self.assertRaisesRegex(ProtocolError, "有效数字"):
            parse_response("BRANCH;B_RED;x;y")

    def test_parse_warns_when_command_differs(self):
        parsed = parse_response("BRANCH;T_RED;1;2;", "B_RED")

        self.assertEqual(
            parsed.warnings,
            ("返回命令 T_RED 与请求 B_RED 不一致",),
        )

    def test_parse_warns_about_extra_fields(self):
        parsed = parse_response("BRANCH;B_RED;1;2;EXTRA;", "B_RED")

        self.assertEqual(parsed.warnings, ("响应包含 1 个额外字段",))


class InputValidationTests(unittest.TestCase):
    def test_parse_port_accepts_valid_integer(self):
        self.assertEqual(parse_port(" 8000 "), 8000)

    def test_parse_port_rejects_invalid_values(self):
        for value in ("abc", "0", "-1", "65536"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_port(value)

    def test_parse_timeout_accepts_positive_number(self):
        self.assertEqual(parse_timeout(" 5.0 "), 5.0)

    def test_parse_timeout_rejects_invalid_values(self):
        for value in ("abc", "0", "-1"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_timeout(value)


class VmTcpClientTests(unittest.TestCase):
    def test_send_only_sends_capture_without_reading(self):
        with running_server(response=b"") as server:
            client = VmTcpClient()
            client.connect("127.0.0.1", server.server_address[1], 0.2)

            started = time.monotonic()
            client.send_only("CAPTURE")
            elapsed = time.monotonic() - started

            deadline = time.monotonic() + 1.0
            while not server.received and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertLess(elapsed, 0.15)
            self.assertEqual(server.received, [b"CAPTURE\r\n"])
            self.assertTrue(client.connected)
            client.disconnect()

    def test_request_sends_exact_crlf_and_reads_one_line(self):
        with running_server() as server:
            client = VmTcpClient()
            client.connect("127.0.0.1", server.server_address[1], 1.0)

            response = client.request("B_RED")

            self.assertEqual(response, "BRANCH;B_RED;1.25;2.5;")
            self.assertEqual(server.received, [b"B_RED\r\n"])
            self.assertTrue(client.connected)
            client.disconnect()
            self.assertFalse(client.connected)

    def test_connection_can_process_multiple_requests(self):
        with running_server() as server:
            client = VmTcpClient()
            client.connect("127.0.0.1", server.server_address[1], 1.0)

            client.request("B_RED")
            client.request("T_BLUE")

            self.assertEqual(server.received, [b"B_RED\r\n", b"T_BLUE\r\n"])
            client.disconnect()

    def test_request_rejects_disconnected_client(self):
        with self.assertRaisesRegex(ConnectionError, "尚未连接"):
            VmTcpClient().request("B_RED")

    def test_timeout_disconnects_client(self):
        with running_server(delay=0.3) as server:
            client = VmTcpClient()
            client.connect("127.0.0.1", server.server_address[1], 0.05)

            with self.assertRaises(TimeoutError):
                client.request("B_RED")

            self.assertFalse(client.connected)

    def test_remote_close_disconnects_client(self):
        with running_server(response=None) as server:
            client = VmTcpClient()
            client.connect("127.0.0.1", server.server_address[1], 1.0)

            with self.assertRaisesRegex(ConnectionError, "关闭连接"):
                client.request("B_RED")

            self.assertFalse(client.connected)

    def test_response_must_end_with_newline(self):
        with running_server(
            response=b"BRANCH;B_RED;1;2;",
            close_after_response=True,
        ) as server:
            client = VmTcpClient()
            client.connect("127.0.0.1", server.server_address[1], 1.0)

            with self.assertRaisesRegex(ProtocolError, "换行结束符"):
                client.request("B_RED")

            self.assertFalse(client.connected)

    def test_response_must_be_ascii(self):
        with running_server(response="错误\r\n".encode("utf-8")) as server:
            client = VmTcpClient()
            client.connect("127.0.0.1", server.server_address[1], 1.0)

            with self.assertRaises(UnicodeDecodeError):
                client.request("B_RED")

            self.assertFalse(client.connected)

    def test_response_longer_than_limit_disconnects_client(self):
        oversized = b"A" * VmTcpClient.MAX_RESPONSE_BYTES + b"\r\n"
        with running_server(response=oversized) as server:
            client = VmTcpClient()
            client.connect("127.0.0.1", server.server_address[1], 1.0)

            with self.assertRaisesRegex(ProtocolError, "超过 4096 字节"):
                client.request("B_RED")

            self.assertFalse(client.connected)

    def test_disconnect_interrupts_pending_request(self):
        with running_server(delay=2.0) as server:
            client = VmTcpClient()
            client.connect("127.0.0.1", server.server_address[1], 5.0)
            errors = []
            worker = threading.Thread(
                target=lambda: self._capture_request_error(client, errors),
                daemon=True,
            )
            worker.start()

            deadline = time.monotonic() + 1.0
            while not server.received and time.monotonic() < deadline:
                time.sleep(0.01)
            started = time.monotonic()
            client.disconnect()
            elapsed = time.monotonic() - started
            worker.join(timeout=1.0)

            self.assertLess(elapsed, 0.5)
            self.assertFalse(worker.is_alive())
            self.assertFalse(client.connected)
            self.assertTrue(errors)

    @staticmethod
    def _capture_request_error(client, errors):
        try:
            client.request("B_RED")
        except Exception as exc:  # test records the interruption type
            errors.append(exc)


class CaptureFileTests(unittest.TestCase):
    def test_capture_defaults_are_stable(self):
        self.assertEqual(CAPTURE_COMMAND, "CAPTURE")
        self.assertEqual(DEFAULT_CAPTURE_DIR, Path(r"D:\TaskCardImages"))

    def test_snapshot_only_contains_jpeg_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "old.jpg").write_bytes(b"jpg")
            (root / "upper.JPEG").write_bytes(b"jpeg")
            (root / "ignore.png").write_bytes(b"png")

            snapshot = snapshot_jpeg_files(root)

            self.assertEqual(
                {path.name for path in snapshot},
                {"old.jpg", "upper.JPEG"},
            )

    def test_existing_file_is_not_a_new_capture(self):
        path = Path("old.jpg")
        stamp = FileStamp(size=10, mtime_ns=100)

        self.assertIsNone(
            select_stable_new_image(
                {path: stamp},
                {path: stamp},
                {path: stamp},
            )
        )

    def test_new_file_must_be_nonempty_and_stable(self):
        path = Path("任务卡_1.jpg")
        changing = FileStamp(size=10, mtime_ns=100)
        stable = FileStamp(size=20, mtime_ns=200)

        self.assertIsNone(
            select_stable_new_image(
                {},
                {path: changing},
                {path: stable},
            )
        )
        self.assertEqual(
            select_stable_new_image(
                {},
                {path: stable},
                {path: stable},
            ),
            path,
        )
        self.assertIsNone(
            select_stable_new_image(
                {},
                {path: FileStamp(0, 200)},
                {path: FileStamp(0, 200)},
            )
        )

    def test_wait_for_new_capture_returns_file_after_it_stabilizes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            baseline = snapshot_jpeg_files(root)
            target = root / "任务卡_2.jpg"

            def writer():
                time.sleep(0.03)
                target.write_bytes(b"complete-jpeg")

            thread = threading.Thread(target=writer)
            thread.start()
            result = wait_for_new_capture(
                root,
                baseline,
                timeout=0.5,
                poll_interval=0.02,
            )
            thread.join()

            self.assertEqual(result, target)

    def test_wait_for_new_capture_times_out_without_new_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)

            self.assertIsNone(
                wait_for_new_capture(
                    root,
                    snapshot_jpeg_files(root),
                    timeout=0.05,
                    poll_interval=0.01,
                )
            )


class UiModelTests(unittest.TestCase):
    def test_gui_entry_points_are_available(self):
        self.assertTrue(callable(VisionMasterTesterApp))
        self.assertTrue(callable(main))

    def test_preset_commands_match_protocol_order(self):
        commands = [item.command for item in PRESET_COMMANDS]

        self.assertEqual(
            commands,
            [
                "B_RED",
                "B_ORANGE",
                "B_YELLOW",
                "B_GREEN",
                "B_BLUE",
                "B_PURPLE",
                "T_RED",
                "T_ORANGE",
                "T_YELLOW",
                "T_GREEN",
                "T_BLUE",
                "T_PURPLE",
            ],
        )

    def test_connection_states_have_stable_wire_independent_values(self):
        self.assertEqual(
            [state.value for state in ConnectionState],
            [
                "disconnected",
                "connecting",
                "connected",
                "waiting",
                "capturing",
            ],
        )

    def test_capture_entry_points_are_available(self):
        self.assertTrue(callable(VisionMasterTesterApp.start_capture))
        self.assertTrue(callable(VisionMasterTesterApp._capture_worker))

    def test_format_log_line_contains_time_kind_and_message(self):
        now = datetime(2026, 7, 21, 9, 8, 7)

        line = format_log_line("发送", "B_RED", now)

        self.assertEqual(line, "[09:08:07] [发送] B_RED\n")


if __name__ == "__main__":
    unittest.main()
