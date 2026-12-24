"""Chunked upload assembly and background job tracking for large backup imports."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB per chunk (safe for reverse proxies & Cloudflare)
STALE_ARTIFACT_AGE_SECONDS = 2 * 60 * 60  # 2 hours
_HEX_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def _uploads_root() -> str:
    root = os.path.join(tempfile.gettempdir(), "prismateams_backup_uploads")
    os.makedirs(root, exist_ok=True)
    return root


def _jobs_root() -> str:
    root = os.path.join(tempfile.gettempdir(), "prismateams_backup_jobs")
    os.makedirs(root, exist_ok=True)
    return root


def _validate_hex_id(value: str) -> str:
    if not isinstance(value, str) or not _HEX_ID_RE.fullmatch(value):
        raise ValueError("Invalid identifier")
    return value


def _write_json_atomic(path: str, data: Dict[str, Any]) -> None:
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp_path, path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _read_json(path: str) -> Optional[Dict[str, Any]]:
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def cleanup_stale_backup_artifacts(max_age_seconds: int = STALE_ARTIFACT_AGE_SECONDS) -> None:
    """Remove abandoned upload directories and finished/stale job files."""
    now = time.time()
    for root in (_uploads_root(), _jobs_root()):
        try:
            for entry in os.scandir(root):
                try:
                    age = now - entry.stat().st_mtime
                    if age < max_age_seconds:
                        continue
                    if entry.is_dir():
                        shutil.rmtree(entry.path, ignore_errors=True)
                    else:
                        os.unlink(entry.path)
                except OSError:
                    pass
        except OSError:
            pass


def init_chunked_upload(
    filename: str,
    total_size: int,
    total_chunks: int,
    scope: str,
    user_id: Optional[int],
) -> Dict[str, Any]:
    """Initialize a chunked .prismateams upload session on disk."""
    cleanup_stale_backup_artifacts()

    clean_name = os.path.basename((filename or "").strip())
    if not clean_name.endswith(".prismateams"):
        raise ValueError("Invalid file extension")
    if not isinstance(total_size, int) or total_size <= 0:
        raise ValueError("Invalid total_size")
    if not isinstance(total_chunks, int) or total_chunks <= 0:
        raise ValueError("Invalid total_chunks")

    upload_id = uuid.uuid4().hex
    upload_dir = os.path.join(_uploads_root(), upload_id)
    os.makedirs(upload_dir, exist_ok=True)

    payload_path = os.path.join(upload_dir, "payload.prismateams")
    with open(payload_path, "wb"):
        pass

    meta = {
        "upload_id": upload_id,
        "filename": clean_name,
        "total_size": total_size,
        "total_chunks": total_chunks,
        "chunk_size": CHUNK_SIZE,
        "received_chunks": [],
        "scope": scope,
        "user_id": user_id,
        "created_at": time.time(),
    }
    _write_json_atomic(os.path.join(upload_dir, "meta.json"), meta)
    return {"upload_id": upload_id, "chunk_size": CHUNK_SIZE}


def _load_upload_meta(upload_id: str, scope: str, user_id: Optional[int]) -> tuple[str, Dict[str, Any]]:
    _validate_hex_id(upload_id)
    upload_dir = os.path.join(_uploads_root(), upload_id)
    meta = _read_json(os.path.join(upload_dir, "meta.json"))
    if not meta:
        raise FileNotFoundError("Upload session not found")
    if meta.get("scope") != scope or meta.get("user_id") != user_id:
        raise PermissionError("Upload session does not belong to current caller")
    return upload_dir, meta


def save_upload_chunk(
    upload_id: str,
    chunk_index: int,
    file_storage: Any,
    scope: str,
    user_id: Optional[int],
) -> Dict[str, Any]:
    """Write a single chunk into the assembled payload file."""
    upload_dir, meta = _load_upload_meta(upload_id, scope, user_id)
    total_chunks = int(meta["total_chunks"])
    chunk_size = int(meta["chunk_size"])
    if chunk_index < 0 or chunk_index >= total_chunks:
        raise ValueError("Invalid chunk_index")

    payload_path = os.path.join(upload_dir, "payload.prismateams")
    mode = "r+b" if os.path.exists(payload_path) else "w+b"
    with open(payload_path, mode) as target:
        target.seek(chunk_index * chunk_size)
        stream = getattr(file_storage, "stream", file_storage)
        while True:
            buf = stream.read(1024 * 1024)
            if not buf:
                break
            target.write(buf)

    received = set(meta.get("received_chunks") or [])
    received.add(chunk_index)
    meta["received_chunks"] = sorted(received)
    _write_json_atomic(os.path.join(upload_dir, "meta.json"), meta)
    return {"ok": True, "chunk_index": chunk_index, "received_count": len(received)}


def complete_chunked_upload(upload_id: str, scope: str, user_id: Optional[int]) -> str:
    """Verify all chunks arrived, move assembled file to a standalone temp path, and clean up upload dir."""
    upload_dir, meta = _load_upload_meta(upload_id, scope, user_id)
    total_chunks = int(meta["total_chunks"])
    received = set(meta.get("received_chunks") or [])
    if len(received) != total_chunks:
        raise ValueError(f"Incomplete upload: {len(received)}/{total_chunks} chunks received")

    payload_path = os.path.join(upload_dir, "payload.prismateams")
    actual_size = os.path.getsize(payload_path)
    expected_size = int(meta["total_size"])
    if actual_size != expected_size:
        raise ValueError(f"Size mismatch: expected {expected_size} bytes, got {actual_size} bytes")

    fd, assembled_path = tempfile.mkstemp(prefix="prismateams_import_", suffix=".prismateams")
    os.close(fd)
    shutil.move(payload_path, assembled_path)
    shutil.rmtree(upload_dir, ignore_errors=True)
    return assembled_path


def _job_path(job_id: str) -> str:
    _validate_hex_id(job_id)
    return os.path.join(_jobs_root(), f"job_{job_id}.json")


def _run_import_job(
    app: Any,
    job_id: str,
    file_path: str,
    categories: List[str],
    user_id: Optional[int],
    reset_2fa: bool,
    scope: str,
) -> None:
    from app.utils.backup import import_backup

    job_file = _job_path(job_id)

    def _update_job(updates: Dict[str, Any]) -> None:
        current = _read_json(job_file) or {
            "job_id": job_id,
            "scope": scope,
            "user_id": user_id,
        }
        current.update(updates)
        current["updated_at"] = time.time()
        _write_json_atomic(job_file, current)

    def _progress(phase: str, done: int, total: int) -> None:
        percent = int(min(99, max(1, round((done / total) * 100)))) if total > 0 else 5
        _update_job({
            "status": "running",
            "phase": phase,
            "done": done,
            "total": total,
            "percent": percent,
        })

    try:
        with app.app_context():
            result = import_backup(
                file_path,
                categories,
                user_id,
                reset_2fa=reset_2fa,
                progress_callback=_progress,
            )
            if result.get("success"):
                _update_job({
                    "status": "completed",
                    "phase": "done",
                    "percent": 100,
                    "imported": result.get("imported", []),
                })
            else:
                _update_job({
                    "status": "failed",
                    "phase": "error",
                    "error": result.get("error") or "Unknown error",
                })
    except Exception as exc:
        try:
            with app.app_context():
                app.logger.error("Background backup import failed: %s", exc, exc_info=True)
        except Exception:
            pass
        _update_job({
            "status": "failed",
            "phase": "error",
            "error": str(exc),
        })
    finally:
        try:
            if os.path.exists(file_path):
                os.unlink(file_path)
        except OSError:
            pass


def start_backup_import_job(
    app: Any,
    file_path: str,
    categories: List[str],
    user_id: Optional[int],
    reset_2fa: bool,
    scope: str,
) -> str:
    """Start a background thread to import the assembled backup file and return job_id."""
    job_id = uuid.uuid4().hex
    _write_json_atomic(_job_path(job_id), {
        "job_id": job_id,
        "scope": scope,
        "user_id": user_id,
        "status": "running",
        "phase": "starting",
        "done": 0,
        "total": 1,
        "percent": 1,
        "created_at": time.time(),
        "updated_at": time.time(),
    })

    thread = threading.Thread(
        target=_run_import_job,
        args=(app, job_id, file_path, list(categories), user_id, bool(reset_2fa), scope),
        daemon=True,
        name=f"backup-import-{job_id[:8]}",
    )
    thread.start()
    return job_id


def get_backup_import_job(job_id: str, scope: str, user_id: Optional[int]) -> Optional[Dict[str, Any]]:
    """Return job status dict if it exists and belongs to the caller."""
    data = _read_json(_job_path(job_id))
    if not data:
        return None
    if data.get("scope") != scope or data.get("user_id") != user_id:
        raise PermissionError("Import job does not belong to current caller")
    return data
