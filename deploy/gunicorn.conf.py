import multiprocessing
import os

bind = f"0.0.0.0:{os.getenv('PORT', '5000')}"
SINGLE_SERVICE = os.getenv("SINGLE_SERVICE", "").strip().lower() in {"1", "true", "yes", "on"}

# Single service: exactly one worker process, so the monitors, scheduler and Telegram bot
# run once (more workers would start duplicate bots and duplicate alerts).
workers = 1 if SINGLE_SERVICE else int(
    os.getenv("WEB_CONCURRENCY", str(min(4, max(2, multiprocessing.cpu_count()))))
)
worker_class = "gthread"
threads = int(os.getenv("GUNICORN_THREADS", "4"))
timeout = int(os.getenv("GUNICORN_TIMEOUT_SECONDS", "120"))
graceful_timeout = int(os.getenv("GUNICORN_GRACEFUL_TIMEOUT_SECONDS", "45"))
keepalive = 5
# Recycling the worker would also restart the bot and monitors: off in single-service mode.
max_requests = 0 if SINGLE_SERVICE else int(os.getenv("GUNICORN_MAX_REQUESTS", "2000"))
max_requests_jitter = 200
accesslog = "-"
errorlog = "-"
capture_output = True


def post_worker_init(worker):
    """Single service: start the background services inside the one worker process."""
    if SINGLE_SERVICE:
        from run import start_single_service_background
        start_single_service_background()
        # Admin "Restart platform": this worker exits and the master starts a fresh one.
        from services.runtime_monitor import register_gunicorn_worker
        register_gunicorn_worker()


def worker_exit(server, worker):
    if SINGLE_SERVICE:
        try:
            from run import stop_single_service_background
            stop_single_service_background()
        except Exception:
            pass
