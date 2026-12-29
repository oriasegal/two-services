from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import URLError, HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen
import json
import math
import os
import time
import uuid

SERVICE_B_URL = os.getenv("SERVICE_B_URL", "http://service-b:8001/data")
AI_SERVICE_URL = os.getenv("AI_SERVICE_URL", "http://ai-service:8002/analyze")
GRADE_URL = urljoin(AI_SERVICE_URL, "/grade")
TIMEOUT_SEC = float(os.getenv("REQUEST_TIMEOUT_SEC", "2"))
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "2"))
MIN_DIFFICULTY, MAX_DIFFICULTY = 1, 5
PUBLIC_AI_FIELDS = (
    "trace_id", "source", "question", "hint", "difficulty", "summary", "key_points", "confidence",
)
MAX_BODY_BYTES = 4096
MAX_ANSWER = 1_000_000


def fetch_json_with_retry(url: str, trace_id: str, method: str = "GET", body_obj: dict | None = None,
                          log_step=lambda step, **fields: None):
    attempts = 0
    last_error = None
    target = urlsplit(url).hostname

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
                log_step("call_ok", target=target, attempt=attempts)
                return parsed, None, attempts
        except (URLError, HTTPError, TimeoutError, json.JSONDecodeError) as exc:
            last_error = str(exc).strip("<>")
            reason = f"HTTP_{exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__
            log_step("call_failed", target=target, attempt=attempts, error=reason)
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


def validate_submission(data: object) -> str | None:
    """Return an error code for a bad client request, or None if it is valid."""
    if not isinstance(data, dict):
        return "invalid_json"
    if not isinstance(data.get("question"), str) or not data["question"].strip():
        return "missing_or_invalid_question"
    try:
        data["question"].encode("utf-8")  # JSON can smuggle in lone surrogates, which cannot be forwarded
    except UnicodeEncodeError:
        return "missing_or_invalid_question"
    answer = data.get("answer")
    if type(answer) not in (int, float) or not abs(answer) <= MAX_ANSWER:  # also rejects NaN and infinity
        return "missing_or_invalid_answer"
    return None


def validate_grade_contract(data: object) -> tuple[bool, str | None]:
    if not isinstance(data, dict):
        return False, "grade_response_not_object"
    if not isinstance(data.get("gradable"), bool):
        return False, "missing_or_invalid_gradable"
    if data["gradable"]:
        if not isinstance(data.get("correct"), bool):
            return False, "missing_or_invalid_correct"
        if not isinstance(data.get("feedback"), str) or not data["feedback"].strip():
            return False, "missing_or_invalid_feedback"
    return True, None


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/combined":
            trace_id = self.trace_id = self.headers.get("X-Trace-Id") or str(uuid.uuid4())
            started = time.perf_counter()
            self.log_step("combined_received")

            downstream, b_err, b_attempts = fetch_json_with_retry(
                SERVICE_B_URL, trace_id, method="GET", log_step=self.log_step
            )
            ai_req_body = {
                "trace_id": trace_id,
            }
            if isinstance(downstream, dict):
                for key in ("topic", "difficulty"):
                    if key in downstream:
                        ai_req_body[key] = downstream[key]
            ai_data, ai_err, ai_attempts = fetch_json_with_retry(
                AI_SERVICE_URL, trace_id, method="POST", body_obj=ai_req_body, log_step=self.log_step
            )

            ai_valid, contract_err = validate_ai_contract(ai_data) if ai_data is not None else (False, "no_ai_data")
            self.log_step("contract_checked", target="ai-service", ok=ai_valid)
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

            self.log_step("combined_done", degraded=degraded, latency_ms=latency_ms)
            self._send_json(200, payload, trace_id)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path != "/submit":
            self.send_response(404)
            self.end_headers()
            return

        trace_id = self.trace_id = self.headers.get("X-Trace-Id") or str(uuid.uuid4())
        started = time.perf_counter()
        self.log_step("submit_received")

        submission, status, error = self._read_submission()
        if error:
            self.log_step("submit_rejected", error=error)
            self._send_json(status, {"trace_id": trace_id, "error": error}, trace_id)
            return

        grade, grade_err, attempts = fetch_json_with_retry(
            GRADE_URL, trace_id, method="POST", log_step=self.log_step,
            body_obj={"trace_id": trace_id, "question": submission["question"], "answer": submission["answer"]},
        )
        valid, contract_err = validate_grade_contract(grade) if grade_err is None else (False, None)
        self.log_step("contract_checked", target="ai-service", ok=valid)

        if valid and not grade["gradable"]:
            self.log_step("submit_rejected", error="unsupported_question")
            self._send_json(422, {"trace_id": trace_id, "error": "unsupported_question"}, trace_id)
            return

        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        payload = {
            "trace_id": trace_id,
            "gateway": "service-a",
            "degraded": not valid,
            "latency_ms": latency_ms,
            # Only these fields are public. correct is null when grading failed, never false.
            "result": {"correct": grade["correct"], "feedback": grade["feedback"]} if valid else {
                "fallback": True,
                "service": "ai-service",
                "correct": None,
                "feedback": "לא הצלחנו לבדוק את התשובה כרגע. נסו שוב בעוד רגע.",
                "error": grade_err or contract_err,
                "attempts": attempts,
            },
        }
        self.log_step("submit_done", degraded=not valid, correct=payload["result"]["correct"], latency_ms=latency_ms)
        self._send_json(200, payload, trace_id)

    def _read_submission(self) -> tuple[dict | None, int, str | None]:
        """Return (submission, status, error); error is None when the submission is valid."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0:
            return None, 400, "invalid_content_length"
        if length > MAX_BODY_BYTES:
            self.rfile.read(min(length, 16 * MAX_BODY_BYTES))  # drain, so the client can read the reply
            return None, 413, "body_too_large"
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, RecursionError):
            return None, 400, "invalid_json"
        return data, 400, validate_submission(data)

    def _send_json(self, status: int, payload: dict, trace_id: str):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("X-Trace-Id", trace_id)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_step(self, step: str, **fields):
        pairs = "".join(f" {k}={v if isinstance(v, str) else json.dumps(v)}" for k, v in fields.items())
        self.log_message("%s", f"step={step}{pairs}")

    def log_message(self, format, *args):
        # headers is unset if the request could not be parsed
        headers = getattr(self, "headers", None)
        trace_id = getattr(self, "trace_id", None) or (headers and headers.get("X-Trace-Id")) or "-"
        line = f"[service-a] trace_id={trace_id} {format % args}"
        # The ID is client input: escape it so it cannot forge extra log lines
        print(line.encode("unicode_escape").decode("ascii"))


HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()