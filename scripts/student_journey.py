"""Full student journey against the running gateway. Standard library only.

Usage:
    python scripts/student_journey.py              # submit a wrong answer, then the right one
    python scripts/student_journey.py --answer 7   # submit your own answer instead

Exit codes: 0 = journey completed, 1 = a step failed, 2 = no usable response.
"""
import argparse
import http.client
import json
import re
import sys
import uuid
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import Request, urlopen

import demo_client
from demo_client import section, show


def submit(question: object, answer: object, trace_id: str) -> tuple[int, str | None, dict]:
    request = Request(
        urljoin(demo_client.URL, "/submit"), method="POST",
        data=json.dumps({"question": question, "answer": answer}, ensure_ascii=False).encode("utf-8"),
        headers={"X-Trace-Id": trace_id, "Content-Type": "application/json; charset=utf-8"},
    )
    try:
        response = urlopen(request, timeout=demo_client.TIMEOUT_SEC)
    except HTTPError as exc:
        response = exc  # 4xx replies carry a JSON error
    with response:
        body = json.loads(response.read().decode("utf-8"))
        if not isinstance(body, dict):
            raise ValueError(f"HTTP {response.status} with a body that is not a JSON object")
        return response.status, response.headers.get("X-Trace-Id"), body


def solve(question: object) -> int | float | None:
    """Solve a*x + b = c from the question text, as a student would. None if not recognized."""
    match = re.search(r"(-?\d*)x\s*([+-])\s*(\d+)\s*=\s*(-?\d+)\s*$", str(question))
    if match is None:
        return None
    a_text, sign, b, c = match.groups()
    a = int(a_text + "1") if a_text in ("", "-") else int(a_text)
    if a == 0:
        return None
    x = (int(c) - int(sign + b)) / a
    return int(x) if x.is_integer() else x


def run(own_answer: int | float | None, trace_id: str) -> None:
    """Raises AssertionError with a clear message if a step fails."""
    print(f"Trace ID: {trace_id}\n\n1. Fetch the profile and question")
    status, header_trace, body = demo_client.fetch(trace_id)
    downstream, ai = section(body, "downstream"), section(body, "ai")
    check(status == 200 and body.get("degraded") is False, f"gateway is not healthy (HTTP {status})")
    check(header_trace == trace_id == body.get("trace_id"), "trace ID does not match")
    check('"answer"' not in json.dumps(ai), "the answer leaked in /combined")
    student = section(downstream, "student")
    show("Student", f"{student.get('name')} (grade {student.get('grade')})")
    show("Topic", section(downstream, "topic").get("name"))
    show("Difficulty", ai.get("difficulty"))
    show("Question", ai.get("question"))
    show("Hint", ai.get("hint"))

    if own_answer is not None:
        attempts = [(own_answer, None)]
    else:
        solution = solve(ai.get("question"))
        check(solution is not None, "cannot solve this question format; use --answer")
        attempts = [(solution + 1, False), (solution, True)]

    for number, (answer, expected) in enumerate(attempts, start=2):
        print(f"\n{number}. Submit an answer")
        status, header_trace, body = submit(ai["question"], answer, trace_id)
        result = section(body, "result")
        check(status == 200 and body.get("degraded") is False,
              f"not graded (HTTP {status}, {body.get('error') or result.get('error')})")
        check(header_trace == trace_id == body.get("trace_id"), "trace ID does not match")
        check('"answer"' not in json.dumps(body), "the answer leaked in /submit")
        correct = result.get("correct")
        check(isinstance(correct, bool) and expected in (None, correct), f"unexpected grade: {correct}")
        show("Answer", answer)
        show("Correct", "yes" if correct else "no")
        show("Feedback", result.get("feedback"))


def check(passed: bool, message: str) -> None:
    if not passed:
        raise AssertionError(message)


def number(text: str) -> int | float:
    try:
        return int(text)
    except ValueError:
        return float(text)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the student journey from question to feedback.")
    parser.add_argument("--answer", type=number, help="submit this answer instead of the wrong/right pair")
    args = parser.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    trace_id = f"journey-{uuid.uuid4().hex[:8]}"
    try:
        run(args.answer, trace_id)
    except AssertionError as exc:
        print(f"\nFAILED: {exc}")
        return 1
    except (OSError, http.client.HTTPException, ValueError) as exc:
        print(f"\nERROR: no usable response from the gateway: {exc}", file=sys.stderr)
        return 2
    print(f"\nJourney completed. To see it in the logs, search `docker compose logs` for {trace_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
