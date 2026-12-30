"""Run: python3 -m unittest discover -s tests   (no network, doesn't touch your clipboard)."""
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import rephrase  # noqa: E402


class FakeGemini(BaseHTTPRequestHandler):
    status = {}  # model -> HTTP error code
    prompts = []

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send(200, {"models": [{"name": "models/gemini-9-flash-lite",
                                     "supportedGenerationMethods": ["generateContent"]}]})

    def do_POST(self):
        model = self.path.split("/models/")[1].split(":")[0]
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if model in self.status:
            return self._send(self.status[model], {"error": {"message": "mock API key problem"}})
        self.prompts.append(body["systemInstruction"]["parts"][0]["text"])
        tagged = body["contents"][0]["parts"][0]["text"].split("\n")
        self._send(200, {"candidates": [{"content": {"parts": [{"text": "\n".join(tagged[1:-1]).upper()}]}}]})


class Flow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGemini)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = tmp.name
        self.copied, self.notes, self.restored = [], [], []
        self.selection = "  hello שלום \n"
        self.tone = "Work"
        FakeGemini.status, FakeGemini.prompts = {}, []
        fake = mock.Mock()
        fake.SelectionError = rephrase.system.SelectionError
        fake.try_lock = rephrase.system.try_lock
        fake.capture_selection = lambda: (self.selection, lambda: self.restored.append(True))
        fake.clipboard_fingerprint = lambda: 1
        fake.set_clipboard = self.copied.append
        fake.notify = lambda title, body="", **kw: self.notes.append(title)
        fake.pick_tone = lambda rows: self.tone
        fake.ask_key = lambda prompt: ""
        for name, value in {
            "system": fake, "CONFIG_DIR": d, "KEY_FILE": os.path.join(d, "api_key"),
            "MODEL_FILE": os.path.join(d, "model"), "TONES_FILE": os.path.join(d, "tones"),
            "LAST_TONE_FILE": os.path.join(d, "last_tone"),
            "API_BASE": f"http://127.0.0.1:{self.server.server_port}",
        }.items():
            patcher = mock.patch.object(rephrase, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"})
        env.start()
        self.addCleanup(env.stop)

    def test_fix_keeps_surrounding_whitespace(self):
        self.assertEqual(rephrase.run("fix"), 0)
        self.assertEqual(self.copied, ["  HELLO שלום \n"])
        self.assertEqual(self.restored, [])

    def test_tone_goes_into_prompt_and_is_remembered(self):
        self.assertEqual(rephrase.run("tone"), 0)
        self.assertIn("professional and polite", FakeGemini.prompts[0])
        self.assertEqual(rephrase.read_file(rephrase.LAST_TONE_FILE), "Work")

    def test_tone_with_braces(self):
        rephrase.save_private(rephrase.TONES_FILE, "Work = like {this}")
        self.assertEqual(rephrase.run("tone"), 0)
        self.assertIn("like {this}", FakeGemini.prompts[0])

    def test_cancel_restores_clipboard(self):
        self.tone = None
        self.assertEqual(rephrase.run("tone"), 0)
        self.assertEqual((self.copied, self.restored), ([], [True]))

    def test_api_key_in_selection_is_not_sent(self):
        self.selection = "AIza" + "x" * 35
        self.assertEqual(rephrase.run("fix"), 1)
        self.assertEqual(FakeGemini.prompts, [])

    def test_falls_back_when_model_is_busy(self):
        FakeGemini.status = {rephrase.DEFAULT_MODEL: 503}
        self.assertEqual(rephrase.run("fix"), 0)

    def test_rejected_saved_key_is_removed(self):
        os.environ["GEMINI_API_KEY"] = ""
        rephrase.save_private(rephrase.KEY_FILE, "bad")
        FakeGemini.status = {rephrase.DEFAULT_MODEL: 403}
        self.assertEqual(rephrase.run("fix"), 1)
        self.assertFalse(os.path.exists(rephrase.KEY_FILE))


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class Windows(unittest.TestCase):
    def test_clipboard_round_trip(self):
        rephrase.system.set_clipboard("héllo שלום\nline 2")
        self.assertEqual(rephrase.system.read_clipboard(), "héllo שלום\r\nline 2")

    def test_hotkeys(self):
        self.assertEqual(rephrase.system.parse_hotkey("ctrl+alt+r"), (3, ord("R")))
        with self.assertRaises(ValueError):
            rephrase.system.parse_hotkey("r")

    def test_popup_closes_itself(self):
        self.assertEqual(rephrase.system.show_toast("title", "body", 300), 0)


if __name__ == "__main__":
    unittest.main()
