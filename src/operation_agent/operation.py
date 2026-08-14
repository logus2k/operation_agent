"""Operation stage — make the deployed service operable: health monitoring + observability.

v1 (agreed scope): HEALTH + UPTIME only, endpoints INJECTED INTO THE APP. The agent writes a generic,
dependency-free `/health` route into the built app's code (mirroring how the Builder writes code),
commits it via reqoach, then VERIFIES it by booting a fresh instance and calling /health (uptime must
tick), and probes the LIVE deployed URL to see whether the running container already serves it. It
publishes `code/operation.manifest.json` — the artifact the Overview's Operation lane reads.

Deliberately generic (no coupling to the app's domain) so it operates ANY app the FACTORY builds.
Metrics/logs and a richer observability stack are explicitly OUT of v1.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

REPOS_ROOT = os.environ.get("PROJECT_REPOS_ROOT", "/app/project-repos")
REQOACH_URL = os.environ.get("REQOACH_URL", "http://localhost:7802").rstrip("/")

# The health/uptime endpoint injected into the built app. Generic and dependency-free: uptime is
# measured from module import (app start). Registered before the app's static "/" mount so it wins.
HEALTH_PY = '''"""Operational health + uptime endpoint — injected by the Operation Agent.

Exposes GET /health for continuous monitoring: liveness plus process uptime (seconds since app start).
Dependency-free and generic — no coupling to the app's domain."""
import time

from fastapi import APIRouter

router = APIRouter(tags=["operations"])
_STARTED = time.time()


@router.get("/health")
def health() -> dict:
    now = time.time()
    return {"status": "ok", "uptime_s": round(now - _STARTED, 1),
            "started_at": _STARTED, "checked_at": now}
'''


def _code_dir(pid: str) -> str:
    return os.path.join(REPOS_ROOT, pid, "code")


def inject_health(code_dir: str, log=print) -> dict:
    """Inject a generic /health (liveness + uptime) endpoint into the built FastAPI app. Idempotent —
    a second run is a no-op. Writes app/operations/health.py and wires its router into main.py BEFORE
    the static '/' mount so the exact path wins over the catch-all."""
    opsdir = os.path.join(code_dir, "app", "operations")
    os.makedirs(opsdir, exist_ok=True)
    open(os.path.join(opsdir, "__init__.py"), "a").close()
    with open(os.path.join(opsdir, "health.py"), "w", encoding="utf-8") as f:
        f.write(HEALTH_PY)
    mainp = os.path.join(code_dir, "main.py")
    src = open(mainp, encoding="utf-8").read()
    if "operations.health" in src:
        log("health endpoint already present in main.py")
        return {"injected": False, "reason": "already present",
                "files": ["app/operations/health.py"]}
    if "app = FastAPI()" not in src:
        raise RuntimeError("could not find `app = FastAPI()` in main.py to wire the health router")
    src = src.replace(
        "app = FastAPI()",
        "from app.operations.health import router as health_router\n\n"
        "app = FastAPI()\napp.include_router(health_router)", 1)
    with open(mainp, "w", encoding="utf-8") as f:
        f.write(src)
    log("injected /health into the app (health.py + main.py wiring)")
    return {"injected": True, "files": ["app/operations/health.py", "main.py"]}


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _wait_http(url: str, timeout: float = 40.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            urllib.request.urlopen(url, timeout=2)
            return True
        except Exception:
            time.sleep(0.5)
    return False


def _verify_injection(code_dir: str, log=print) -> dict:
    """Boot a FRESH instance of the (now-injected) app and call /health twice — confirm it returns 200
    and that uptime ticks up. This proves the injection is valid regardless of the live container's
    state. Output goes to a FILE not a PIPE (an unread pipe fills at 64KB and the app blocks)."""
    port = _free_port()
    logf = open(os.path.join(tempfile.gettempdir(), f"op_verify_{port}.log"), "w+b")
    env = {**os.environ, "PYTHONPATH": code_dir}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port),
         "--log-level", "warning"],
        cwd=code_dir, env=env, stdout=logf, stderr=subprocess.STDOUT)
    try:
        if not _wait_http(f"http://127.0.0.1:{port}/openapi.json", 40):
            return {"verified": False, "reason": "app did not boot"}
        try:
            first = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5))
            time.sleep(1.2)
            second = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5))
        except Exception as e:  # noqa: BLE001
            return {"verified": False, "reason": f"/health error: {type(e).__name__}"}
        ticks = second.get("uptime_s", 0) > first.get("uptime_s", -1)
        log(f"verify: /health ok, uptime {first.get('uptime_s')}s -> {second.get('uptime_s')}s")
        return {"verified": bool(first.get("status") == "ok" and ticks),
                "sample": second, "uptime_ticks": ticks}
    finally:
        try:
            proc.send_signal(signal.SIGTERM); proc.wait(timeout=10)
        except Exception:
            proc.kill()
        try:
            logf.close()
        except Exception:
            pass


def _probe_live(url: str, log=print) -> dict:
    """Probe the LIVE deployed service's /health (if it's already running the injected code)."""
    if not url:
        return {"live_healthy": False, "reason": "no deployed url"}
    health_url = url.rstrip("/") + "/health"
    try:
        with urllib.request.urlopen(health_url, timeout=5) as r:
            body = json.load(r)
        log(f"live /health: up {body.get('uptime_s')}s")
        return {"live_healthy": body.get("status") == "ok", "live": body}
    except Exception as e:  # noqa: BLE001
        return {"live_healthy": False, "reason": f"{type(e).__name__} (needs redeploy to serve /health)"}


def _read_deploy(code_dir: str) -> dict:
    try:
        return json.load(open(os.path.join(code_dir, "deploy.manifest.json")))
    except (OSError, ValueError):
        return {}


def publish(pid: str, message: str, log=print) -> dict:
    """Ask reqoach to commit the code area (the injected health endpoint is real, versioned code)."""
    try:
        body = json.dumps({"area": "code", "agent": "operation", "message": message}).encode()
        req = urllib.request.Request(f"{REQOACH_URL}/repos/{pid}/commit", data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except Exception as e:  # noqa: BLE001 — a commit failure must not fail the operate run
        log(f"reqoach commit skipped: {type(e).__name__}")
        return {}


def operate(pid: str, log=print) -> dict:
    """Make the deployed service operable: inject + commit + verify a /health (uptime) endpoint, probe
    the live service, and publish code/operation.manifest.json. Returns the manifest."""
    code = _code_dir(pid)
    if not os.path.isfile(os.path.join(code, "main.py")):
        raise FileNotFoundError(f"no built app at {code}/main.py — run the Builder/Deploy first")

    inj = inject_health(code, log)
    ver = _verify_injection(code, log)
    dep = _read_deploy(code)
    url = dep.get("url")
    live = _probe_live(url, log)
    commit = publish(pid, "Operation: inject health/uptime monitoring endpoint", log)

    healthy = bool(live.get("live_healthy"))
    manifest = {
        "project_id": pid,
        "url": url, "port": dep.get("port"),
        "endpoints": {"health": "/health"},           # v1: health + uptime only
        "monitoring": {"kind": "health+uptime", "endpoint": "/health",
                       "injected": bool(inj.get("injected") or "already present" in str(inj.get("reason")))},
        "healthy": healthy,
        "uptime_s": (live.get("live") or ver.get("sample") or {}).get("uptime_s"),
        "verified": bool(ver.get("verified")),
        "requires_redeploy": not healthy,             # live container predates the injection until re-deployed
        "checks": [c for c in [live.get("live"), ver.get("sample")] if c],
        "repo": commit,
    }
    try:
        with open(os.path.join(code, "operation.manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)
    except OSError:
        pass
    log(f"operation: /health injected (verified={manifest['verified']}); "
        f"live_healthy={healthy}{' — redeploy to activate' if manifest['requires_redeploy'] else ''}")
    return manifest
