from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from src.app import _render_app_html, parse_local_changelog, start_app_server


class AppTests(unittest.TestCase):
    def test_offline_html_has_no_external_cdns(self) -> None:
        html_doc = _render_app_html("test-token-123")
        self.assertIn("test-token-123", html_doc)
        self.assertNotIn("https://", html_doc)
        self.assertNotIn("http://", html_doc)
        self.assertIn("<svg", html_doc)

    def test_parse_local_changelog(self) -> None:
        releases = parse_local_changelog(Path(__file__).resolve().parent.parent)
        self.assertGreaterEqual(len(releases), 1)
        self.assertIn("version", releases[0])
        self.assertIn("items", releases[0])

    def test_app_server_token_auth_and_endpoints(self) -> None:
        server, token, shutdown_event = start_app_server(port=0)
        port = int(server.server_address[1])
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{port}"

            # Unauthenticated /api/status must fail with 403
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"{base}/api/status", timeout=5)
            self.assertEqual(ctx.exception.code, 403)

            # Authenticated /api/status succeeds
            req = urllib.request.Request(
                f"{base}/api/status",
                headers={"X-Aestra-Token": token},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                status_data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(status_data["ok"])
            self.assertIn("version", status_data)
            self.assertIn("compilers", status_data)
            self.assertIn("path_diagnosis", status_data)

            # /api/run executes Python code locally
            run_body = json.dumps(
                {
                    "lang": "py",
                    "code": "import sys\nprint(sum(int(x) for x in sys.stdin.read().split()))\n",
                    "stdin": "3 4 5\n",
                }
            ).encode("utf-8")
            run_req = urllib.request.Request(
                f"{base}/api/run",
                data=run_body,
                headers={
                    "Content-Type": "application/json",
                    "X-Aestra-Token": token,
                },
                method="POST",
            )
            with urllib.request.urlopen(run_req, timeout=10) as resp:
                run_data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(run_data["ok"])
            self.assertEqual(run_data["status"], "OK")
            self.assertEqual(run_data["stdout"].strip(), "12")

            # /api/test evaluates multiple testcases
            test_body = json.dumps(
                {
                    "lang": "py",
                    "code": "import sys\nprint(sum(int(x) for x in sys.stdin.read().split()))\n",
                    "cases": [
                        {"name": "c1", "stdin": "1 2\n", "expected": "3\n"},
                        {"name": "c2", "stdin": "10 20\n", "expected": "99\n"},
                    ],
                }
            ).encode("utf-8")
            test_req = urllib.request.Request(
                f"{base}/api/test",
                data=test_body,
                headers={
                    "Content-Type": "application/json",
                    "X-Aestra-Token": token,
                },
                method="POST",
            )
            with urllib.request.urlopen(test_req, timeout=10) as resp:
                test_data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(test_data["ok"])
            self.assertEqual(test_data["passed"], 1)
            self.assertEqual(test_data["total"], 2)
            self.assertEqual(test_data["results"][0]["verdict"], "ACCEPTED")
            self.assertEqual(test_data["results"][1]["verdict"], "WRONG_ANSWER")
        finally:
            shutdown_event.set()
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
