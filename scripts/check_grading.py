"""Offline checks for the answer check, grading and bad input. Standard library only.

Usage:
    python scripts/check_grading.py

Docker is not needed. The service sources are loaded as they are on disk and served on
temporary local ports, so running containers are not involved and no file is changed.

Exit codes: 0 = all checks passed, 1 = a check failed.
"""
import http.client
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
QUESTION = "3x + 5 = 20"

failures = 0


def check(name: str, passed: bool, detail: object = "") -> None:
    global failures
    failures += not passed
    print(f"[{'PASS' if passed else 'FAIL'}] {name}" + ("" if passed else f"  got: {detail}"))


def load(service: str, port: int) -> dict:
    """Run a service's app.py without its final serve_forever() line; returns its globals."""
    source = (ROOT / service / "app.py").read_text(encoding="utf-8")
    serve_line = f'HTTPServer(("0.0.0.0", {port}), Handler).serve_forever()'
    if source.count(serve_line) != 1:
        raise RuntimeError(f"{service}/app.py no longer ends with: {serve_line}")
    module = {"__name__": service}
    exec(compile(source.replace(serve_line, ""), f"{service}/app.py", "exec"), module)
    module["Handler"].log_message = lambda *args: None
    return module


def serve(handler: type) -> int:
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_port


def start_gateway(ai_handler: type, service_b_port: int) -> int:
    gateway = load("service-a", 8000)
    ai_url = f"http://127.0.0.1:{serve(ai_handler)}"
    gateway["AI_SERVICE_URL"] = f"{ai_url}/analyze"
    gateway["GRADE_URL"] = f"{ai_url}/grade"
    gateway["SERVICE_B_URL"] = f"http://127.0.0.1:{service_b_port}/data"
    return serve(gateway["Handler"])


def call(port: int, method: str, path: str, body=None, headers: dict | None = None) -> tuple[int, dict]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        connection.request(method, path, body, {"X-Trace-Id": "check", **(headers or {})})
        response = connection.getresponse()
        raw = response.read()
        return response.status, json.loads(raw) if raw else {}
    finally:
        connection.close()


def check_equations(ai: dict) -> None:
    for question, expected in {
        "פתרו את המשוואה: 3x + 5 = 20": (3, 5, 20),
        "x + 7 = 12": (1, 7, 12),
        "-x - 2 = -5": (-1, -2, -5),
        "2x+3=11": (2, 3, 11),
        # Unsupported formats must be rejected, not misread as a simpler equation
        "0x + 1 = 1": None,
        "5 - 3x + 1 = 2": None,
        "3x + 5 = 20 + x": None,
        "x^2 = 4": None,
        "2(3x + 5 = 20": None,
        "a: −3x + 1 = 2": None,
        "1234567x + 1 = 2": None,
        "": None,
        "3x + 5 = 20.5": None,
    }.items():
        parsed = ai["parse_equation"](question)
        check(f"parse {question!r} -> {expected}", parsed == expected, parsed)

    for question, answer, expected in (
        (QUESTION, 5, True),
        (QUESTION, 5.0, True),
        (QUESTION, 6, False),
        ("10x + 1 = 2", 0.1, True),
        ("2x + 1 = 2", 0.5, True),
        ("5x + 1 = 1", 1e-30, False),  # close to the solution is not the solution
    ):
        solved = ai["answer_solves"](question, answer)
        check(f"{answer} solves {question!r}: {expected}", solved is expected, solved)


def check_wrong_generated_answer(service_b_port: int) -> None:
    ai = load("ai-service", 8002)
    build = ai["build_mock_question"]
    ai["build_mock_question"] = lambda: {**build(), "answer": build()["answer"] + 1}
    status, body = call(start_gateway(ai["Handler"], service_b_port), "GET", "/combined")
    withheld = body.get("ai", {}).get("fallback") is True and "question" not in body["ai"]
    check("wrong generated answer: question withheld, degraded",
          status == 200 and body.get("degraded") is True and withheld, body)


def check_bad_input(gateway: int) -> None:
    def submission(answer: str) -> str:
        return f'{{"question": "{QUESTION}", "answer": {answer}}}'

    for name, body, headers, expected in (
        ("invalid JSON", "{", {}, (400, "invalid_json")),
        ("empty body", "", {}, (400, "invalid_json")),
        ("JSON list", "[]", {}, (400, "invalid_json")),
        ("deeply nested JSON", "[" * 4000, {}, (400, "invalid_json")),
        ("invalid UTF-8", b"\xff", {}, (400, "invalid_json")),
        ("NaN answer", submission("NaN"), {}, (400, "missing_or_invalid_answer")),
        ("huge integer answer", submission("9" * 2000), {}, (400, "missing_or_invalid_answer")),
        ("invalid Unicode question", '{"question": "\\ud800", "answer": 5}', {}, (400, "missing_or_invalid_question")),
        ("invalid Content-Length", None, {"Content-Length": "abc"}, (400, "invalid_content_length")),
        ("oversized body", "x" * 60_000, {}, (413, "body_too_large")),
    ):
        try:
            status, reply = call(gateway, "POST", "/submit", body, headers)
            got = (status, reply.get("error"))
        except (OSError, http.client.HTTPException, ValueError) as exc:
            got = repr(exc)  # e.g. the gateway crashed and dropped the connection
        check(f"{name} -> {expected[0]} {expected[1]}", got == expected, got)

    status, _ = call(gateway, "POST", "/combined", "")
    check("POST /combined -> 404", status == 404, status)


def check_malformed_grade(service_b_port: int) -> None:
    class MalformedGrader(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"gradable": true, "correct": "yes", "feedback": "f"}')

        def log_message(self, *args):
            pass

    status, body = call(start_gateway(MalformedGrader, service_b_port), "POST", "/submit",
                        json.dumps({"question": QUESTION, "answer": 5}))
    result = body.get("result", {})
    check("malformed grading reply: degraded, correct is null",
          status == 200 and body.get("degraded") is True and result.get("correct", "missing") is None, body)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    ai = load("ai-service", 8002)
    service_b_port = serve(load("service-b", 8001)["Handler"])

    print("Equations and answers")
    check_equations(ai)
    print("\nWrong generated answer")
    check_wrong_generated_answer(service_b_port)
    print("\nBad input to POST /submit")
    check_bad_input(start_gateway(ai["Handler"], service_b_port))
    print("\nMalformed reply from ai-service")
    check_malformed_grade(service_b_port)

    print(f"\n{'All checks passed' if not failures else f'{failures} check(s) failed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
