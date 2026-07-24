import socket
import threading
import unittest
from contextlib import contextmanager

from vm_smoke_server import (
    BLOCK_POSES,
    TRAY_POSES,
    MoveSpecError,
    Pose,
    Scene,
    VmSmokeServer,
    build_argument_parser,
    create_scene_from_args,
    format_error,
    format_response,
    parse_moves,
)


@contextmanager
def running_server(scene):
    server = VmSmokeServer(("127.0.0.1", 0), scene)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def exchange_lines(address, requests):
    with socket.create_connection(address, timeout=2) as client:
        client.settimeout(2)
        stream = client.makefile("rwb")
        try:
            for request in requests:
                stream.write(request)
            stream.flush()
            return [stream.readline() for _ in requests]
        finally:
            stream.close()


class ProtocolTests(unittest.TestCase):
    def test_format_response_contains_color_points_and_crlf(self):
        response = format_response(
            "RED",
            (
                Pose(-15.530, -51.353, -0.348),
                Pose(-47.437, -232.965, -9.174),
            ),
        )

        self.assertEqual(
            response,
            b"BRANCH;2;RED;(-47.437;-232.965;-9.174)"
            b"(-15.530;-51.353;-0.348);\r\n",
        )

    def test_format_zero_result_response(self):
        self.assertEqual(format_response("BLUE", ()), b"BRANCH;0;BLUE;\r\n")

    def test_format_error_preserves_normalized_command(self):
        self.assertEqual(format_error(" nope "), b"ERROR;0;NOPE;\r\n")


class MoveParsingTests(unittest.TestCase):
    def test_parse_valid_moves(self):
        self.assertEqual(
            parse_moves(("YELLOW:RED", "PURPLE:PURPLE")),
            {"YELLOW": "RED", "PURPLE": "PURPLE"},
        )

    def test_rejects_unknown_color(self):
        with self.assertRaisesRegex(MoveSpecError, "未知物块颜色"):
            parse_moves(("PINK:RED",))

    def test_rejects_duplicate_block(self):
        with self.assertRaisesRegex(MoveSpecError, "重复指定物块"):
            parse_moves(("RED:YELLOW", "RED:BLUE"))

    def test_rejects_duplicate_destination_tray(self):
        with self.assertRaisesRegex(MoveSpecError, "托盘被重复占用"):
            parse_moves(("RED:YELLOW", "BLUE:YELLOW"))

    def test_rejects_malformed_move(self):
        with self.assertRaisesRegex(MoveSpecError, "格式"):
            parse_moves(("RED-YELLOW",))


class SceneTests(unittest.TestCase):
    def test_initial_scene_has_one_result_in_each_region(self):
        scene = Scene({})

        self.assertEqual(scene.tray_results("RED"), (TRAY_POSES["RED"],))
        self.assertEqual(scene.block_results("RED"), (BLOCK_POSES["RED"],))

    def test_red_block_moved_to_free_non_red_tray_creates_two_red_tray_results(self):
        scene = Scene(parse_moves(("RED:YELLOW",)))

        self.assertEqual(len(scene.tray_results("RED")), 2)
        self.assertIn(TRAY_POSES["RED"], scene.tray_results("RED"))
        self.assertEqual(scene.block_results("RED"), ())

    def test_different_color_block_hides_destination_tray(self):
        scene = Scene(parse_moves(("YELLOW:RED",)))

        self.assertEqual(scene.tray_results("RED"), ())
        self.assertEqual(scene.block_results("YELLOW"), ())

    def test_same_color_move_overlaps_as_one_result(self):
        scene = Scene(parse_moves(("PURPLE:PURPLE",)))

        results = scene.tray_results("PURPLE")
        self.assertEqual(len(results), 1)
        self.assertEqual(
            (results[0].x, results[0].y),
            (TRAY_POSES["PURPLE"].x, TRAY_POSES["PURPLE"].y),
        )
        self.assertEqual(scene.block_results("PURPLE"), ())

    def test_results_are_sorted_by_x_then_y(self):
        scene = Scene(parse_moves(("RED:YELLOW",)))

        results = scene.tray_results("RED")
        self.assertEqual(results, tuple(sorted(results, key=lambda pose: (pose.x, pose.y))))


class VmSmokeServerTests(unittest.TestCase):
    def test_connection_alternates_tray_then_block(self):
        with running_server(Scene({})) as address:
            responses = exchange_lines(address, (b"RED\r\n", b"RED\r\n"))

        self.assertIn(TRAY_POSES["RED"].as_fragment().encode("ascii"), responses[0])
        self.assertIn(BLOCK_POSES["RED"].as_fragment().encode("ascii"), responses[1])

    def test_invalid_command_does_not_advance_phase(self):
        with running_server(Scene({})) as address:
            responses = exchange_lines(address, (b"NOPE\r\n", b"RED\r\n"))

        self.assertEqual(responses[0], b"ERROR;0;NOPE;\r\n")
        self.assertIn(TRAY_POSES["RED"].as_fragment().encode("ascii"), responses[1])

    def test_reconnection_resets_first_request_to_tray(self):
        with running_server(Scene({})) as address:
            first = exchange_lines(address, (b"RED\r\n",))[0]
            second = exchange_lines(address, (b"RED\r\n",))[0]

        tray_fragment = TRAY_POSES["RED"].as_fragment().encode("ascii")
        self.assertIn(tray_fragment, first)
        self.assertIn(tray_fragment, second)

    def test_lowercase_and_outer_spaces_are_normalized(self):
        with running_server(Scene({})) as address:
            response = exchange_lines(address, (b"  red  \r\n",))[0]

        self.assertTrue(response.startswith(b"BRANCH;1;RED;"))

    def test_multiple_clients_have_independent_phases(self):
        with running_server(Scene({})) as address:
            with socket.create_connection(address, timeout=2) as client_a:
                stream_a = client_a.makefile("rwb")
                stream_a.write(b"RED\r\n")
                stream_a.flush()
                first_a = stream_a.readline()

                first_b = exchange_lines(address, (b"RED\r\n",))[0]

                stream_a.write(b"RED\r\n")
                stream_a.flush()
                second_a = stream_a.readline()
                stream_a.close()

        tray_fragment = TRAY_POSES["RED"].as_fragment().encode("ascii")
        block_fragment = BLOCK_POSES["RED"].as_fragment().encode("ascii")
        self.assertIn(tray_fragment, first_a)
        self.assertIn(tray_fragment, first_b)
        self.assertIn(block_fragment, second_a)


class CliTests(unittest.TestCase):
    def test_initial_mode_builds_initial_scene(self):
        parser = build_argument_parser()
        args = parser.parse_args(("initial",))

        self.assertEqual(create_scene_from_args(args).moves, {})

    def test_moved_mode_builds_requested_scene(self):
        parser = build_argument_parser()
        args = parser.parse_args(("moved", "YELLOW:RED", "PURPLE:PURPLE"))

        self.assertEqual(
            create_scene_from_args(args).moves,
            {"YELLOW": "RED", "PURPLE": "PURPLE"},
        )

    def test_host_and_port_can_precede_mode(self):
        parser = build_argument_parser()
        args = parser.parse_args(("--host", "127.0.0.1", "--port", "18000", "initial"))

        self.assertEqual(args.host, "127.0.0.1")
        self.assertEqual(args.port, 18000)


if __name__ == "__main__":
    unittest.main()
