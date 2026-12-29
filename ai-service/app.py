from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import re
import uuid
from fractions import Fraction

# "a*x + b = c" with integer terms, after an optional "text:" prefix. Anything else is rejected.
EQUATION = re.compile(
    r"(?:[^\dA-Za-z=+\-−*/()^.:]*:)?\s*"
    r"(-?[0-9]{0,6})x\s*([+-])\s*([0-9]{1,6})\s*=\s*(-?[0-9]{1,6})\s*"
)
MAX_ANSWER = 1_000_000


def parse_equation(question: object) -> tuple[int, int, int] | None:
    """Return (a, b, c) for a*x + b = c, or None if the format is not supported."""
    match = EQUATION.fullmatch(question) if isinstance(question, str) else None
    if match is None:
        return None
    a_text, sign, b_text, c_text = match.groups()
    a = int(a_text + "1") if a_text in ("", "-") else int(a_text)
    b = int(sign + b_text)
    return (a, b, int(c_text)) if a != 0 else None


def is_valid_answer(answer: object) -> bool:
    # the range check also rejects NaN and infinity
    return type(answer) in (int, float) and abs(answer) <= MAX_ANSWER


def left_side(equation: tuple[int, int, int], answer: int | float) -> Fraction:
    """Exact value of a*x + b, so decimal answers are not affected by float rounding."""
    a, b, _ = equation
    return a * Fraction(str(answer)) + b


def answer_solves(question: object, answer: object) -> bool:
    equation = parse_equation(question)
    return equation is not None and is_valid_answer(answer) and left_side(equation, answer) == equation[2]


def build_feedback(equation: tuple[int, int, int], answer: int | float, correct: bool) -> str:
    if correct:
        return "נכון! כל הכבוד."
    a, b, c = equation
    shown = f"{answer:.12g}"
    factor = f"({shown})" if answer < 0 else shown
    value = f"{float(left_side(equation, answer)):.12g}"
    sign = "-" if b < 0 else "+"
    return f"לא מדויק: אם מציבים x = {shown} מקבלים {a}·{factor} {sign} {abs(b)} = {value}, ולא {c}. נסו שוב."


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
        if self.path in ("/analyze", "/grade"):
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"

            try:
                req_data = json.loads(raw_body)
            except json.JSONDecodeError:
                self._send_json(400, {"error": "invalid_json"})
                return
            if not isinstance(req_data, dict):
                self._send_json(400, {"error": "invalid_json"})
                return

            trace_id = self.trace_id = self.headers.get("X-Trace-Id") or req_data.get("trace_id") or str(uuid.uuid4())

            if self.path == "/grade":
                self._grade(req_data, trace_id)
                return

            generated = build_mock_question()
            verified = answer_solves(generated["question"], generated["answer"])
            self.log_step("answer_verified", ok=verified)
            if not verified:
                self._send_json(500, {"error": "answer_verification_failed"}, trace_id=trace_id)
                return

            # חוזה JSON קשיח (Mock)
            payload = {
                "trace_id": trace_id,
                "source": "mock",
                **generated,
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

    def _grade(self, req_data: dict, trace_id: str):
        """Grade by substitution only: stateless, and the correct answer is never returned."""
        answer = req_data.get("answer")
        if not is_valid_answer(answer):
            self._send_json(400, {"error": "invalid_answer"}, trace_id=trace_id)
            return

        payload = {"trace_id": trace_id, "gradable": False}
        equation = parse_equation(req_data.get("question"))
        if equation is not None:
            correct = left_side(equation, answer) == equation[2]
            payload.update(gradable=True, correct=correct, feedback=build_feedback(equation, answer, correct))
        self.log_step("attempt_graded", gradable=payload["gradable"], correct=payload.get("correct"))
        self._send_json(200, payload, trace_id=trace_id)

    def _send_json(self, status: int, payload: dict, trace_id: str | None = None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if trace_id:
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
        line = f"[ai-service] trace_id={trace_id} {format % args}"
        # The ID is client input: escape it so it cannot forge extra log lines
        print(line.encode("unicode_escape").decode("ascii"))


HTTPServer(("0.0.0.0", 8002), Handler).serve_forever()