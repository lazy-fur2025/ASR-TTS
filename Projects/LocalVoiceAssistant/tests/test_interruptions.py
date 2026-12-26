"""在 ASR 运行环境下执行。无需真实麦克风和模型，只连接临时回环服务。"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import asr
from control import control
import llm


class Interruptions(unittest.TestCase):
    def setUp(self):
        control.reset_task()
        control.shutdown.clear()
        self.addCleanup(control.reset_task)
        self.addCleanup(control.shutdown.clear)

    def test_no_microphone_callbacks(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(asr.sd, "InputStream"), \
                patch.object(asr.sd, "check_input_settings"):
            target = Path(tmp) / "never.wav"
            before = time.monotonic()
            self.assertIsNone(asr.record_audio(duration=0.08, output=target))
            self.assertLess(time.monotonic() - before, 0.4)
            self.assertFalse(target.exists())

    def _stalled_request(self, send_headers, cancel):
        waiting = threading.Event()
        release = threading.Event()

        class Stall(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                if send_headers:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"message":{"content":"partial"}}\n')
                    self.wfile.flush()
                waiting.set()
                release.wait(4)

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Stall) as server:
            threading.Thread(target=server.serve_forever, args=(0.03,), daemon=True).start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/api/chat"
                with patch.object(llm, "OLLAMA_API", url):
                    result = []
                    worker = threading.Thread(target=lambda: result.append(llm.generate_reply("测试")))
                    worker.start()
                    self.assertTrue(waiting.wait(2))
                    time.sleep(0.08)
                    start = time.monotonic()
                    cancel()
                    worker.join(0.6)
                    self.assertFalse(worker.is_alive(), "取消后仍阻塞")
                    self.assertEqual(result, [None])
                    self.assertFalse(llm.history)
                    print(f"取消耗时 {(time.monotonic()-start)*1000:.1f} ms")
            finally:
                release.set()
                server.shutdown()

    def test_esc_before_headers(self):
        self._stalled_request(False, control.cancel)

    def test_esc_during_body(self):
        self._stalled_request(True, control.cancel)

    def test_quit_during_body(self):
        self._stalled_request(True, control.exit)


if __name__ == "__main__":
    unittest.main(verbosity=2)
