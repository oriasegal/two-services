"""User-journey checks against the running gateway. Standard library only.

Usage:
    python scripts/user_flows.py            # read-only checks
    python scripts/user_flows.py --outage   # also stops and restarts containers

--outage runs `docker compose stop` / `start` on ai-service and then service-b.

Exit codes: 0 = all flows that ran passed, 1 = a flow failed, 2 = gateway unreachable.
"""
import argparse
import http.client
import subprocess
import sys
import time
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import demo_client
from demo_client import section

ROOT = Path(__file__).resolve().parent.parent
REQUEST_ERRORS = (OSError, http.client.HTTPException, ValueError)
SEQUENTIAL_REQUESTS = 5
HEALTHY_BUDGET_SEC = 2.0
# About 12s was measured in Docker: looking up a stopped container adds to the 2s timeout
DEGRADED_BUDGET_SEC = 18.0

run_outages = False
questions_seen: set[str] = set()


def get(trace_id: str | None = None) -> tuple[dict, float]:
    """One student request. Checks what must hold in every mode; returns body and seconds."""
    trace_id = trace_id or f"flow-{uuid.uuid4().hex[:8]}"
    started = time.perf_counter()
    status, header_trace, body = demo_client.fetch(trace_id)
    elapsed = time.perf_counter() - started
    assert status == 200, f"expected HTTP 200, got {status}"
    assert header_trace == trace_id, f"header trace ID {header_trace!r} != {trace_id!r}"
    assert body.get("trace_id") == trace_id, f"body trace ID {body.get('trace_id')!r} != {trace_id!r}"
    assert section(body, "ai"), "ai object is missing"
    assert not has_key(body["ai"], "answer"), "answer leaked in the ai object"
    return body, elapsed


def has_key(value: object, key: str) -> bool:
    if isinstance(value, dict):
        return key in value or any(has_key(v, key) for v in value.values())
    return isinstance(value, list) and any(has_key(v, key) for v in value)


def compose(*args: str) -> None:
    result = subprocess.run(["docker", "compose", *args], cwd=ROOT, timeout=60,
                            capture_output=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError(f"docker compose {' '.join(args)} failed: {result.stderr.strip()}")


@contextmanager
def outage(service: str):
    """Stop one service, and always start it again, even if a check fails."""
    try:
        compose("stop", "--timeout", "2", service)
        yield
    finally:
        try:
            compose("start", service)
        except Exception:
            print(f"\n! Could not restart it. Run: docker compose start {service}")
            raise


def wait_for_recovery() -> bool:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if get()[0].get("degraded") is False:
            return True
        time.sleep(0.5)
    return False


class UserFlows(unittest.TestCase):
    def assert_healthy(self, body: dict) -> None:
        self.assertIs(body.get("degraded"), False, "gateway is degraded; are all services running?")

    def assert_text(self, part: dict, key: str) -> None:
        self.assertTrue(isinstance(part.get(key), str) and part[key].strip(), f"{key} is missing")

    def assert_student(self, body: dict) -> None:
        downstream = section(body, "downstream")
        self.assert_text(section(downstream, "student"), "name")
        self.assert_text(section(downstream, "topic"), "name")
        self.assertIsNotNone(downstream.get("difficulty"), "difficulty is missing")

    def assert_question(self, body: dict) -> None:
        self.assert_text(body["ai"], "question")
        self.assert_text(body["ai"], "hint")

    def test_1_student_gets_question_without_answer(self):
        """Student gets a topic, question and hint, with no answer"""
        body, _ = get()  # get() checks that the answer is absent
        self.assert_healthy(body)
        self.assert_student(body)
        self.assert_question(body)

    def test_2_repeated_requests_stay_distinct_and_fast(self):
        """Repeated requests keep their own trace IDs and stay responsive"""
        trace_ids = [f"flow-{uuid.uuid4().hex[:8]}" for _ in range(SEQUENTIAL_REQUESTS)]
        slowest = 0.0
        for trace_id in trace_ids:
            body, elapsed = get(trace_id)  # get() checks this ID comes back in header and body
            self.assert_healthy(body)
            self.assertEqual(body["ai"].get("trace_id"), trace_id, "ai-service saw another trace ID")
            questions_seen.add(str(body["ai"].get("question")))
            slowest = max(slowest, elapsed)
        print(f"[slowest of {SEQUENTIAL_REQUESTS}: {slowest * 1000:.0f} ms] ", end="")
        self.assertLess(slowest, HEALTHY_BUDGET_SEC)

    def check_outage(self, service: str, failed_part: str, check_working_part) -> None:
        if not run_outages:
            self.skipTest("stops containers; run with --outage")
        self.assert_healthy(get()[0])
        with outage(service):
            body, elapsed = get()
            print(f"[{elapsed:.1f} s] ", end="")
            self.assertIs(body.get("degraded"), True, "degraded should be true")
            self.assertIs(section(body, failed_part).get("fallback"), True, "no fallback object")
            check_working_part(body)
            self.assertLess(elapsed, DEGRADED_BUDGET_SEC)
        self.assertTrue(wait_for_recovery(), f"still degraded after {service} restarted")

    def test_3_ai_service_down(self):
        """ai-service down: clear fallback, student info still shown, then recovery"""
        self.check_outage("ai-service", "ai", self.assert_student)

    def test_4_service_b_down(self):
        """service-b down: clear fallback, question still shown, then recovery"""
        self.check_outage("service-b", "downstream", self.assert_question)


class FlowResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed: set[str] = set()

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed.add(test._testMethodName)

    def getDescription(self, test):
        return test.shortDescription()


def submit_status() -> str:
    """The gateway has no submission endpoint; confirm that it rejects a POST."""
    try:
        with urlopen(Request(demo_client.URL, data=b"", method="POST"), timeout=5) as response:
            return f"HTTP {response.status}"
    except HTTPError as exc:
        with exc:
            return f"HTTP {exc.code}"
    except REQUEST_ERRORS as exc:
        return f"no response: {exc}"


def print_summary(result: FlowResult) -> None:
    skipped = {test._testMethodName for test, _ in result.skipped}
    print("\nWhat a client can do today")
    for name in unittest.defaultTestLoader.getTestCaseNames(UserFlows):
        mark = "YES" if name in result.passed else "not tested" if name in skipped else "FAILED"
        print(f"  [{mark}] {getattr(UserFlows, name).__doc__}")

    print("\nWhat a client cannot do yet (from the current code, not tested unless noted)")
    print(f"  - Submit an answer or get it graded: not implemented (POST /combined: {submit_status()})")
    print("  - Choose a student, topic or difficulty: service-b returns one fixed profile")
    if len(questions_seen) == 1:
        print(f"  - Get a new question: {SEQUENTIAL_REQUESTS} requests all returned the same one")
    print("  - Sign in: there is no authentication")
    print("\nNote: past attempts in downstream.history still include correct_answer.")


def main() -> int:
    global run_outages
    parser = argparse.ArgumentParser(description="Check the student-facing flows of the gateway.")
    parser.add_argument("--outage", action="store_true",
                        help="also stop and restart ai-service and service-b with docker compose")
    run_outages = parser.parse_args().outage

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    try:
        demo_client.fetch("flow-preflight")
    except REQUEST_ERRORS as exc:
        print(f"ERROR: no usable response from {demo_client.URL}: {exc}", file=sys.stderr)
        return 2

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(UserFlows)
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2, resultclass=FlowResult).run(suite)
    print_summary(result)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
