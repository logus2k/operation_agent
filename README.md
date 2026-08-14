# operation_agent

The FACTORY's final stage: **Deployment → Operation**. It makes a deployed app *operable* by giving it
health monitoring and observability.

## v1 scope (agreed)

- **Health + uptime only.** No metrics/logs/dashboards yet — those are explicitly out of v1.
- **Endpoints injected into the app.** The agent writes a generic, dependency-free `GET /health` route
  (liveness + process uptime) directly into the built app's code — `app/operations/health.py`, wired
  into `main.py` before the static `/` mount — the same way the Builder writes code. It is committed via
  reqoach (real, versioned code) and works for **any** app the FACTORY builds (no domain coupling).

## What a run does

`POST /projects/{pid}/operation:run`:
1. **Inject** `/health` into `code/` (idempotent — a second run is a no-op).
2. **Verify** by booting a fresh instance of the injected app and polling `/health` twice (uptime must
   tick up) — proves the injection regardless of the live container's state.
3. **Probe** the live deployed URL's `/health` (from `deploy.manifest.json`). If the running container
   predates the injection it 404s → the manifest sets `requires_redeploy: true` (re-run Deploy to
   activate monitoring on the live service).
4. **Publish** `code/operation.manifest.json` — read by the FACTORY Overview's Operation lane.

## Endpoints

- `POST /projects/{pid}/operation:run` → `{job_id}`
- `GET /jobs/{job_id}` → status snapshot (`result` = the operation manifest)
- `GET /health` → the agent's own liveness

## Run

```bash
cd compose && docker compose up -d --build
```

Host-networked on `:7808`; reaches reqoach (`:7802`) and the Analyst relay (`:7803`) on localhost, and
probes the live app on `localhost:<deploy-port>`. Registered on the domain proxy at `/operation/`.

## Manifest shape

```json
{
  "project_id": "...", "url": "http://localhost:8300/", "port": 8300,
  "endpoints": {"health": "/health"},
  "monitoring": {"kind": "health+uptime", "endpoint": "/health", "injected": true},
  "healthy": true, "uptime_s": 12.3, "verified": true, "requires_redeploy": false,
  "checks": [ { "status": "ok", "uptime_s": 12.3, "started_at": 0, "checked_at": 0 } ]
}
```

## Not in v1 (next)

Metrics (request count / latency / error rate), log aggregation, and a real observability stack
(Prometheus/Grafana/Loki). The lane's Release box already names `health · metrics · logs` as the target.
