# Project Context: Math Practice Microservices (Middle School)

## Overview
Multi-service Docker Compose project evolving from a resilient two-service gateway into a middle-school math practice system.
- `service-a` (port 8000): Gateway/aggregator. Handles `trace_id`, latency, retries with backoff, timeout, deterministic JSON contract validation, and `degraded` fallback responses.
- `service-b` (internal 8001): Student profile, curriculum topic, current difficulty, and recent attempt history (mock/fixture data for now).
- `ai-service` (internal 8002): Pedagogical engine exposing structured JSON contracts for question generation and attempt grading. Provider-agnostic behind the contract.

## Non-Negotiable Rules
1. Keep `docker-compose.yml` changes minimal and explicit; ask before altering ports, networks, or adding heavy dependencies.
2. Preserve `trace_id` propagation (`X-Trace-Id`) and `degraded` fallback behavior in `service-a`.
3. Never rely solely on LLM output for math correctness: keep deterministic validation/checks where possible and enforce strict JSON schemas.
4. Never commit secrets or `.env` files.
5. Prefer small, reviewable diffs and explain trade-offs concisely.

## Current Stage
- Mock `ai-service` and `service-a` contract validation are working and committed to Git.
- Next focus: enrich domain payloads (middle-school math topics, difficulty adaptation, error diagnostics), then wire a real AI provider via environment variables.