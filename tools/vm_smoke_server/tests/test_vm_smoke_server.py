import http.client
import json
import socket
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from main import (
    BLOCK_POSES,
    MAX_CAPTURE_IMAGES,
    TRAY_POSES,
    ControlHTTPServer,
    MoveSpecError,
    Pose,
    Scene,
    VmSmokeServer,
    build_argument_parser,
    capture_image,
    create_scene_from_args,
    format_error,
    format_response,
    parse_moves,
    write_capture_image,
)

JPEG = b"\xff\xd8\xff\xe0fake-jpeg-bytes"


@contextmanager
def running_server(scene, region, **kwargs):
    server = VmSmokeServer(("127.0.0.1", 0), scene, region, **kwargs)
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


def capture_once(address):
    """单连接发一次 CAPTURE 并读回响应。"""
    with socket.create_connection(address, timeout=5) as client:
        client.settimeout(5)
        stream = client.makefile("rwb")
        try:
            stream.write(b"CAPTURE\r\n")
            stream.flush()
            return stream.readline()
        finally:
            stream.close()


@contextmanager
def running_control_server(scene, region, **kwargs):
    """同进程起 VmSmokeServer(TCP) + ControlHTTPServer(HTTP)，端口 0。yield (tcp_addr, http_addr, server)。"""
    server = VmSmokeServer(("127.0.0.1", 0), scene, region, **kwargs)
    tcp_thread = threading.Thread(target=server.serve_forever, daemon=True)
    tcp_thread.start()
    control = ControlHTTPServer(("127.0.0.1", 0), server)
    http_thread = threading.Thread(target=control.serve_forever, daemon=True)
    http_thread.start()
    try:
        yield server.server_address, control.server_address, server
    finally:
        control.shutdown()
        control.server_close()
        server.shutdown()
        server.server_close()
        tcp_thread.join(timeout=2)
        http_thread.join(timeout=2)


def http_request(address, method, path, body=None, headers=None):
    """同步 HTTP 请求，返回 (status, body_bytes)。"""
    conn = http.client.HTTPConnection(address[0], address[1], timeout=5)
    conn.request(method, path, body=body, headers=headers or {})
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, data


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
            b"BRANCH;2;RED;(-47.437;-232.965;-9.174)(-15.530;-51.353;-0.348);\r\n",
        )

    def test_format_zero_result_response(self):
        self.assertEqual(format_response("BLUE", ()), b"BRANCH;0;BLUE;;\r\n")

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
    def test_block_region_returns_block_pose(self):
        with running_server(Scene({}), "block") as address:
            response = exchange_lines(address, (b"RED\r\n",))[0]

        self.assertIn(BLOCK_POSES["RED"].as_fragment().encode("ascii"), response)

    def test_block_region_returns_zero_when_block_moved_away(self):
        scene = Scene(parse_moves(("RED:YELLOW",)))
        with running_server(scene, "block") as address:
            response = exchange_lines(address, (b"RED\r\n",))[0]

        self.assertEqual(response, b"BRANCH;0;RED;;\r\n")

    def test_tray_region_returns_two_when_block_moved_to_other_tray(self):
        scene = Scene(parse_moves(("RED:YELLOW",)))
        with running_server(scene, "tray") as address:
            responses = exchange_lines(address, (b"RED\r\n", b"RED\r\n"))

        self.assertTrue(responses[0].startswith(b"BRANCH;2;RED;"))
        self.assertEqual(responses[0], responses[1])

    def test_invalid_command_returns_error(self):
        with running_server(Scene({}), "tray") as address:
            responses = exchange_lines(address, (b"NOPE\r\n", b"RED\r\n"))

        self.assertEqual(responses[0], b"ERROR;0;NOPE;\r\n")
        self.assertIn(TRAY_POSES["RED"].as_fragment().encode("ascii"), responses[1])

    def test_lowercase_and_outer_spaces_are_normalized(self):
        with running_server(Scene({}), "tray") as address:
            response = exchange_lines(address, (b"  red  \r\n",))[0]

        self.assertTrue(response.startswith(b"BRANCH;1;RED;"))


class CaptureTests(unittest.TestCase):
    def test_capture_image_naming_and_cap(self):
        """按 00_YYYYMMDDhhmmssXXXX.jpeg 命名，超过上限删最旧。"""
        with tempfile.TemporaryDirectory() as tmp:
            image_dir = Path(tmp)
            for i in range(MAX_CAPTURE_IMAGES + 5):
                path = capture_image(image_dir, [], i)
            images = sorted(image_dir.glob("00_*.jpeg"))
            self.assertEqual(len(images), MAX_CAPTURE_IMAGES)
            self.assertTrue(all(p.name.startswith("00_") and p.suffix == ".jpeg" for p in images))
            self.assertEqual(path.parent, image_dir)

    def test_capture_image_uses_pool_photo(self):
        """照片池非空时复制池内真实照片（循环取）。"""
        with tempfile.TemporaryDirectory() as tmp:
            pool_photo = Path(tmp) / "pool_01.jpeg"
            pool_photo.write_bytes(b"\xff\xd8\xffreal-photo")
            image_dir = Path(tmp) / "captures"
            path = capture_image(image_dir, [pool_photo], 0)
            self.assertEqual(path.read_bytes(), pool_photo.read_bytes())

    def test_capture_command_returns_success_and_writes_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            with running_server(Scene({}), "block", image_dir=tmp) as address:
                response = exchange_lines(address, (b"CAPTURE\r\n",))[0]
            self.assertEqual(response, b"SUCCESS;0;CAPTURE;\r\n")
            self.assertEqual(len(list(Path(tmp).glob("00_*.jpeg"))), 1)

    def test_capture_fail_returns_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            with running_server(Scene({}), "block", image_dir=tmp, capture_fail=True) as address:
                response = exchange_lines(address, (b"CAPTURE\r\n",))[0]
            self.assertEqual(response, b"FAILED;0;CAPTURE;\r\n")
            self.assertEqual(list(Path(tmp).glob("00_*.jpeg")), [])


class CaptureRefactorTests(unittest.TestCase):
    def test_write_capture_image_writes_given_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            image_dir = Path(tmp) / "captures"
            payload = b"\xff\xd8\xff\xe0real-photo-bytes"
            path = write_capture_image(image_dir, payload)
            self.assertEqual(path.read_bytes(), payload)

    def test_write_capture_image_enforces_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            image_dir = Path(tmp)
            last = None
            for _ in range(MAX_CAPTURE_IMAGES + 5):
                last = write_capture_image(image_dir, b"\xff\xd8\xff\xd9x")
            images = sorted(image_dir.glob("00_*.jpeg"))
            self.assertEqual(len(images), MAX_CAPTURE_IMAGES)
            self.assertEqual(last.parent, image_dir)

    def test_capture_image_empty_pool_writes_stub(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = capture_image(Path(tmp), [], 0)
            self.assertEqual(path.read_bytes(), b"\xff\xd8\xff\xd9")


class CustomCaptureTests(unittest.TestCase):
    """TCP seam：自定义模式一次性队列、exhausted、capture_fail、scene 循环回归、并发。"""

    def test_custom_capture_sends_each_once_then_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            with running_control_server(Scene({}), "block", image_dir=tmp) as (tcp_addr, _h, server):
                for name in ("a.jpg", "b.jpg", "c.jpg"):
                    server.stage_image(name, JPEG)
                server.commit_custom_pool()
                responses = exchange_lines(tcp_addr, (b"CAPTURE\r\n",) * 4)
            self.assertEqual(responses[:3], [b"SUCCESS;0;CAPTURE;\r\n"] * 3)
            self.assertEqual(responses[3], b"FAILED;0;CAPTURE;\r\n")
            self.assertEqual(len(list(Path(tmp).glob("00_*.jpeg"))), 3)

    def test_custom_capture_first_image_is_pool_zero(self):
        """custom 首张发 custom_pool[0]（先读后推），区别于 scene 的历史 quirk。"""
        with tempfile.TemporaryDirectory() as tmp:
            with running_control_server(Scene({}), "block", image_dir=tmp) as (tcp_addr, _h, server):
                server.stage_image("b.jpg", b"\xff\xd8\xff\xe0B")
                server.stage_image("a.jpg", b"\xff\xd8\xff\xe0A")
                server.stage_image("c.jpg", b"\xff\xd8\xff\xe0C")
                server.commit_custom_pool()
                response = capture_once(tcp_addr)
            self.assertEqual(response, b"SUCCESS;0;CAPTURE;\r\n")
            written = list(Path(tmp).glob("00_*.jpeg"))[0].read_bytes()
            self.assertEqual(written, b"\xff\xd8\xff\xe0A")

    def test_capture_fail_in_custom_returns_failed_no_advance(self):
        with tempfile.TemporaryDirectory() as tmp:
            with running_control_server(Scene({}), "block", image_dir=tmp, capture_fail=True) as (tcp_addr, _h, server):
                server.stage_image("a.jpg", JPEG)
                server.commit_custom_pool()
                response = capture_once(tcp_addr)
            self.assertEqual(response, b"FAILED;0;CAPTURE;\r\n")
            self.assertEqual(server.pool_index, 0)
            self.assertEqual(list(Path(tmp).glob("00_*.jpeg")), [])

    def test_reset_pointer_lets_first_send_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            with running_control_server(Scene({}), "block", image_dir=tmp) as (tcp_addr, _h, server):
                server.stage_image("a.jpg", b"\xff\xd8\xff\xe0A")
                server.stage_image("b.jpg", b"\xff\xd8\xff\xe0B")
                server.commit_custom_pool()
                capture_once(tcp_addr)
                capture_once(tcp_addr)
                server.reset_pointer()
                state = server.custom_pool_state()
            self.assertEqual(state["sent_count"], 0)
            self.assertEqual(state["items"][0]["state"], "next")

    def test_switch_scene_clears_custom_and_returns_to_scene(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "smoke_images" / "source_area"
            base.mkdir(parents=True)
            (base / "p1.jpg").write_bytes(b"\xff\xd8\xff\xd9one")
            imgdir = Path(tmp) / "images"
            with running_control_server(
                Scene({}), "block", image_dir=str(imgdir), scene_image_base=str(base.parent)
            ) as (tcp_addr, _h, server):
                server.stage_image("a.jpg", JPEG)
                server.commit_custom_pool()
                self.assertEqual(server.pool_source, "custom")
                self.assertTrue(server.switch_scene("source_area"))
                self.assertEqual(server.pool_source, "scene")
                self.assertEqual(server.custom_pool, [])
                # 切回场景后 CAPTURE 走场景循环
                response = capture_once(tcp_addr)
            self.assertEqual(response, b"SUCCESS;0;CAPTURE;\r\n")

    def test_scene_mode_stays_cyclic(self):
        """场景模式循环回归：2 张图连发 3 次都 SUCCESS。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "smoke_images" / "source_area"
            base.mkdir(parents=True)
            (base / "p1.jpg").write_bytes(b"\xff\xd8\xff\xd9one")
            (base / "p2.jpg").write_bytes(b"\xff\xd8\xff\xd9two")
            imgdir = Path(tmp) / "images"
            with running_control_server(
                Scene({}), "block", image_dir=str(imgdir), scene_image_base=str(base.parent)
            ) as (tcp_addr, _h, _s):
                responses = exchange_lines(tcp_addr, (b"CAPTURE\r\n",) * 3)
            self.assertEqual(responses, [b"SUCCESS;0;CAPTURE;\r\n"] * 3)
            self.assertEqual(len(list(imgdir.glob("00_*.jpeg"))), 3)

    def test_concurrent_captures_do_not_lose_advances(self):
        with tempfile.TemporaryDirectory() as tmp:
            with running_control_server(Scene({}), "block", image_dir=tmp) as (tcp_addr, _h, server):
                for name in ("a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg"):
                    server.stage_image(name, JPEG)
                server.commit_custom_pool()
                results = [None] * 5

                def fire(i):
                    results[i] = capture_once(tcp_addr)

                threads = [threading.Thread(target=fire, args=(i,)) for i in range(5)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
            self.assertEqual(sum(1 for r in results if r.startswith(b"SUCCESS")), 5)
            self.assertEqual(server.pool_index, 5)
            self.assertEqual(len(list(Path(tmp).glob("00_*.jpeg"))), 5)


class ControlHttpTests(unittest.TestCase):
    """HTTP seam：/pool/* 契约 + 跨 seam（HTTP 配置 → TCP CAPTURE）。"""

    def test_get_pool_scene_schema_initially(self):
        with running_control_server(Scene({}), "block") as (_t, http_addr, _s):
            status, body = http_request(http_addr, "GET", "/pool")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["source"], "scene")
        self.assertIsNone(data["sent_count"])
        self.assertEqual(data["items"], [])

    def test_post_pool_image_returns_id(self):
        with running_control_server(Scene({}), "block") as (_t, http_addr, _s):
            status, body = http_request(
                http_addr, "POST", f"/pool/image?name={quote('a.jpg')}", body=JPEG
            )
        self.assertEqual(status, 200)
        self.assertIn("id", json.loads(body))

    def test_post_pool_image_rejects_bad_extension(self):
        with running_control_server(Scene({}), "block") as (_t, http_addr, _s):
            status, _ = http_request(
                http_addr, "POST", f"/pool/image?name={quote('a.png')}", body=JPEG
            )
        self.assertEqual(status, 400)

    def test_post_pool_image_rejects_non_jpeg_bytes(self):
        with running_control_server(Scene({}), "block") as (_t, http_addr, _s):
            status, _ = http_request(
                http_addr, "POST", f"/pool/image?name={quote('a.jpg')}", body=b"not-jpeg"
            )
        self.assertEqual(status, 400)

    def test_post_pool_image_rejects_path_traversal_name(self):
        with running_control_server(Scene({}), "block") as (_t, http_addr, _s):
            status, _ = http_request(
                http_addr, "POST", "/pool/image?name=../a.jpg", body=JPEG
            )
        self.assertEqual(status, 400)

    def test_post_pool_image_rejects_oversize_body(self):
        with running_control_server(Scene({}), "block") as (_t, http_addr, server):
            server.MAX_UPLOAD_BYTES = 4
            status, _ = http_request(
                http_addr, "POST", f"/pool/image?name={quote('a.jpg')}", body=JPEG
            )
        self.assertEqual(status, 413)

    def test_post_pool_commit_empty_returns_400(self):
        with running_control_server(Scene({}), "block") as (_t, http_addr, _s):
            status, _ = http_request(http_addr, "POST", "/pool/commit")
        self.assertEqual(status, 400)

    def test_commit_then_get_pool_custom_schema(self):
        with running_control_server(Scene({}), "block") as (_t, http_addr, _s):
            for name in ("b.jpg", "a.jpg"):
                http_request(http_addr, "POST", f"/pool/image?name={quote(name)}", body=JPEG)
            http_request(http_addr, "POST", "/pool/commit")
            status, body = http_request(http_addr, "GET", "/pool")
        data = json.loads(body)
        self.assertEqual(data["source"], "custom")
        self.assertEqual(data["total"], 2)
        self.assertEqual([it["name"] for it in data["items"]], ["a.jpg", "b.jpg"])
        self.assertEqual(data["items"][0]["state"], "next")
        self.assertEqual(data["items"][1]["state"], "pending")

    def test_reorder_persists(self):
        with running_control_server(Scene({}), "block") as (_t, http_addr, _s):
            for name in ("a.jpg", "b.jpg", "c.jpg"):
                http_request(http_addr, "POST", f"/pool/image?name={quote(name)}", body=JPEG)
            http_request(http_addr, "POST", "/pool/commit")
            _, body = http_request(http_addr, "GET", "/pool")
            items = json.loads(body)["items"]
            # 仅待发区可重排；下一张(a)锁定不动
            pending = [it for it in items if it["state"] == "pending"]
            order = [it["id"] for it in reversed(pending)]
            http_request(
                http_addr, "POST", "/pool/reorder", body=json.dumps({"order": order}).encode(),
                headers={"Content-Type": "application/json"},
            )
            _, body = http_request(http_addr, "GET", "/pool")
        items = json.loads(body)["items"]
        self.assertEqual([it["name"] for it in items], ["a.jpg", "c.jpg", "b.jpg"])

    def test_reorder_rejects_non_permutation(self):
        with running_control_server(Scene({}), "block") as (_t, http_addr, _s):
            for name in ("a.jpg", "b.jpg"):
                http_request(http_addr, "POST", f"/pool/image?name={quote(name)}", body=JPEG)
            http_request(http_addr, "POST", "/pool/commit")
            status, _ = http_request(
                http_addr, "POST", "/pool/reorder", body=json.dumps({"order": [999]}).encode(),
                headers={"Content-Type": "application/json"},
            )
        self.assertEqual(status, 400)

    def test_reorder_rejects_next_id(self):
        """下一张锁定不可重排：order 含 next 的 id → 400。"""
        with running_control_server(Scene({}), "block") as (_t, http_addr, _s):
            for name in ("a.jpg", "b.jpg", "c.jpg"):
                http_request(http_addr, "POST", f"/pool/image?name={quote(name)}", body=JPEG)
            http_request(http_addr, "POST", "/pool/commit")
            _, body = http_request(http_addr, "GET", "/pool")
            items = json.loads(body)["items"]
            next_id = next(it["id"] for it in items if it["state"] == "next")
            pending_ids = [it["id"] for it in items if it["state"] == "pending"]
            status, _ = http_request(
                http_addr, "POST", "/pool/reorder",
                body=json.dumps({"order": [next_id] + pending_ids}).encode(),
                headers={"Content-Type": "application/json"},
            )
        self.assertEqual(status, 400)

    def test_sort_desc(self):
        with running_control_server(Scene({}), "block") as (_t, http_addr, _s):
            for name in ("a.jpg", "c.jpg", "b.jpg"):
                http_request(http_addr, "POST", f"/pool/image?name={quote(name)}", body=JPEG)
            http_request(http_addr, "POST", "/pool/commit")
            http_request(
                http_addr, "POST", "/pool/sort", body=b'{"dir":"desc"}', headers={"Content-Type": "application/json"}
            )
            _, body = http_request(http_addr, "GET", "/pool")
        items = json.loads(body)["items"]
        # next(a)不动，仅待发区(b,c)降序 → c,b
        self.assertEqual([it["name"] for it in items], ["a.jpg", "c.jpg", "b.jpg"])

    def test_thumb_returns_bytes_and_404(self):
        with running_control_server(Scene({}), "block") as (_t, http_addr, _s):
            for name in ("a.jpg",):
                http_request(http_addr, "POST", f"/pool/image?name={quote(name)}", body=JPEG)
            http_request(http_addr, "POST", "/pool/commit")
            _, body = http_request(http_addr, "GET", "/pool")
            item = json.loads(body)["items"][0]
            status, thumb = http_request(http_addr, "GET", f"/pool/thumb?id={item['id']}")
            self.assertEqual(status, 200)
            self.assertEqual(thumb, JPEG)
            status, _ = http_request(http_addr, "GET", "/pool/thumb?id=99999")
        self.assertEqual(status, 404)

    def test_full_flow_stage_commit_capture_exhaust(self):
        with tempfile.TemporaryDirectory() as tmp:
            with running_control_server(Scene({}), "block", image_dir=tmp) as (tcp_addr, http_addr, _s):
                for name in ("a.jpg", "b.jpg", "c.jpg"):
                    http_request(http_addr, "POST", f"/pool/image?name={quote(name)}", body=JPEG)
                http_request(http_addr, "POST", "/pool/commit")
                ok = [capture_once(tcp_addr).startswith(b"SUCCESS") for _ in range(3)]
                failed = capture_once(tcp_addr)
                _, body = http_request(http_addr, "GET", "/pool")
            self.assertTrue(all(ok))
            self.assertEqual(failed, b"FAILED;0;CAPTURE;\r\n")
            self.assertTrue(__import__("json").loads(body)["exhausted"])

    def test_reupload_replaces_pool_and_resets_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            with running_control_server(Scene({}), "block", image_dir=tmp) as (tcp_addr, http_addr, _s):
                http_request(http_addr, "POST", f"/pool/image?name={quote('a.jpg')}", body=JPEG)
                http_request(http_addr, "POST", "/pool/commit")
                capture_once(tcp_addr)  # 推进一步
                # 重传
                for name in ("x.jpg", "y.jpg"):
                    http_request(http_addr, "POST", f"/pool/image?name={quote(name)}", body=JPEG)
                http_request(http_addr, "POST", "/pool/commit")
                _, body = http_request(http_addr, "GET", "/pool")
            data = json.loads(body)
            self.assertEqual(data["total"], 2)
            self.assertEqual(data["sent_count"], 0)

    def test_static_index_still_served(self):
        with running_control_server(Scene({}), "block") as (_t, http_addr, _s):
            status, body = http_request(http_addr, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"<html", body[:200])

    def test_unknown_route_returns_404(self):
        with running_control_server(Scene({}), "block") as (_t, http_addr, _s):
            status, _ = http_request(http_addr, "GET", "/nope")
        self.assertEqual(status, 404)


class CliTests(unittest.TestCase):
    def test_initial_mode_builds_initial_scene(self):
        parser = build_argument_parser()
        args = parser.parse_args(("--region", "block", "initial"))

        self.assertEqual(create_scene_from_args(args).moves, {})

    def test_moved_mode_builds_requested_scene(self):
        parser = build_argument_parser()
        args = parser.parse_args(("--region", "tray", "moved", "YELLOW:RED", "PURPLE:PURPLE"))

        self.assertEqual(
            create_scene_from_args(args).moves,
            {"YELLOW": "RED", "PURPLE": "PURPLE"},
        )

    def test_host_and_port_can_precede_mode(self):
        parser = build_argument_parser()
        args = parser.parse_args(("--host", "127.0.0.1", "--port", "18000", "--region", "tray", "initial"))

        self.assertEqual(args.host, "127.0.0.1")
        self.assertEqual(args.port, 18000)

    def test_region_is_parsed(self):
        parser = build_argument_parser()

        self.assertEqual(parser.parse_args(("--region", "block", "initial")).region, "block")
        self.assertEqual(parser.parse_args(("--region", "tray", "initial")).region, "tray")


if __name__ == "__main__":
    unittest.main()
