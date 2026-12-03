"""检查 kv-transfer-test.py 的流式错误处理与串行请求行为。"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "kv-transfer-test.py"
spec = importlib.util.spec_from_file_location("kv_transfer", SCRIPT)
pd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pd)


def stream(*events):
    for event in events:
        payload = event if isinstance(event, str) else json.dumps(event, ensure_ascii=False)
        yield ("data: " + payload + "\n").encode()
        yield b"\n"


def chunk(delta=None, finish=None):
    return {"choices": [{"delta": delta or {}, "finish_reason": finish}]}


class StreamTests(unittest.TestCase):
    def test_content_reasoning_and_optional_usage(self):
        for field in ("content", "reasoning_content", "reasoning"):
            with self.subTest(field=field):
                pd.read_stream(stream(
                    chunk({"role": "assistant"}), chunk({field: "输出内容"}),
                    chunk(finish="stop"), {"usage": {"completion_tokens": 10}}, "[DONE]"
                ), 0, 10, lambda: 1)

    def test_normal_stream_without_usage(self):
        pd.read_stream(stream(chunk({"content": "text"}), chunk(finish="length"), "[DONE]"), 0, 10, lambda: 1)

    def test_premature_eof_is_failure(self):
        with self.assertRaisesRegex(ValueError, "未收到"):
            pd.read_stream(stream(chunk({"content": "partial"}), chunk(finish="stop")), 0, 10, lambda: 1)

    def test_empty_done_is_failure(self):
        with self.assertRaisesRegex(ValueError, "缺少"):
            pd.read_stream(stream(chunk({"role": "assistant"}), "[DONE]"), 0, 10, lambda: 1)

    def test_missing_finish_is_failure(self):
        with self.assertRaisesRegex(ValueError, "缺少"):
            pd.read_stream(stream(chunk({"content": "partial"}), "[DONE]"), 0, 10, lambda: 1)

    def test_sse_error_is_failure(self):
        with self.assertRaisesRegex(ValueError, "SSE 错误"):
            pd.read_stream(stream({"error": {"message": "worker unavailable"}}), 0, 10, lambda: 1)

    def test_timeout_is_failure(self):
        with self.assertRaises(TimeoutError):
            pd.read_stream(stream(chunk({"content": "late"})), 0, 10, lambda: 11)

    def test_multiline_sse_and_heartbeat(self):
        self.assertEqual(list(pd.sse_events([b": heartbeat\n", b"\n", b"data: {\n", b'data: "ok": true}\n', b"\n"])), ['{\n"ok": true}'])


class LoadTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.received = threading.Event()
        self.status = 200
        self.response = b"".join(stream(chunk({"content": "text"}), chunk(finish="length"), "[DONE]"))
        case = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                case.requests.append((self.path, body))
                case.received.set()
                time.sleep(0.02)
                self.send_response(case.status)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(case.response)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def command(self, scenario, *extra):
        return [sys.executable, "-B", str(SCRIPT), scenario,
                "--base-url", f"http://127.0.0.1:{self.server.server_port}",
                "--interval", "0",
                "--timeout", "2", "--grafana-url", "http://127.0.0.1:1", *extra]

    def run_cli(self, scenario, *extra):
        result = subprocess.run(self.command(scenario, *extra), cwd=self.folder.name,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(list(Path(self.folder.name).iterdir()), [], "演示不应生成报告文件")
        return result

    def test_serial_modes_send_only_the_requested_rounds(self):
        for scenario, rounds in (("smoke", 3), ("transfer", 2)):
            with self.subTest(scenario=scenario):
                self.requests.clear()
                result = self.run_cli(scenario, "--rounds", "2")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(len(self.requests), rounds)

    def test_transfer_uses_fresh_long_prompts(self):
        result = self.run_cli("transfer", "--rounds", "3")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Grafana 回放", result.stdout)
        prompts = [body["messages"][0]["content"] for _, body in self.requests]
        self.assertEqual(len(prompts), 3)
        self.assertTrue(all(len(p) > 1000 for p in prompts))
        self.assertTrue(all(body["max_tokens"] == 8 and body["stream"] for _, body in self.requests))
        self.assertEqual(len(set(prompts)), len(prompts), "每条请求应更换前缀")

    def test_http_error_stops_serial_requests(self):
        self.status = 503
        self.response = b'{"error":"worker unavailable"}'
        result = self.run_cli("transfer", "--rounds", "5")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("HTTP 503", result.stdout)
        self.assertEqual(len(self.requests), 1)

    def test_broken_stream_stops_serial_requests(self):
        self.response = b"".join(stream(chunk({"content": "partial"})))
        result = self.run_cli("smoke")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("未收到 [DONE]", result.stdout)
        self.assertEqual(len(self.requests), 1)


if __name__ == "__main__":
    unittest.main()
