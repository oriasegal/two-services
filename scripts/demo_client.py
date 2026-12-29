"""Demo client for the math practice gateway. Standard library only.

Usage:
    python scripts/demo_client.py
    python scripts/demo_client.py --expect-degraded   # after: docker compose stop ai-service

Exit codes: 0 = all checks passed, 1 = a check failed, 2 = no usable response.
"""
import argparse
import http.client
import json
import sys
import uuid
from urllib.error import HTTPError
from urllib.request import Request, urlopen

URL = "http://localhost:8000/combined"
# Must exceed the gateway's own worst case: 2 services x 3 attempts x 2s, plus backoff
TIMEOUT_SEC = 20


def fetch(trace_id: str) -> tuple[int, str | None, dict]:
    request = Request(URL, headers={"X-Trace-Id": trace_id})
    try:
        response = urlopen(request, timeout=TIMEOUT_SEC)
    except HTTPError as exc:
        response = exc  # a non-200 reply still has a status and headers to report
    with response:
        raw = response.read().decode("utf-8")
        status, header_trace = response.status, response.headers.get("X-Trace-Id")
    try:
        body = json.loads(raw)
    except ValueError:
        raise ValueError(f"HTTP {status} with a body that is not valid JSON") from None
    if not isinstance(body, dict):
        raise ValueError(f"HTTP {status} with a body that is not a JSON object")
    return status, header_trace, body


def section(body: dict, key: str) -> dict:
    value = body.get(key)
    return value if isinstance(value, dict) else {}


def show(label: str, value: object) -> None:
    print(f"  {label:<12} {'-' if value is None else value}")


def show_fallback(part: dict) -> None:
    print("  ! FALLBACK: this service failed or returned an invalid response")
    show("Error", part.get("error"))
    show("Attempts", part.get("attempts"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Call the gateway and summarize its response.")
    parser.add_argument("--expect-degraded", action="store_true",
                        help="pass only if the gateway reports a degraded (fallback) response")
    args = parser.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Hebrew text on Windows consoles

    trace_id = f"demo-{uuid.uuid4().hex[:8]}"
    try:
        status, header_trace, body = fetch(trace_id)
    except (OSError, http.client.HTTPException, ValueError) as exc:
        print(f"ERROR: no usable response from {URL}: {exc}", file=sys.stderr)
        print("Is the stack running? Try: docker compose ps", file=sys.stderr)
        return 2

    downstream, ai = section(body, "downstream"), section(body, "ai")
    degraded = body.get("degraded")

    print("Response")
    show("HTTP status", status)
    show("Trace ID", trace_id)
    show("Degraded", degraded)
    show("Latency", f"{body.get('latency_ms')} ms")

    print("\nStudent (service-b)")
    if downstream.get("fallback"):
        show_fallback(downstream)
    else:
        student = section(downstream, "student")
        show("Name", student.get("name"))
        show("Grade", student.get("grade"))
        show("Topic", section(downstream, "topic").get("name"))
        show("Difficulty", downstream.get("difficulty"))

    print("\nQuestion (ai-service)")
    if ai.get("fallback"):
        show_fallback(ai)
    else:
        show("Question", ai.get("question"))
        show("Hint", ai.get("hint"))
        print("  Key points")
        for point in ai.get("key_points") or []:
            print(f"    - {point}")

    checks = [
        ("HTTP status is 200", status == 200),
        ("X-Trace-Id header matches", header_trace == trace_id),
        ("trace_id in body matches", body.get("trace_id") == trace_id),
        ("ai object is present and has no 'answer'", bool(ai) and "answer" not in ai),
        (f"degraded is {str(args.expect_degraded).lower()}", degraded is args.expect_degraded),
    ]
    print("\nChecks")
    for label, passed in checks:
        print(f"  [{'PASS' if passed else 'FAIL'}] {label}")

    if degraded is True and not args.expect_degraded:
        print("\nNote: the gateway is in fallback mode. If that is intended, use --expect-degraded.")

    return 0 if all(passed for _, passed in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
