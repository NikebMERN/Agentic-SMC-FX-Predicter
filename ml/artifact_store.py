"""S3-compatible object storage for model artifacts (Render multi-instance).

When ARTIFACT_S3_BUCKET is unset, operations are no-ops and the local
filesystem remains the only store (fine for local/dev). On Render, set:

  ARTIFACT_S3_BUCKET=your-bucket
  ARTIFACT_S3_ENDPOINT_URL=https://...   # optional (R2 / MinIO / Spaces)
  ARTIFACT_S3_REGION=auto               # optional
  AWS_ACCESS_KEY_ID=...
  AWS_SECRET_ACCESS_KEY=...
  ARTIFACT_S3_PREFIX=smartflow          # optional key prefix
"""
from __future__ import annotations

import hashlib
import os
from typing import Iterable

from utils.logger import get_logger

log = get_logger("ml.artifact_store")


def artifact_store_enabled() -> bool:
    return bool(os.getenv("ARTIFACT_S3_BUCKET", "").strip())


def _prefix() -> str:
    return (os.getenv("ARTIFACT_S3_PREFIX", "smartflow") or "smartflow").strip().strip("/")


def object_key_for_local_path(local_path: str, *, root: str | None = None) -> str:
    """Map a local model path to a stable object key."""
    from ml.model_registry import MODEL_ROOT, PROJECT_ROOT

    base = os.path.abspath(root or MODEL_ROOT)
    abs_path = os.path.abspath(local_path)
    try:
        rel = os.path.relpath(abs_path, base)
    except ValueError:
        rel = os.path.relpath(abs_path, PROJECT_ROOT)
    rel = rel.replace("\\", "/")
    return f"{_prefix()}/models/{rel}"


def _client():
    try:
        import boto3
    except ImportError as exc:
        raise RuntimeError(
            "ARTIFACT_S3_BUCKET is set but boto3 is not installed"
        ) from exc
    kwargs = {}
    endpoint = os.getenv("ARTIFACT_S3_ENDPOINT_URL", "").strip()
    region = os.getenv("ARTIFACT_S3_REGION", "").strip() or None
    if endpoint:
        kwargs["endpoint_url"] = endpoint
    if region:
        kwargs["region_name"] = region
    return boto3.client("s3", **kwargs)


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def upload_files(local_paths: Iterable[str]) -> dict[str, str]:
    """Upload local files; return {local_path: object_key}."""
    if not artifact_store_enabled():
        return {}
    bucket = os.environ["ARTIFACT_S3_BUCKET"].strip()
    client = _client()
    uploaded: dict[str, str] = {}
    for path in local_paths:
        if not path or not os.path.exists(path):
            continue
        key = object_key_for_local_path(path)
        extra = {"ChecksumSHA256": file_sha256(path)}
        # S3 checksum header expects base64 for some APIs; store hash as metadata instead
        client.upload_file(
            path,
            bucket,
            key,
            ExtraArgs={"Metadata": {"sha256": extra["ChecksumSHA256"]}},
        )
        uploaded[path] = key
        log.info("Uploaded artifact s3://%s/%s", bucket, key)
    return uploaded


def download_file(local_path: str) -> bool:
    """Download object into local_path if missing. Returns True when file exists after."""
    if os.path.exists(local_path):
        return True
    if not artifact_store_enabled():
        return False
    bucket = os.environ["ARTIFACT_S3_BUCKET"].strip()
    key = object_key_for_local_path(local_path)
    client = _client()
    os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
    tmp = f"{local_path}.{os.getpid()}.download"
    try:
        client.download_file(bucket, key, tmp)
        os.replace(tmp, local_path)
        log.info("Downloaded artifact s3://%s/%s → %s", bucket, key, local_path)
        return True
    except Exception as exc:
        log.warning("Artifact download failed for %s (%s): %s", key, local_path, exc)
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        return False


def ensure_local(paths: Iterable[str]) -> list[str]:
    """Ensure each path exists locally (download if needed). Return missing paths."""
    missing = []
    for path in paths:
        if not path:
            continue
        if os.path.exists(path):
            continue
        if not download_file(path):
            missing.append(path)
    return missing
