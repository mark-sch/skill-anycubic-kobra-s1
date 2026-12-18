import argparse
import contextlib
import hashlib
import io
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))

import anycubic_kobra as k


class FakeServer:
    def __init__(self):
        self.shutdown_called = False
        self.close_called = False

    def shutdown(self):
        self.shutdown_called = True

    def server_close(self):
        self.close_called = True


class FakeClient:
    def __init__(self, state="free", filename=None):
        self.host = "127.0.0.1"
        self.info = {"state": state}
        self.start_data = None
        self.ace = {
            "multi_color_box": [{
                "id": 0,
                "slots": [{
                    "index": 0,
                    "status": 5 if state == "free" else 4,
                    "type": "PETG",
                    "color": [33, 39, 33],
                }],
            }]
        }
        self.files = {
            "records": [
                {"is_dir": False, "filename": filename or "example.gcode"}
            ] if state == "free" else []
        }

    def query_and_wait(self, report_type, action="query", data=None, attribute=None,
                       timeout=20, poll=5):
        if report_type == "info":
            return self.info
        if report_type == "multiColorBox":
            return self.ace
        if report_type == "file":
            return self.files
        raise AssertionError(f"unexpected query: {report_type}")

    def ensure_free(self):
        if self.info.get("state") != "free":
            raise k.KobraError("The printer is not free")

    def start_and_monitor(self, data, timeout):
        self.start_data = data


class ColorTests(unittest.TestCase):
    def test_accepts_rgb_triplet(self):
        self.assertEqual(k.parse_color("242,117,78"), [242, 117, 78])

    def test_rejects_value_outside_range(self):
        with self.assertRaises(ValueError):
            k.parse_color("256,0,0")

    def test_rejects_incomplete_triplet(self):
        with self.assertRaises(ValueError):
            k.parse_color("242,117")


class SlotTests(unittest.TestCase):
    def setUp(self):
        self.ace = {
            "multi_color_box": [{
                "slots": [
                    {"index": 0, "status": 5, "color": [1, 2, 3]},
                    {"index": 1, "status": 4, "color": [4, 5, 6]},
                ]
            }]
        }

    def test_selects_loaded_slot(self):
        self.assertEqual(k.select_slot(self.ace, 1)["index"], 0)

    def test_rejects_unloaded_slot(self):
        with self.assertRaisesRegex(ValueError, "not loaded"):
            k.select_slot(self.ace, 2)

    def test_rejects_missing_slot(self):
        with self.assertRaisesRegex(ValueError, "does not exist"):
            k.select_slot(self.ace, 9)


class MaterialTests(unittest.TestCase):
    def test_reads_paint_info(self):
        text = (
            "; paint_info = "
            '[{"material_type":"PETG-CF","paint_color":[242,117,78],'
            '"paint_index":0}]'
        )
        self.assertEqual(k.paint_from_text(text), ("PETG-CF", [242, 117, 78]))

    def test_reads_plain_filament_type(self):
        self.assertEqual(k.paint_from_text("; filament_type = PETG"), ("PETG", None))

    def test_read_material_from_slice_3mf(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model.gcode.3mf"
            with ZipFile(path, "w", ZIP_DEFLATED) as archive:
                archive.writestr("Metadata/plate_1.gcode", "; filament_type = PETG-CF\n")
            self.assertEqual(k.resolve_material(path, None), ("PETG-CF", None))


class StartPayloadTests(unittest.TestCase):
    def test_start_payload_uses_storage_and_one_based_slot(self):
        data = k.build_start_data(
            "model.gcode",
            3,
            "PETG-CF",
            [242, 117, 78],
            [33, 39, 33],
            {},
        )
        self.assertEqual(data["filetype"], 1)
        self.assertEqual(data["filename"], "model.gcode")
        self.assertEqual(data["filepath"], "/")
        self.assertEqual(data["taskid"], "-1")
        self.assertEqual(data["project_type"], 1)
        self.assertEqual(
            data["ams_settings"]["ams_box_mapping"],
            [{
                "paint_index": 0,
                "ams_index": 2,
                "paint_color": [242, 117, 78],
                "ams_color": [33, 39, 33],
                "material_type": "PETG-CF",
            }],
        )

    def test_send_payload_uses_local_http_source(self):
        data = k.build_start_data(
            "model.gcode",
            1,
            "PETG-CF",
            [242, 117, 78],
            [33, 39, 33],
            {"filetype": 0, "url": "http://127.0.0.1:8080/model.gcode"},
        )
        self.assertEqual(data["filetype"], 0)
        self.assertEqual(data["url"], "http://127.0.0.1:8080/model.gcode")


class SafetyGateTests(unittest.TestCase):
    def test_ensure_free_accepts_idle_printer(self):
        client = k.LanClient.__new__(k.LanClient)
        client.query_and_wait = lambda *args, **kwargs: {"state": "free"}
        client.ensure_free()

    def test_ensure_free_rejects_busy_printer(self):
        client = k.LanClient.__new__(k.LanClient)
        client.query_and_wait = lambda *args, **kwargs: {
            "state": "busy",
            "project": {"filename": "running.gcode"},
        }
        with self.assertRaisesRegex(k.KobraError, "running.gcode"):
            client.ensure_free()

    def test_start_refuses_unknown_printer_file(self):
        client = FakeClient(state="free", filename="other.gcode")
        args = argparse.Namespace(filename="missing.gcode", slot=1, material="PETG",
                                 paint_color=None, timeout=1)
        with self.assertRaisesRegex(k.KobraError, "not available"):
            k.run_start(client, args)
        self.assertIsNone(client.start_data)

    def test_send_refuses_busy_before_local_transfer(self):
        client = FakeClient(state="busy")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model.gcode"
            path.write_text("; filament_type = PETG\n")
            args = argparse.Namespace(file=path, slot=1, material=None,
                                      paint_color=None, timeout=1)
            with self.assertRaisesRegex(k.KobraError, "not free"):
                k.run_send(client, args)
            self.assertIsNone(client.start_data)


class UploadProtocolTests(unittest.TestCase):
    def test_builds_multipart_body_with_literal_filename(self):
        content_type, body = k.build_multipart_body(
            "Desk bracket (2).gcode",
            b"; test\nG1 X1\n",
            "kobra-test-boundary",
        )
        self.assertEqual(content_type, "multipart/form-data; boundary=kobra-test-boundary")
        self.assertTrue(body.startswith(b"--kobra-test-boundary\r\n"))
        self.assertIn(b'name="filename"', body)
        self.assertIn(b'Desk bracket (2).gcode', body)
        self.assertIn(b'name="gcode"; filename="Desk bracket (2).gcode"', body)
        self.assertIn(b'; test\nG1 X1\n', body)

    def test_accepts_plain_upload_success(self):
        cases = [
            (200, b'{"code":200,"data":{"gcode":"part.gcode"}}', "part.gcode"),
            (200, b'{"code":0}', "requested.gcode"),
            (200, b'{}', "requested.gcode"),
        ]
        for status, body, expected in cases:
            with self.subTest(body=body):
                self.assertEqual(k.parse_upload_response(status, body, "requested.gcode"), expected)

    def test_rejects_upload_error(self):
        with self.assertRaisesRegex(k.KobraError, "refused the upload"):
            k.parse_upload_response(200, b'{"code":19001}', "requested.gcode")

    def test_send_uses_signed_upload_then_start(self):
        class UploadClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.uploaded = None

            def upload_file(self, path, filename):
                self.uploaded = filename
                return "stored.gcode"

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model.gcode"
            path.write_bytes(b"; filament_type = PETG\n")
            client = UploadClient()
            args = argparse.Namespace(file=path, slot=1, material=None,
                                      paint_color=None, timeout=1)
            with contextlib.redirect_stdout(io.StringIO()):
                k.run_send(client, args)
            self.assertEqual(client.uploaded, "model.gcode")
            self.assertEqual(client.start_data["filename"], "stored.gcode")
            self.assertEqual(client.start_data["filetype"], 1)
            self.assertNotIn("url", client.start_data)
            self.assertNotIn("md5", client.start_data)


class UploadCommandTests(unittest.TestCase):
    def test_upload_does_not_start_print(self):
        class UploadClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.uploaded = None

            def upload_file(self, path, filename):
                self.uploaded = filename
                return "stored.gcode"

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model.gcode"
            path.write_bytes(b"; filament_type = PETG\n")
            client = UploadClient()
            args = argparse.Namespace(file=path)
            with contextlib.redirect_stdout(io.StringIO()) as output:
                k.run_upload(client, args)
            self.assertEqual(client.uploaded, "model.gcode")
            self.assertIsNone(client.start_data)
            self.assertIn("stored.gcode", output.getvalue())


class PreflightTests(unittest.TestCase):
    def ace(self, material="PETG"):
        return {"multi_color_box": [{
            "id": 0,
            "drying_status": {"status": 0},
            "slots": [{"index": 0, "status": 5, "type": material, "color": [1, 2, 3]}],
        }]}

    def test_rejects_slot_without_material(self):
        client = FakeClient()
        client.ace = self.ace("")
        with self.assertRaisesRegex(k.KobraError, "does not report a material"):
            k.require_loaded_slot(client, 1)

    def test_accepts_slot_with_material(self):
        client = FakeClient()
        client.ace = self.ace("PETG")
        slot = k.require_loaded_slot(client, 1)
        self.assertEqual(slot["type"], "PETG")


class StatusOutputTests(unittest.TestCase):
    def test_status_includes_last_project(self):
        class FakeStatusClient:
            def query_and_wait(self, report_type, *args, **kwargs):
                if report_type == "info":
                    return {
                        "model": "Anycubic Kobra S1",
                        "firmware": "2.7.2.1",
                        "state": "free",
                        "temp": {},
                        "project": None,
                        "last_project": {
                            "filename": "finished.gcode",
                            "state": "finished",
                            "curr_layer": 10,
                            "total_layers": 10,
                        },
                    }
                return {"multi_color_box": []}

        with contextlib.redirect_stdout(io.StringIO()) as output:
            k.print_status(FakeStatusClient())

        self.assertIn('"last_project"', output.getvalue())
        self.assertIn("finished.gcode", output.getvalue())


class DryingTests(unittest.TestCase):
    def test_builds_ace_pro_start_payload(self):
        data = k.build_drying_data(0, 55, 240, 1)
        self.assertEqual(data, {
            "multi_color_box": [{
                "id": 0,
                "drying_status": {
                    "status": 1,
                    "target_temp": 55,
                    "duration": 240,
                    "remain_time": None,
                },
            }]
        })

    def test_rejects_temperature_above_ace_pro_limit(self):
        with self.assertRaisesRegex(ValueError, "exceeds ACE Pro maximum"):
            k.build_drying_data(0, 60, 60, 1)

    def test_rejects_duration_above_limit(self):
        with self.assertRaisesRegex(ValueError, "24-hour limit"):
            k.build_drying_data(0, 55, 25 * 60, 1)

    def test_run_dry_refuses_active_program(self):
        class DryClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.ace = {"multi_color_box": [{
                    "id": 0,
                    "drying_status": {"status": 1},
                    "slots": [{"index": 0, "status": 5, "color": [1, 2, 3]}],
                }]}
                self.command_payload = None

            def send_multi_color_box_command(self, action, data):
                self.command_payload = (action, data)

        client = DryClient()
        args = argparse.Namespace(slot=1, temperature=55, hours=4)
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(k.KobraError, "drying program is already active"):
                k.run_dry(client, args)
        self.assertIsNone(client.command_payload)

    def test_run_dry_uses_existing_ace_box(self):
        class DryClient(FakeClient):
            def __init__(self):
                super().__init__()
                self.ace = {"multi_color_box": [{
                    "id": 0,
                    "drying_status": {"status": 0},
                    "slots": [{"index": 0, "status": 5, "color": [1, 2, 3]}],
                }]}
                self.command = None

            def send_multi_color_box_command(self, action, data):
                self.command = (action, data)

        client = DryClient()
        args = argparse.Namespace(slot=1, temperature=55, hours=4)
        with contextlib.redirect_stdout(io.StringIO()):
            k.run_dry(client, args)
        self.assertEqual(client.command[0], "setDry")
        self.assertEqual(client.command[1]["multi_color_box"][0]["drying_status"]["target_temp"], 55)
        self.assertEqual(client.command[1]["multi_color_box"][0]["drying_status"]["duration"], 240)


if __name__ == "__main__":
    unittest.main()
