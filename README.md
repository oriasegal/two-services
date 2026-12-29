# Math Practice Microservices

A small Docker Compose project that is evolving from a resilient service gateway into a middle-school math practice system. A gateway combines a student's profile with a practice question, validates the question's structure, and removes the answer before responding.

All student data and questions are currently **mock data**. No AI provider is connected yet. The services use only the Python 3.12 standard library.

## Architecture

```
                 GET /combined
   Client  ------------------------>  service-a  (gateway, port 8000)
           <------------------------      |
             combined JSON,               |
             answer removed               |
                                          |-- 1. GET /data ------>  service-b   (internal, 8001)
                                          |<- profile, topic, ----
                                          |   difficulty, history
                                          |
                                          |-- 2. POST /analyze -->  ai-service  (internal, 8002)
                                          |   topic, difficulty
                                          |<- question, hint, ----
                                              answer, difficulty
```

1. The client calls `GET /combined`. `service-a` uses the incoming `X-Trace-Id` header or generates a UUID.
2. `service-a` fetches the student data from `service-b`.
3. `service-a` sends the `topic` and `difficulty` to `ai-service`. If `service-b` is unavailable, it makes this call without them.
4. `service-a` validates the AI response, removes non-public fields, and returns the combined JSON.

Only `service-a` is published to the host.

## Services and key files

| Service      | Responsibility                                                     | Endpoints                      | Key file            |
|--------------|--------------------------------------------------------------------|--------------------------------|---------------------|
| `service-a`  | Gateway: aggregation, retries, timeout, validation, fallback       | `GET /combined`                | `service-a/app.py`  |
| `service-b`  | Student profile, topic, difficulty, attempt history (fixture data) | `GET /data`                    | `service-b/app.py`  |
| `ai-service` | Returns one structured question (fixed mock)                       | `POST /analyze`, `GET /health` | `ai-service/app.py` |

| File                 | Purpose                                          |
|----------------------|--------------------------------------------------|
| `docker-compose.yml` | Service definitions, ports, and gateway settings |
| `*/Dockerfile`       | One `python:3.12-slim` image per service         |
| `CLAUDE.md`          | Project context and development rules            |

### Gateway configuration

Set in `docker-compose.yml`:

| Variable              | Value                            | Meaning                                               |
|-----------------------|----------------------------------|-------------------------------------------------------|
| `SERVICE_B_URL`       | `http://service-b:8001/data`     | Student data endpoint                                 |
| `AI_SERVICE_URL`      | `http://ai-service:8002/analyze` | Question endpoint                                     |
| `REQUEST_TIMEOUT_SEC` | `2`                              | Timeout for each attempt, in seconds                  |
| `MAX_RETRIES`         | `2`                              | Retries after the first attempt (3 attempts in total) |

## Design and safety guarantees

- **Schema validation:** an AI response is accepted only if all of these hold:
  - `question`, `hint` and `summary` are non-empty strings
  - `answer` is a finite number
  - `difficulty` is an integer from 1 to 5
  - `key_points` is a list
  - `confidence` is a number from 0 to 1
- **Answer stripping:** AI fields are returned through an allowlist, so `answer` and any unexpected fields are dropped.
- **Trace ID:** `X-Trace-Id` is sent to both internal services and returned in the response header and body.
- **Timeout and retries:** failed calls and invalid JSON are retried, with waits of 0.2 s and then 0.4 s. Responses that fail schema validation are not retried.
- **Fallback:** if a service fails or the AI response is invalid, `/combined` still returns HTTP 200 with `"degraded": true` and a fallback object for the affected part. Clients should check `degraded`, not only the status code.

### Known limits

- Validation covers structure, not mathematical correctness. The gateway does not check that `answer` solves `question`.
- Answer stripping applies to the new question only. `correct_answer` for past attempts remains visible in `downstream.history`.
- There is no authentication.

## Running locally

Requires Docker with Docker Compose, and port 8000 free.

```bash
# Build and start
docker compose up --build -d

# Check container status
docker compose ps

# Stop and remove the containers
docker compose down
```

### Verify

In Windows PowerShell, use `curl.exe` instead of `curl`.

```bash
curl -i -H "X-Trace-Id: demo-123" http://localhost:8000/combined
```

A valid response is HTTP 200 with an `X-Trace-Id: demo-123` header and a body like this (shortened; the actual text values are in Hebrew):

```json
{
  "trace_id": "demo-123",
  "gateway": "service-a",
  "degraded": false,
  "latency_ms": 83.68,
  "downstream": {
    "service": "service-b",
    "student": { "id": "student-001", "name": "...", "grade": 8 },
    "topic": { "id": "linear_equations", "name": "..." },
    "difficulty": 2,
    "history": ["..."]
  },
  "ai": {
    "trace_id": "demo-123",
    "source": "mock",
    "question": "...: 3x + 5 = 20",
    "hint": "...",
    "difficulty": 2,
    "summary": "...",
    "key_points": ["..."],
    "confidence": 0.85
  }
}
```

Check that `degraded` is `false`, the trace ID matches, and `ai` has no `answer` field.

`ai-service` is not published to the host, so check its health from inside the container:

```bash
docker compose exec ai-service python -c "import urllib.request as u; print(u.urlopen('http://localhost:8002/health').read().decode())"
```

### Test the fallback

```bash
docker compose stop ai-service
curl http://localhost:8000/combined
docker compose start ai-service
```

Expect HTTP 200 with `"degraded": true` and `"fallback": true` inside `ai`. The response takes longer because of the retries.

### Logs

```bash
docker compose logs -f
docker compose logs --tail 50 service-b
```

Every request log line includes the trace ID, or `-` if there is none. To follow one request through all three services:

```bash
docker compose logs --no-log-prefix | grep demo-123
```

In PowerShell, use `Select-String "demo-123"` instead of `grep demo-123`. Add `-t` to `docker compose logs` for timestamps.

```
[service-b] trace_id=demo-123 "GET /data HTTP/1.1" 200 -
[ai-service] trace_id=demo-123 "POST /analyze HTTP/1.1" 200 -
[service-a] trace_id=demo-123 "GET /combined HTTP/1.1" 200 -
```

Lines from different services may not appear in time order; use `-t` to compare times. Failed calls to an unavailable service are not logged individually.

## Status

**Working:** the full request flow, schema validation, answer stripping, trace ID propagation, retries, timeout, and fallback.

**Mocked:** one hard-coded student and one fixed linear equation. `ai-service` receives the topic and difficulty but does not use them yet.

**Not implemented:** attempt grading, difficulty adaptation, a real AI provider, persistent storage, and an automated test suite.

## Next steps

1. Generate questions from the topic and difficulty sent to `ai-service`.
2. Add a deterministic check that `answer` solves `question`.
3. Add attempt grading, so students can submit answers without seeing the solution.
4. Add automated tests for validation and fallback.
5. Connect a real AI provider through environment variables, keeping the same contract.
