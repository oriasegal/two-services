from http.server import BaseHTTPRequestHandler, HTTPServer
import json

# Fixture data (mock) until a real student store exists
STUDENT_DATA = {
    "service": "service-b",
    "student": {"id": "student-001", "name": "נועה", "grade": 8},
    "topic": {"id": "linear_equations", "name": "משוואות ליניאריות"},
    "difficulty": 2,
    "history": [
        {"question": "x + 7 = 12", "student_answer": 5, "correct_answer": 5, "is_correct": True, "difficulty": 1},
        {"question": "2x = 14", "student_answer": 7, "correct_answer": 7, "is_correct": True, "difficulty": 1},
        {"question": "2x + 3 = 11", "student_answer": 7, "correct_answer": 4, "is_correct": False, "difficulty": 2},
    ],
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/data":
            self.log_step("profile_served", topic=STUDENT_DATA["topic"]["id"], difficulty=STUDENT_DATA["difficulty"])
            body = json.dumps(STUDENT_DATA, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_step(self, step: str, **fields):
        pairs = "".join(f" {k}={v if isinstance(v, str) else json.dumps(v)}" for k, v in fields.items())
        self.log_message("%s", f"step={step}{pairs}")

    def log_message(self, format, *args):
        # headers is unset if the request could not be parsed
        headers = getattr(self, "headers", None)
        trace_id = (headers and headers.get("X-Trace-Id")) or "-"
        line = f"[service-b] trace_id={trace_id} {format % args}"
        # The ID is client input: escape it so it cannot forge extra log lines
        print(line.encode("unicode_escape").decode("ascii"))

HTTPServer(("0.0.0.0", 8001), Handler).serve_forever()