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

NOT_CONFIGURED = (
    "Restart is not set up. SYSTEM_RESTART_WEBHOOK is not configured: on Render, copy the "
    "service's Deploy Hook URL (Settings > Deploy Hook) into SYSTEM_RESTART_WEBHOOK. "
    "On your own computer, start the platform with `python run.py start` (or `dev`) and "
    "restart works without a webhook."
)


def register_local_restart(handler) -> None:
    """run.py registers this when it runs under its own supervisor."""
    global _local_restart_handler
    _local_restart_handler = handler


def restart_capability() -> dict:
    if os.getenv("SYSTEM_RESTART_WEBHOOK", "").strip():
        return {"available": True, "mode": "webhook",
                "detail": "Sends the restart request to the deployment webhook."}
    if _local_restart_handler is not None:
        return {"available": True, "mode": "local",
                "detail": "Local runner: restarts the whole platform (API, Telegram bot, monitors) "
                          "in the same terminal. The site is back in about 10-30 seconds."}
    return {"available": False, "mode": None, "detail": NOT_CONFIGURED}


def request_restart(service: str, requested_by: int) -> dict:
    webhook = os.getenv("SYSTEM_RESTART_WEBHOOK", "").strip()
    if not webhook:
        if _local_restart_handler is not None:
            import threading
            # Let the HTTP response reach the browser before the process restarts.
            threading.Timer(1.5, _local_restart_handler).start()
            return {"ok": True, "status": 202, "mode": "local",
                    "message": "Restarting the whole local platform; back in about 10-30 seconds."}
        return {
            "ok": False,
            "status": 503,
            "error": NOT_CONFIGURED,
        }
    response = requests.post(
        webhook,
        json={"service": service, "requested_by": requested_by, "source": "smartflow-admin"},
        timeout=15,
    )
    return {
        "ok": response.ok,
        "status": 202 if response.ok else 502,
        "provider_status": response.status_code,
    }
