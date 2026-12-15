"""Validate a final Write before it ends the live CC session."""

import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class ReviewValidator:
    def __init__(self, validator, draft_validator=None):
        self.fatal_error = None
        route = "/" + secrets.token_hex(16)
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                if self.path != route and not (draft_validator and self.path == route + "/draft"):
                    self.send_error(404)
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 500000:
                        raise ValueError(
                            "The result must be a compact JSON manifest, not source code"
                        )
                    value = json.loads(self.rfile.read(length))
                    if not isinstance(value, dict):
                        raise ValueError("Result must be a JSON object")
                    (draft_validator if self.path.endswith("/draft") else validator)(value)
                    response = {"ok": True}
                except Exception as error:
                    from rsi.tool_validation import ValidationEnvironmentError

                    if isinstance(error, ValidationEnvironmentError):
                        owner.fatal_error = error
                    response = {"ok": False, "error": str(error)[:3000]}
                body = json.dumps(response).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}{route}"
        self.draft_url = self.url + "/draft" if draft_validator else None
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
