from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import URLError, HTTPError
from urllib.request import Request, urlopen
import json
import math
import os
import time
import uuid

SERVICE_B_URL = os.getenv("SERVICE_B_URL", "http://service-b:8001/data")
AI_SERVICE_URL = os.getenv("AI_SERVICE_URL", "http://ai-service:8002/analyze")
TIMEOUT_SEC = float(os.getenv("REQUEST_TIMEOUT_SEC", "2"))
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "2"))
MIN_DIFFICULTY, MAX_DIFFICULTY = 1, 5
PUBLIC_AI_FIELDS = (
    "trace_id", "source", "question", "hint", "difficulty", "summary", "key_points", "confidence",
)


def fetch_json_with_retry(url: str, trace_id: str, method: str = "GET", body_obj: dict | None = None):
    attempts = 0
    last_error = None

    for attempt in range(MAX_RETRIES + 1):
        attempts = attempt + 1
        try:
            data_bytes = None
            headers = {"X-Trace-Id": trace_id}
            if method == "POST":
                payload = body_obj if body_obj is not None else {}
                data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json; charset=utf-8"

            req = Request(url, data=data_bytes, headers=headers, method=method)
            with urlopen(req, timeout=TIMEOUT_SEC) as resp:
                parsed = json.loads(resp.read().decode("utf-8"))
                return parsed, None, attempts
        except (URLError, HTTPError, TimeoutError, json.JSONDecodeError) as exc:
            last_error = str(exc).strip("<>")
            if attempt < MAX_RETRIES:
                time.sleep(0.2 * (2 ** attempt))

    return None, last_error, attempts


def validate_ai_contract(data: object) -> tuple[bool, str | None]:
    if not isinstance(data, dict):
        return False, "ai_response_not_object"
    for field in ("question", "hint"):
        if not isinstance(data.get(field), str) or not data[field].strip():
            return False, f"missing_or_invalid_{field}"
    # type() rather than isinstance(): bool is a subclass of int
    answer = data.get("answer")
    if type(answer) not in (int, float) or (type(answer) is float and not math.isfinite(answer)):
        return False, "missing_or_invalid_answer"
    difficulty = data.get("difficulty")
    if type(difficulty) is not int or not (MIN_DIFFICULTY <= difficulty <= MAX_DIFFICULTY):
        return False, "missing_or_invalid_difficulty"
    if not isinstance(data.get("summary"), str) or not data["summary"].strip():
        return False, "missing_or_invalid_summary"
    if not isinstance(data.get("key_points"), list):
        return False, "missing_or_invalid_key_points"
    confidence = data.get("confidence")
    if not isinstance(confidence, (int, float)) or not (0 <= confidence <= 1):
        return False, "missing_or_invalid_confidence"
    return True, None


def public_ai_view(data: dict) -> dict:
    """Allowlist, so answer (or any unexpected field) never reaches the client."""
    return {key: data[key] for key in PUBLIC_AI_FIELDS if key in data}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/combined":
            trace_id = self.trace_id = self.headers.get("X-Trace-Id") or str(uuid.uuid4())
            started = time.perf_counter()

            downstream, b_err, b_attempts = fetch_json_with_retry(SERVICE_B_URL, trace_id, method="GET")
            ai_req_body = {
                "trace_id": trace_id,
            }
            if isinstance(downstream, dict):
                for key in ("topic", "difficulty"):
                    if key in downstream:
                        ai_req_body[key] = downstream[key]
            ai_data, ai_err, ai_attempts = fetch_json_with_retry(
                AI_SERVICE_URL, trace_id, method="POST", body_obj=ai_req_body
            )

            ai_valid, contract_err = validate_ai_contract(ai_data) if ai_data is not None else (False, "no_ai_data")
            latency_ms = round((time.perf_counter() - started) * 1000, 2)

            degraded = (downstream is None) or (not ai_valid)

            payload = {
                "trace_id": trace_id,
                "gateway": "service-a",
                "degraded": degraded,
                "latency_ms": latency_ms,
                "downstream": downstream if downstream is not None else {
                    "fallback": True,
                    "service": "service-b",
                    "error": b_err,
                    "attempts": b_attempts,
                },
                "ai": public_ai_view(ai_data) if ai_valid else {
                    "fallback": True,
                    "service": "ai-service",
                    "source": "fallback",
                    "summary": "ניתוח זמני מגיבוי עקב כשל או חוזה לא תקין",
                    "key_points": [],
                    "confidence": 0.0,
                    "error": contract_err or ai_err,
                    "attempts": ai_attempts,
                },
            }

            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("X-Trace-Id", trace_id)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        # headers is unset if the request could not be parsed
        headers = getattr(self, "headers", None)
        trace_id = getattr(self, "trace_id", None) or (headers and headers.get("X-Trace-Id")) or "-"
        line = f"[service-a] trace_id={trace_id} {format % args}"
        # The ID is client input: escape it so it cannot forge extra log lines
        print(line.encode("unicode_escape").decode("ascii"))


HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()