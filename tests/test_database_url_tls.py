"""DATABASE_URL -> TLS mode: hosted MySQL (TiDB Cloud) must never connect unencrypted."""
import pytest

from utils.config import _normalize_database_url

TIDB = "mysql://u:p@gateway01.us-west-2.prod.aws.tidbcloud.com:4000/fx_ai"


@pytest.fixture(autouse=True)
def _no_env_mode(monkeypatch):
    monkeypatch.delenv("DATABASE_SSL_MODE", raising=False)


def test_tidb_url_without_params_gets_tls():
    url, mode = _normalize_database_url(TIDB)
    assert url.startswith("mysql+pymysql://")
    assert mode == "verify-identity"


def test_explicit_ssl_mode_is_kept_and_stripped():
    url, mode = _normalize_database_url(TIDB + "?ssl-mode=REQUIRED")
    assert mode == "required"
    assert "ssl" not in url


def test_tidb_console_style_params_are_mapped():
    url, mode = _normalize_database_url(
        TIDB + "?ssl_ca=/etc/ssl/cert.pem&ssl_verify_cert=true&ssl_verify_identity=true"
    )
    assert mode == "verify-identity"
    assert "ssl" not in url


def test_env_var_overrides(monkeypatch):
    monkeypatch.setenv("DATABASE_SSL_MODE", "verify-ca")
    assert _normalize_database_url(TIDB)[1] == "verify-ca"


def test_local_mysql_unchanged():
    url, mode = _normalize_database_url("mysql+pymysql://root@localhost:3306/fx_ai?charset=utf8mb4")
    assert mode is None
    assert url.endswith("?charset=utf8mb4")
