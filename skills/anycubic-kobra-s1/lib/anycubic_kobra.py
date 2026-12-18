#!/usr/bin/env python3

import argparse
import base64
import hashlib
import http.client
import json
import os
import random
import re
import ssl
import string
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path

import paho.mqtt.client as mqtt
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


class KobraError(RuntimeError):
    """A safe, printer-related failure intended for end users."""


ACE_PRO_MAX_TEMPERATURE = 55
ACE_PRO_MAX_DURATION_MINUTES = 24 * 60


def build_drying_data(box_id, temperature, duration_minutes, status):
    if status not in (0, 1):
        raise ValueError("Drying status must be 0 (stop) or 1 (start)")
    if status == 0:
        target = 0
        duration = 0
    else:
        target = int(temperature)
        duration = int(duration_minutes)
        if target < 35 or target > ACE_PRO_MAX_TEMPERATURE:
            raise ValueError(
                f"Drying temperature {target} C exceeds ACE Pro maximum of "
                f"{ACE_PRO_MAX_TEMPERATURE} C"
            )
        if duration < 1 or duration > ACE_PRO_MAX_DURATION_MINUTES:
            raise ValueError(
                f"Drying duration {duration} minutes exceeds the 24-hour limit"
            )
    return {
        "multi_color_box": [{
            "id": box_id,
            "drying_status": {
                "status": status,
                "target_temp": target,
                "duration": duration,
                "remain_time": None,
            },
        }]
    }


def parse_color(value):
    try:
        color = [int(part.strip()) for part in value.split(",")]
    except ValueError as exc:
        raise ValueError("Color must use the R,G,B format") from exc
    if len(color) != 3 or any(component < 0 or component > 255 for component in color):
        raise ValueError("Color must contain three values from 0 to 255")
    return color


def color_argument(value):
    try:
        return parse_color(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def positive_hours(value):
    hours = int(value)
    if hours < 1 or hours > 24:
        raise argparse.ArgumentTypeError("Drying hours must be from 1 to 24")
    return hours


def positive_slot(value):
    slot = int(value)
    if slot < 1:
        raise argparse.ArgumentTypeError("Slot numbers start at 1")
    return slot


def select_slot(ace_data, slot_number):
    boxes = ace_data.get("multi_color_box", [])
    if not boxes:
        raise ValueError("No ACE unit was reported")
    slots = boxes[0].get("slots", [])
    slot = next((item for item in slots if item.get("index") == slot_number - 1), None)
    if slot is None:
        raise ValueError(f"ACE slot {slot_number} does not exist")
    if slot.get("status") != 5:
        raise ValueError(f"ACE slot {slot_number} is not loaded")
    return slot


def paint_from_text(text):
    match = re.search(r"^; paint_info\s*=\s*(\[.*\])\s*$", text, re.MULTILINE)
    if match:
        paint = json.loads(match.group(1))[0]
        return paint["material_type"], paint.get("paint_color")
    match = re.search(r"^; filament_type\s*=\s*([^\s]+)\s*$", text, re.MULTILINE)
    if match:
        return match.group(1), None
    raise ValueError("Material could not be detected; pass --material")


def require_loaded_slot(client, slot_number, attempts=3, delay=3):
    slot = None
    for _ in range(attempts):
        ace = client.query_and_wait("multiColorBox", "getInfo", attribute="ace")
        slot = select_slot(ace, slot_number)
        if slot.get("type"):
            return slot
        time.sleep(delay)
    raise KobraError(
        f"ACE slot {slot_number} does not report a material; check the ACE "
        "connection before starting"
    )


def build_start_data(filename, slot_number, material, paint_color, ams_color, source):
    data = {
        "taskid": "-1",
        "filename": filename,
        "filepath": "/",
        "filetype": 1,
        "file_key": "",
        "file_name": "",
        "project_type": 1,
        "task_settings": {"ai_detect": 0, "camera_timelapse": 0},
        "ams_settings": {
            "use_ams": True,
            "ams_box_mapping": [{
                "paint_index": 0,
                "ams_index": slot_number - 1,
                "paint_color": paint_color,
                "ams_color": ams_color,
                "material_type": material,
            }],
        },
    }
    data.update(source)
    return data


def multipart_boundary():
    return f"------------------------{uuid.uuid4().hex}"


def build_multipart_body(filename, content, boundary=None):
    boundary = boundary or multipart_boundary()
    delimiter = f"--{boundary}\r\n".encode()
    suffix = f"--{boundary}--\r\n".encode()
    parts = [
        delimiter
        + b'Content-Disposition: form-data; name="filename"\r\n\r\n'
        + filename.encode("utf-8") + b"\r\n",
        delimiter
        + b'Content-Disposition: form-data; name="gcode"; filename="'
        + filename.encode("utf-8") + b'"\r\n'
        + b"Content-Type: application/octet-stream\r\n\r\n"
        + content + b"\r\n",
        suffix,
    ]
    return f"multipart/form-data; boundary={boundary}", b"".join(parts)


def parse_upload_response(status, body, requested_name):
    if status != 200:
        raise KobraError(f"The upload endpoint answered HTTP {status}")
    try:
        parsed = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        parsed = {}
    code = parsed.get("code", 200)
    if code not in (0, 200):
        raise KobraError(f"The printer refused the upload (code {code})")
    data = parsed.get("data")
    stored = data.get("gcode") if isinstance(data, dict) else None
    extension = Path(requested_name).suffix
    if (
        isinstance(stored, str)
        and 1 < len(stored) <= 200
        and "/" not in stored
        and "\\" not in stored
        and ".." not in stored
        and stored.endswith(extension)
    ):
        return stored
    return requested_name


class LanClient:
    def __init__(self, host):
        self.host = host
        self.condition = threading.Condition()
        self.info = None
        self.ace = None
        self.files = None
        self.last_print = None
        self.client = None
        self.model_id = None
        self.device_id = None
        self.base_topic = None
        self.upload_host = None
        self.upload_port = None
        self.upload_path = None

    @staticmethod
    def _request(url, method="GET"):
        request = urllib.request.Request(url, method=method)
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)

    def connect(self):
        discovery = self._request(f"http://{self.host}:18910/info")
        if discovery.get("ctrlType") != "lan":
            raise KobraError("LAN mode is not enabled on the printer")

        token = discovery["token"]
        timestamp = int(time.time() * 1000)
        rng = random.SystemRandom()
        nonce = "".join(rng.choice(string.ascii_letters + string.digits) for _ in range(6))
        client_id = "".join(rng.choice(string.ascii_uppercase + string.digits) for _ in range(32))
        keyed = hashlib.md5(token[:16].encode(), usedforsecurity=False).hexdigest()
        signature = hashlib.md5(
            (keyed + str(timestamp) + nonce).encode(), usedforsecurity=False
        ).hexdigest()
        control_url = (
            f"{discovery['ctrlInfoUrl']}?ts={timestamp}&nonce={nonce}"
            f"&sign={signature}&did={client_id}"
        )
        control = self._request(control_url, "POST")
        if control.get("code") != 200:
            raise KobraError("The signed LAN authentication request was rejected")

        iv = control["data"]["token"].encode()[:16].ljust(16, b"\0")
        decryptor = Cipher(algorithms.AES(token[16:].encode()), modes.CBC(iv)).decryptor()
        padded = decryptor.update(base64.b64decode(control["data"]["info"])) + decryptor.finalize()
        if not padded or padded[-1] > 16:
            raise KobraError("The LAN authentication data could not be decrypted")
        broker = json.loads(padded[:-padded[-1]].decode())
        broker_url = urllib.parse.urlparse(broker["broker"])
        self.model_id = str(discovery["modelId"])
        self.device_id = broker["deviceId"]
        self.base_topic = (
            f"anycubic/anycubicCloud/v1/web/printer/{self.model_id}/{self.device_id}"
        )

        upload_url = discovery.get("fileUploadurl")
        if isinstance(upload_url, str):
            parsed_upload = urllib.parse.urlparse(upload_url)
            if (
                parsed_upload.scheme == "http"
                and parsed_upload.hostname is not None
                and parsed_upload.hostname.lower() == self.host.lower()
            ):
                self.upload_host = parsed_upload.hostname
                self.upload_port = parsed_upload.port or 80
                self.upload_path = parsed_upload.path
                if parsed_upload.query:
                    self.upload_path += f"?{parsed_upload.query}"

        self.client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            protocol=mqtt.MQTTv311,
        )
        self.client.username_pw_set(broker["username"], broker["password"])
        self.client.tls_set(cert_reqs=ssl.CERT_NONE)
        self.client.tls_insecure_set(True)
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.client.connect(broker_url.hostname, broker_url.port or 9883, keepalive=30)
        self.client.loop_start()

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            client.subscribe(
                f"anycubic/anycubicCloud/v1/printer/public/{self.model_id}/"
                f"{self.device_id}/#"
            )

    def _on_message(self, client, userdata, message):
        try:
            report = json.loads(message.payload)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        report_type = report.get("type")
        data = report.get("data")
        with self.condition:
            if report_type == "info" and isinstance(data, dict):
                self.info = data
            elif report_type == "multiColorBox" and isinstance(data, dict):
                self.ace = data
            elif report_type == "file" and isinstance(data, dict):
                self.files = data
            elif report_type == "print":
                self.last_print = report
            self.condition.notify_all()

    def query(self, report_type, action="query", data=None):
        if self.client is None:
            raise KobraError("The printer connection is not open")
        payload = {"type": report_type, "action": action, "data": data or {}}
        self.client.publish(f"{self.base_topic}/{report_type}", json.dumps(payload))

    def query_and_wait(self, report_type, action="query", data=None, attribute=None,
                       timeout=20, poll=5):
        attribute = attribute or report_type
        with self.condition:
            setattr(self, attribute, None)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.query(report_type, action, data)
            with self.condition:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.condition.wait(min(poll, remaining))
                value = getattr(self, attribute)
            if value is not None:
                return value
        raise KobraError(f"Timed out while querying: {attribute}")

    def send_multi_color_box_command(self, action, data):
        if self.client is None:
            raise KobraError("The printer connection is not open")
        payload = {
            "type": "multiColorBox",
            "action": action,
            "timestamp": int(time.time() * 1000),
            "msgid": str(uuid.uuid4()),
            "data": data,
        }
        self.client.publish(f"{self.base_topic}/multiColorBox", json.dumps(payload), qos=1)

    def upload_file(self, path, filename):
        if self.upload_path is None:
            raise KobraError("The printer does not announce a signed upload endpoint")
        content = path.read_bytes()
        boundary = f"kobra-{uuid.uuid4().hex}"
        content_type, body = build_multipart_body(filename, content, boundary)
        connection = http.client.HTTPConnection(
            self.upload_host, self.upload_port, timeout=60
        )
        try:
            connection.request(
                "POST",
                self.upload_path,
                body=body,
                headers={
                    "Content-Type": content_type,
                    "Content-Length": str(len(body)),
                    "X-File-Length": str(len(content)),
                    "User-Agent": "AnycubicSlicerNext/2.0.0.5",
                    "Accept": "*/*",
                    "X-BBL-Client-Name": "AnycubicSlicerNext",
                    "X-BBL-Client-Type": "slicer",
                    "X-BBL-Client-Version": "02.00.00.05",
                    "X-BBL-Device-ID": str(uuid.uuid4()),
                    "X-BBL-Language": "en-US",
                    "X-BBL-OS-Type": "linux",
                    "X-BBL-OS-Version": "Arch Linux",
                    "Connection": "close",
                },
            )
            response = connection.getresponse()
            answer = response.read(4096)
            status = response.status
        finally:
            connection.close()
        return parse_upload_response(status, answer, filename)

    def ensure_free(self):
        info = self.query_and_wait("info")
        if info.get("state") != "free":
            project = info.get("project") or {}
            name = project.get("filename", "unknown")
            raise KobraError(f"The printer is not free; active file: {name}")

    def start_and_monitor(self, data, timeout):
        self.last_print = None
        payload = {
            "type": "print",
            "action": "start",
            "timestamp": int(time.time() * 1000),
            "msgid": str(uuid.uuid4()),
            "data": data,
        }
        self.client.publish(f"{self.base_topic}/print", json.dumps(payload), qos=1)
        mapping = data["ams_settings"]["ams_box_mapping"][0]
        print(
            f"Sent one start command: {data['filename']}, ACE slot "
            f"{mapping['ams_index'] + 1}"
        )
        deadline = time.monotonic() + timeout
        last_state = None
        while time.monotonic() < deadline:
            with self.condition:
                self.condition.wait(5)
                report = self.last_print
                info = self.info
            if report and report.get("action") == "start":
                state = report.get("state")
                code = report.get("code")
                current = (state, code)
                if current != last_state:
                    print(json.dumps({
                        "state": state,
                        "code": code,
                        "message": report.get("msg"),
                    }))
                    last_state = current
                if code not in (None, 200):
                    raise KobraError(
                        f"The printer rejected the start: {code} {report.get('msg', '')}"
                    )
            project = (info or {}).get("project") or {}
            if project.get("filename") == data["filename"]:
                state = project.get("state")
                current = (state, project.get("curr_layer"), project.get("total_layers"))
                if current != last_state:
                    print(json.dumps({
                        "state": state,
                        "layer": project.get("curr_layer"),
                        "total_layers": project.get("total_layers"),
                    }))
                    last_state = current
                if state == "printing":
                    return project
            self.query("info")
        raise KobraError(f"No printing status was received within {timeout} seconds")

    def close(self):
        if self.client is not None:
            self.client.disconnect()
            self.client.loop_stop()


def print_status(client):
    info = client.query_and_wait("info")
    ace = client.query_and_wait("multiColorBox", "getInfo", attribute="ace")
    print(json.dumps({
        "model": info.get("model"),
        "firmware": info.get("version"),
        "state": info.get("state"),
        "temperatures": info.get("temp"),
        "project": info.get("project"),
        "last_project": info.get("last_project"),
    }, ensure_ascii=False, indent=2))
    for box in ace.get("multi_color_box", []):
        slots = [{
            "slot": slot.get("index", 0) + 1,
            "material": slot.get("type"),
            "loaded": slot.get("status") == 5,
            "color": slot.get("color"),
        } for slot in box.get("slots", [])]
        print(json.dumps({
            "ace": box.get("id"),
            "drying_status": box.get("drying_status"),
            "slots": slots,
        }, ensure_ascii=False, indent=2))


def print_files(client):
    files = client.query_and_wait(
        "file",
        "listLocal",
        {"path": "/", "keyword": "", "page_num": 1, "page_size": 20},
        attribute="files",
    )
    for record in files.get("records", []):
        if not record.get("is_dir"):
            print(f"{record.get('size', 0):>10}  {record.get('filename', '')}")


def read_print_text(path):
    if path.name.lower().endswith(".3mf"):
        with zipfile.ZipFile(path) as archive:
            names = sorted(
                name for name in archive.namelist()
                if re.fullmatch(r"Metadata/plate_\d+\.gcode", name)
            )
            if not names:
                raise KobraError("The 3MF does not contain sliced G-code")
            return archive.read(names[0]).decode("utf-8", errors="replace")
    return path.read_text(encoding="utf-8", errors="replace")


def resolve_material(path, override):
    if override:
        return override, None
    return paint_from_text(read_print_text(path))


def run_dry(client, args):
    ace = client.query_and_wait("multiColorBox", "getInfo", attribute="ace")
    boxes = ace.get("multi_color_box", [])
    if not boxes:
        raise KobraError("No ACE unit was reported")
    box = boxes[0]
    if box.get("drying_status", {}).get("status", 0) != 0:
        raise KobraError("A drying program is already active")
    slot = next(
        (item for item in box.get("slots", []) if item.get("index") == args.slot - 1),
        None,
    )
    if slot is None:
        raise KobraError(f"ACE slot {args.slot} does not exist")
    duration_minutes = int(args.hours) * 60
    data = build_drying_data(box.get("id", 0), args.temperature, duration_minutes, 1)
    client.send_multi_color_box_command("setDry", data)
    status = data["multi_color_box"][0]["drying_status"]
    print(
        f"Sent one drying command: ACE {box.get('id', 0)}, slot {args.slot}, "
        f"{status['target_temp']} C for {status['duration']} minutes "
        f"({args.hours} h)"
    )


def run_upload(client, args):
    path = args.file.resolve()
    if not path.is_file():
        raise KobraError(f"File not found: {path}")
    client.ensure_free()
    stored = client.upload_file(path, path.name)
    print(f"Uploaded without starting: {stored}")


def run_start(client, args):
    client.ensure_free()
    ace = client.query_and_wait("multiColorBox", "getInfo", attribute="ace")
    files = client.query_and_wait(
        "file",
        "listLocal",
        {"path": "/", "keyword": "", "page_num": 1, "page_size": 20},
        attribute="files",
    )
    slot = require_loaded_slot(client, args.slot)
    stored = {record.get("filename") for record in files.get("records", [])}
    if args.filename not in stored:
        raise KobraError("The file is not available in printer storage")
    paint_color = args.paint_color or slot.get("color") or [255, 255, 255]
    data = build_start_data(
        args.filename, args.slot, args.material, paint_color, slot.get("color"), {}
    )
    client.start_and_monitor(data, args.timeout)


def run_send(client, args):
    path = args.file.resolve()
    if not path.is_file():
        raise KobraError(f"File not found: {path}")
    client.ensure_free()
    slot = require_loaded_slot(client, args.slot)
    material, detected_color = resolve_material(path, args.material)
    paint_color = args.paint_color or detected_color or slot.get("color") or [255, 255, 255]
    stored = client.upload_file(path, path.name)
    print(f"Uploaded to printer storage: {stored}")
    data = build_start_data(
        stored, args.slot, material, paint_color, slot.get("color"), {}
    )
    client.start_and_monitor(data, args.timeout)


def resolve_host(args):
    host = args.host or os.environ.get("ANYCUBIC_KOBRA_HOST")
    if not host:
        raise KobraError(
            "No printer host was configured. Use --host or ANYCUBIC_KOBRA_HOST."
        )
    return host


def build_parser():
    parser = argparse.ArgumentParser(
        prog="anycubic-kobra",
        description="Control an Anycubic Kobra S1 over its local LAN mode",
    )
    parser.add_argument("--host", help="Printer IP or hostname (overrides ANYCUBIC_KOBRA_HOST)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="Read printer, temperature, job, and ACE status")
    commands.add_parser("files", help="List G-code files stored on the printer")
    upload = commands.add_parser(
        "upload",
        help="Transfer a local G-code file through the signed LAN upload endpoint",
    )
    upload.add_argument("file", type=Path, help="Local .gcode file")
    dry = commands.add_parser(
        "dry",
        help=f"Start ACE Pro drying (max {ACE_PRO_MAX_TEMPERATURE} C, "
             f"{ACE_PRO_MAX_DURATION_MINUTES // 60} h)",
    )
    dry.add_argument("--slot", type=positive_slot, required=True,
                     help="Slot to dry, numbered from 1")
    dry.add_argument("--temperature", type=int, required=True,
                     help=f"Drying temperature in Celsius, up to {ACE_PRO_MAX_TEMPERATURE}")
    dry.add_argument("--hours", type=positive_hours, required=True,
                     help="Drying duration in hours, up to 24")
    for name, help_text in (
        ("start", "Start a file already stored on the printer"),
        ("send", "Transfer a local G-code file and start it"),
    ):
        command = commands.add_parser(name, help=help_text)
        if name == "start":
            command.add_argument("filename", help="Exact filename returned by files")
        else:
            command.add_argument("file", type=Path, help="Local .gcode or sliced .gcode.3mf file")
        command.add_argument("--slot", type=positive_slot, required=True,
                             help="Loaded ACE slot, numbered from 1")
        command.add_argument("--material", required=name == "start",
                             help="Filament material, for example PETG-CF")
        command.add_argument("--paint-color", type=color_argument,
                             help="Model color as R,G,B")
        command.add_argument("--timeout", type=int, default=420,
                             help="Seconds to wait for printing state")
    return parser


def main():
    args = build_parser().parse_args()
    client = LanClient(resolve_host(args))
    try:
        client.connect()
        if args.command == "status":
            print_status(client)
        elif args.command == "files":
            print_files(client)
        elif args.command == "upload":
            run_upload(client, args)
        elif args.command == "dry":
            run_dry(client, args)
        elif args.command == "start":
            run_start(client, args)
        elif args.command == "send":
            run_send(client, args)
    except (KobraError, OSError, ValueError, KeyError, json.JSONDecodeError,
            urllib.error.URLError) as exc:
        raise SystemExit(f"Error: {exc}") from None
    finally:
        client.close()


if __name__ == "__main__":
    main()
