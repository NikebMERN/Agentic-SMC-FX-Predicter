"""Trained model files kept in the database, so they survive a deploy.

Render wipes the service's disk on every deploy or restart. Each file is compressed and
split into rows small enough for TiDB (6 MB per row), and written back to disk the first
time it is needed. Not used when an S3 bucket is configured (ml/artifact_store.py).
"""
from __future__ import annotations

import hashlib
import os
import zlib
from typing import Iterable

from utils.logger import get_logger

log = get_logger("ml.model_files")

PART_BYTES = 1024 * 1024


def _name(path: str) -> str | None:
    """Path below the model folder: the same on every server. None for other files."""
    from ml.model_registry import MODEL_ROOT
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(MODEL_ROOT))
    except ValueError:  # another drive on Windows
        return None
    rel = rel.replace("\\", "/")
    return None if rel.startswith("..") else rel


def save_files(paths: Iterable[str]) -> int:
    """Store the files together: all of them or none. Returns how many were stored."""
    from db.models import ModelFilePart
    from db.session import SessionLocal

    contents: dict[str, bytes] = {}
    for path in paths:
        name = _name(path) if path else None
        if name and name not in contents and os.path.exists(path):
            with open(path, "rb") as fh:
                contents[name] = fh.read()
    if not contents:
        return 0
    db = SessionLocal()
    try:
        db.query(ModelFilePart).filter(ModelFilePart.name.in_(list(contents))).delete(synchronize_session=False)
        for name, raw in contents.items():
            digest = hashlib.sha256(raw).hexdigest()
            packed = zlib.compress(raw)
            for part, start in enumerate(range(0, len(packed), PART_BYTES)):
                db.add(ModelFilePart(name=name, part=part, sha256=digest, data=packed[start:start + PART_BYTES]))
                db.flush()  # one row per statement keeps each packet small
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    return len(contents)


def restore_files(paths: Iterable[str]) -> int:
    """Write stored files that are missing on this disk. Returns how many were restored."""
    wanted = {name: path for path in paths
              if path and not os.path.exists(path) and (name := _name(path))}
    if not wanted:
        return 0
    from db.models import ModelFilePart
    from db.session import SessionLocal

    db = SessionLocal()
    try:
        rows = (db.query(ModelFilePart.name, ModelFilePart.sha256, ModelFilePart.data)
                .filter(ModelFilePart.name.in_(list(wanted)))
                .order_by(ModelFilePart.name, ModelFilePart.part).all())
    finally:
        db.close()
    stored: dict[str, tuple[str, list[bytes]]] = {}
    for name, digest, data in rows:
        stored.setdefault(name, (digest, []))[1].append(data)

    # Check every file before writing any: a model without its calibrator would score wrongly.
    ready: dict[str, bytes] = {}
    for name, (digest, parts) in stored.items():
        raw = zlib.decompress(b"".join(parts))
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError(f"stored model file {name} is damaged")
        ready[wanted[name]] = raw
    # The model itself goes last: its presence is what tells other threads the set is complete.
    for path in sorted(ready, key=lambda p: p.endswith(".joblib") and "cal" not in os.path.basename(p)):
        _write(path, ready[path])
    if ready:
        log.info("Restored %s model file(s) from the database", len(ready))
    return len(ready)


def _write(path: str, raw: bytes) -> None:
    import tempfile
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        os.replace(tmp, path)
    except OSError:
        if os.path.exists(tmp):
            os.remove(tmp)
        if not os.path.exists(path):  # another thread may have restored it first
            raise
