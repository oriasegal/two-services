from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import URLError, HTTPError
from urllib.request import urlopen
import json
import os
import time
import uuid

SERVICE_B_URL = os.getenv("SERVICE_B_URL", "http://service-b:8001/data")
TIMEOUT_SEC = float(os.getenv("REQUEST_TIMEOUT_SEC", "2"))
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "2"))


def fetch_downstream(trace_id: str) -> tuple[dict | None, str | None, int]:
    attempts = 0
    last_error = None

    for attempt in range(MAX_RETRIES + 1):
        attempts = attempt + 1
        try:
            with urlopen(SERVICE_B_URL, timeout=TIMEOUT_SEC) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data, None, attempts
        except (URLError, HTTPError, TimeoutError, json.JSONDecodeError) as exc:
            last_error = str(exc)
            if attempt < MAX_RETRIES:
                time.sleep(0.2 * (2 ** attempt))

    return None, last_error, attempts


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/combined":
            trace_id = self.headers.get("X-Trace-Id") or str(uuid.uuid4())
            started = time.perf_counter()

            downstream, err, attempts = fetch_downstream(trace_id)
            latency_ms = round((time.perf_counter() - started) * 1000, 2)

            if downstream is not None:
                payload = {
                    "trace_id": trace_id,
                    "gateway": "service-a",
                    "degraded": False,
                    "attempts": attempts,
                    "latency_ms": latency_ms,
                    "downstream": downstream,
                }
                status = 200
            else:
                payload = {
                    "trace_id": trace_id,
                    "gateway": "service-a",
                    "degraded": True,
                    "attempts": attempts,
                    "latency_ms": latency_ms,
                    "fallback": {"service": "service-b", "message": "נתונים זמניים מגיבוי"},
                    "error": err,
                }
                status = 200

            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("X-Trace-Id", trace_id)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        print(f"[service-a] {format % args}")


HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()