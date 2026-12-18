# utils/client_ip.py
"""The real client IP behind Render / Cloudflare.

Behind a proxy request.remote_addr is the proxy, so every user would share one rate
limit and one "network". Proxy headers are trusted only when TRUST_PROXY_HEADERS is on
(default: on when running on Render, which always sits behind its proxy).
"""
from __future__ import annotations

import ipaddress
import os

from flask import request


def _trust_proxy() -> bool:
    raw = os.getenv("TRUST_PROXY_HEADERS")
    if raw is None:
        return bool(os.getenv("RENDER"))
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _valid(ip: str | None) -> str | None:
    try:
        return str(ipaddress.ip_address((ip or "").strip()))
    except ValueError:
        return None


def client_ip() -> str:
    if _trust_proxy():
        ip = _valid(request.headers.get("CF-Connecting-IP")) or _valid(request.headers.get("True-Client-IP"))
        if ip:
            return ip
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            ip = _valid(forwarded.split(",")[0])
            if ip:
                return ip
    return request.remote_addr or "0.0.0.0"
