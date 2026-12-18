"""Cross-service health, heartbeat, and guarded restart integration."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone

import requests

_local_heartbeats: dict[str, dict] = {}
HEARTBEAT_TTL_SECONDS = int(os.getenv("SERVICE_HEARTBEAT_TTL_SECONDS", "120"))


def _redis():
    try:
        import redis
        url = os.getenv("REDIS_URL", "").strip()
        return redis.from_url(url, decode_responses=True) if url else None
    except Exception:
        return None


def record_heartbeat(service: str, metadata: dict | None = None) -> None:
    payload = {
        "service": service,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "epoch": time.time(),
        "pid": os.getpid(),
        "metadata": metadata or {},
    }
    _local_heartbeats[service] = payload
    client = _redis()
    if client:
        try:
            client.setex(
                f"smartflow:heartbeat:{service}",
                HEARTBEAT_TTL_SECONDS,
                json.dumps(payload),
            )
        except Exception:
            pass


def redis_health() -> dict:
    client = _redis()
    if not client:
        return {"configured": False, "healthy": False, "detail": "REDIS_URL not configured"}
    try:
        started = time.perf_counter()
        client.ping()
        return {
            "configured": True,
            "healthy": True,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        }
    except Exception as exc:
        return {"configured": True, "healthy": False, "detail": str(exc)[:200]}


def service_heartbeats(services=("api", "ai-worker", "scheduler", "telegram")) -> list[dict]:
    client = _redis()
    now = time.time()
    rows = []
    for service in services:
        payload = None
        if client:
            try:
                raw = client.get(f"smartflow:heartbeat:{service}")
                payload = json.loads(raw) if raw else None
            except Exception:
                payload = None
        payload = payload or _local_heartbeats.get(service)
        age = now - float(payload.get("epoch", 0)) if payload else None
        rows.append({
            "service": service,
            "healthy": age is not None and age <= HEARTBEAT_TTL_SECONDS,
            "age_seconds": round(age, 1) if age is not None else None,
            "last_seen": payload.get("timestamp") if payload else None,
            "pid": payload.get("pid") if payload else None,
            "metadata": payload.get("metadata", {}) if payload else {},
        })
    return rows


def system_resources() -> dict:
    try:
        import psutil
        process = psutil.Process(os.getpid())
        memory = psutil.virtual_memory()
        return {
            "available": True,
            "cpu_percent": psutil.cpu_percent(interval=0.1),
            "ram_percent": memory.percent,
            "ram_used_mb": round(memory.used / 1024 / 1024, 1),
            "ram_total_mb": round(memory.total / 1024 / 1024, 1),
            "process_rss_mb": round(process.memory_info().rss / 1024 / 1024, 1),
            "process_threads": process.num_threads(),
        }
    except Exception as exc:
        return {"available": False, "detail": str(exc)[:200]}


# Exit code the local supervisor in run.py treats as "start me again".
RESTART_EXIT_CODE = 75
_local_restart_handler = None
_gunicorn_worker = False

NOT_CONFIGURED = (
    "Restart is not available in this process. In production it works automatically when "
    "the app runs under gunicorn as one service (SINGLE_SERVICE=true, the Render setup). "
    "Optionally set RENDER_API_KEY for a full container restart, or SYSTEM_RESTART_WEBHOOK "
    "(e.g. a Render Deploy Hook URL) to redeploy instead. On your own computer, start the "
    "platform with `python run.py start` (or `dev`)."
)


def register_local_restart(handler) -> None:
    """run.py registers this when it runs under its own supervisor."""
    global _local_restart_handler
    _local_restart_handler = handler


def register_gunicorn_worker(enabled: bool = True) -> None:
    """deploy/gunicorn.conf.py calls this in the single-service worker: restarting it
    restarts everything (API, Telegram bot, monitors), and gunicorn starts a new one."""
    global _gunicorn_worker
    _gunicorn_worker = enabled


def _render_target() -> tuple[str, str] | None:
    key = os.getenv("RENDER_API_KEY", "").strip()
    service_id = os.getenv("RENDER_SERVICE_ID", "").strip()  # set by Render itself
    return (key, service_id) if key and service_id else None


def restart_capability() -> dict:
    if os.getenv("SYSTEM_RESTART_WEBHOOK", "").strip():
        return {"available": True, "mode": "webhook",
                "detail": "Sends the restart request to the configured webhook (a Render Deploy Hook "
                          "redeploys the service; the site is back in a few minutes)."}
    if _render_target():
        return {"available": True, "mode": "render",
                "detail": "Restarts the Render service through the Render API (a fresh container). "
                          "The site is back in about 1-2 minutes."}
    if _gunicorn_worker:
        return {"available": True, "mode": "worker",
                "detail": "Restarts the app process: API, Telegram bot, monitors and scheduler. "
                          "Gunicorn starts it again at once; the site is back in about 10-30 seconds."}
    if _local_restart_handler is not None:
        return {"available": True, "mode": "local",
                "detail": "Local runner: restarts the whole platform (API, Telegram bot, monitors) "
                          "in the same terminal. The site is back in about 10-30 seconds."}
    return {"available": False, "mode": None, "detail": NOT_CONFIGURED}


def _exit_worker() -> None:
    import signal
    os.kill(os.getpid(), signal.SIGTERM)  # graceful: gunicorn's master starts a new worker


def request_restart(service: str, requested_by: int) -> dict:
    import threading

    webhook = os.getenv("SYSTEM_RESTART_WEBHOOK", "").strip()
    if webhook:
        try:
            response = requests.post(
                webhook,
                json={"service": service, "requested_by": requested_by, "source": "smartflow-admin"},
                timeout=15,
            )
        except requests.RequestException as exc:
            return {"ok": False, "status": 502, "mode": "webhook", "error": f"Restart webhook unreachable: {type(exc).__name__}"}
        if not response.ok:
            return {"ok": False, "status": 502, "mode": "webhook", "provider_status": response.status_code,
                    "error": f"Restart webhook answered HTTP {response.status_code}"}
        return {"ok": True, "status": 202, "mode": "webhook", "provider_status": response.status_code,
                "message": "Restart requested from the deployment webhook."}
    target = _render_target()
    if target:
        key, service_id = target
        try:
            response = requests.post(
                f"https://api.render.com/v1/services/{service_id}/restart",
                headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
                timeout=15,
            )
        except requests.RequestException as exc:
            return {"ok": False, "status": 502, "mode": "render", "error": f"Render API unreachable: {type(exc).__name__}"}
        if not response.ok:
            return {"ok": False, "status": 502, "mode": "render", "provider_status": response.status_code,
                    "error": f"Render API refused the restart (HTTP {response.status_code}); check RENDER_API_KEY"}
        return {"ok": True, "status": 202, "mode": "render",
                "message": "Render is restarting the service; back in about 1-2 minutes."}
    if _gunicorn_worker:
        # Let the HTTP response reach the browser before the process exits.
        threading.Timer(1.5, _exit_worker).start()
        return {"ok": True, "status": 202, "mode": "worker",
                "message": "Restarting the app process; back in about 10-30 seconds."}
    if _local_restart_handler is not None:
        threading.Timer(1.5, _local_restart_handler).start()
        return {"ok": True, "status": 202, "mode": "local",
                "message": "Restarting the whole local platform; back in about 10-30 seconds."}
    return {"ok": False, "status": 503, "mode": None, "error": NOT_CONFIGURED}
