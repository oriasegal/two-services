from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import uuid


def build_mock_question() -> dict:
    """One linear equation, a*x + b = c, with c derived from the known answer."""
    a, b, x = 3, 5, 5
    c = a * x + b
    return {
        "question": f"פתרו את המשוואה: {a}x + {b} = {c}",
        "hint": f"חסרו {b} משני האגפים, ואז חלקו ב-{a}",
        "answer": x,
        "difficulty": 2,
    }


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            self._send_json(200, {"status": "ok", "service": "ai-service", "mode": "mock"})
        else:
            self._send_json(404, {"error": "not_found"})

    def do_POST(self):
        if self.path == "/analyze":
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"

            try:
                req_data = json.loads(raw_body)
            except json.JSONDecodeError:
                self._send_json(400, {"error": "invalid_json"})
                return

            trace_id = self.trace_id = self.headers.get("X-Trace-Id") or req_data.get("trace_id") or str(uuid.uuid4())

            # חוזה JSON קשיח (Mock)
            payload = {
                "trace_id": trace_id,
                "source": "mock",
                **build_mock_question(),
                # summary, key_points, confidence: required by service-a's contract validation
                "summary": "שאלת תרגול במשוואות ליניאריות",
                "key_points": [
                    "בידוד הנעלם",
                    "ביצוע אותה פעולה בשני האגפים",
                ],
                "confidence": 0.85,
            }

            self._send_json(200, payload, trace_id=trace_id)
        else:
            self._send_json(404, {"error": "not_found"})

    def _send_json(self, status: int, payload: dict, trace_id: str | None = None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if trace_id:
            self.send_header("X-Trace-Id", trace_id)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        # headers is unset if the request could not be parsed
        headers = getattr(self, "headers", None)
        trace_id = getattr(self, "trace_id", None) or (headers and headers.get("X-Trace-Id")) or "-"
        line = f"[ai-service] trace_id={trace_id} {format % args}"
        # The ID is client input: escape it so it cannot forge extra log lines
        print(line.encode("unicode_escape").decode("ascii"))


HTTPServer(("0.0.0.0", 8002), Handler).serve_forever()