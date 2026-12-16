# tests/test_single_service.py
"""One Render service runs the API, monitors, scheduler and the Telegram bot, exactly once."""
import importlib.util
import pathlib
import threading

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _gunicorn_conf(monkeypatch, single: bool):
    monkeypatch.setenv("SINGLE_SERVICE", "true" if single else "false")
    spec = importlib.util.spec_from_file_location("gconf", ROOT / "deploy" / "gunicorn.conf.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_render_blueprint_is_one_service():
    services = yaml.safe_load((ROOT / "render.yaml").read_text(encoding="utf-8"))["services"]
    assert len(services) == 1
    svc = services[0]
    env = {e["key"]: e for e in svc["envVars"]}
    assert svc["type"] == "web" and svc["numInstances"] == 1
    assert svc["healthCheckPath"] == "/readyz" and "gunicorn" in svc["dockerCommand"]
    assert env["SINGLE_SERVICE"]["value"] == "true"
    assert env["TELEGRAM_BOT_ENABLED"]["value"] == "true"
    assert env["LIVE_TRADING"]["value"] == "false"
    for key in ("DATABASE_URL", "SECRET_KEY", "TELEGRAM_BOT_TOKEN", "OANDA_API_KEY", "ADMIN_PASSWORD"):
        assert env[key]["sync"] is False and "value" not in env[key]


def test_gunicorn_single_service_uses_one_worker_and_no_recycling(monkeypatch):
    single = _gunicorn_conf(monkeypatch, True)
    assert single.workers == 1 and single.max_requests == 0
    multi = _gunicorn_conf(monkeypatch, False)
    assert multi.workers >= 2 and multi.max_requests > 0


def test_background_services_start_once_per_process(monkeypatch):
    import run
    import services.health_monitor as hm
    import services.outcome_monitor as om

    calls = {"outcome": 0, "health": 0, "scheduler": 0, "bot": 0}
    monkeypatch.setattr(om, "start_outcome_monitor", lambda: calls.__setitem__("outcome", calls["outcome"] + 1))
    monkeypatch.setattr(hm, "start_health_monitor", lambda: calls.__setitem__("health", calls["health"] + 1))
    monkeypatch.setattr(run, "start_scheduler", lambda: calls.__setitem__("scheduler", calls["scheduler"] + 1))
    monkeypatch.setattr(run, "start_bot_thread", lambda: calls.__setitem__("bot", calls["bot"] + 1))
    monkeypatch.setattr(run, "_single_service_started", False)
    stop = threading.Event()
    stop.set()  # the platform loop exits right away in the test
    monkeypatch.setattr(run, "_shutdown_event", stop)

    threads = [threading.Thread(target=run.start_single_service_background) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert calls == {"outcome": 1, "health": 1, "scheduler": 1, "bot": 1}


def test_memory_rate_limits_allowed_only_in_single_service(monkeypatch):
    import run

    monkeypatch.setattr("utils.config.APP_ENV", "production")
    monkeypatch.setattr("utils.config.RATELIMIT_STORAGE_URI", "memory://")
    monkeypatch.setenv("SINGLE_SERVICE", "false")
    assert any("memory://" in i for i in run.production_config_issues("all"))
    monkeypatch.setenv("SINGLE_SERVICE", "true")
    assert not any("memory://" in i for i in run.production_config_issues("all"))
