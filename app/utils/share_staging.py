"""Temporary server-side staging for shares arriving via /api/share (e.g. Apple Shortcuts)."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import time
from typing import Any

from flask import current_app

SHARE_STAGING_TTL_SECONDS = 3600
_SHARE_ID_RE = re.compile(r'^[A-Za-z0-9_-]{16,80}$')


def _staging_root() -> str:
    configured = current_app.config.get('SHARE_STAGING_FOLDER')
    if configured:
        root = str(configured)
    else:
        root = os.path.join(current_app.instance_path, 'share_staging')
    os.makedirs(root, exist_ok=True)
    return root


def _is_valid_share_id(share_id: str) -> bool:
    return bool(share_id and _SHARE_ID_RE.match(share_id))


def _stage_dir(share_id: str) -> str | None:
    if not _is_valid_share_id(share_id):
        return None
    root = os.path.abspath(_staging_root())
    candidate = os.path.abspath(os.path.join(root, share_id))
    if not candidate.startswith(root + os.sep):
        return None
    return candidate


def cleanup_expired_staged_shares(now: float | None = None) -> None:
    """Remove staged share directories whose TTL has expired."""
    current_time = now if now is not None else time.time()
    root = _staging_root()
    try:
        entries = os.listdir(root)
    except OSError:
        return

    for entry in entries:
        entry_dir = os.path.join(root, entry)
        if not os.path.isdir(entry_dir):
            continue
        meta_path = os.path.join(entry_dir, 'meta.json')
        expired = False
        try:
            with open(meta_path, 'r', encoding='utf-8') as fh:
                meta = json.load(fh)
            created_at = float(meta.get('created_at') or 0)
            if current_time - created_at > SHARE_STAGING_TTL_SECONDS:
                expired = True
        except Exception:
            try:
                mtime = os.path.getmtime(entry_dir)
                if current_time - mtime > SHARE_STAGING_TTL_SECONDS:
                    expired = True
            except OSError:
                expired = True
        if expired:
            shutil.rmtree(entry_dir, ignore_errors=True)


def create_staged_share(
    *,
    user_id: int,
    title: str = '',
    url: str = '',
    text: str = '',
    files: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Persist a staged share payload and return its metadata."""
    cleanup_expired_staged_shares()
    share_id = secrets.token_urlsafe(24)
    stage_dir = _stage_dir(share_id)
    assert stage_dir is not None
    os.makedirs(stage_dir, exist_ok=True)

    staged_files: list[dict[str, Any]] = []
    for idx, item in enumerate(files or []):
        raw_bytes: bytes = item['data']
        name = str(item.get('name') or f'shared-file-{idx + 1}')
        content_type = str(item.get('content_type') or 'application/octet-stream')
        stored_name = f'file_{idx}'
        file_path = os.path.join(stage_dir, stored_name)
        with open(file_path, 'wb') as fh:
            fh.write(raw_bytes)
        staged_files.append({
            'index': idx,
            'name': name,
            'stored_name': stored_name,
            'content_type': content_type,
            'size': len(raw_bytes),
        })

    meta = {
        'id': share_id,
        'user_id': int(user_id),
        'created_at': time.time(),
        'title': title,
        'url': url,
        'text': text,
        'files': staged_files,
    }
    meta_path = os.path.join(stage_dir, 'meta.json')
    with open(meta_path, 'w', encoding='utf-8') as fh:
        json.dump(meta, fh, ensure_ascii=False)
    return meta


def get_staged_share(share_id: str, user_id: int) -> dict[str, Any] | None:
    """Return staged share metadata if owned by user_id and not expired."""
    cleanup_expired_staged_shares()
    stage_dir = _stage_dir(share_id)
    if not stage_dir:
        return None
    meta_path = os.path.join(stage_dir, 'meta.json')
    if not os.path.isfile(meta_path):
        return None
    try:
        with open(meta_path, 'r', encoding='utf-8') as fh:
            meta = json.load(fh)
    except Exception:
        return None

    if int(meta.get('user_id') or -1) != int(user_id):
        return None
    created_at = float(meta.get('created_at') or 0)
    if time.time() - created_at > SHARE_STAGING_TTL_SECONDS:
        shutil.rmtree(stage_dir, ignore_errors=True)
        return None
    meta['_stage_dir'] = stage_dir
    return meta


def get_staged_file_info(share_id: str, user_id: int, file_index: int) -> tuple[str, dict[str, Any]] | None:
    """Return (absolute_file_path, file_meta) for a staged file owned by user_id."""
    meta = get_staged_share(share_id, user_id)
    if not meta:
        return None
    files = meta.get('files') or []
    for entry in files:
        if int(entry.get('index', -1)) == int(file_index):
            stored_name = os.path.basename(str(entry.get('stored_name') or ''))
            if not stored_name:
                return None
            file_path = os.path.join(meta['_stage_dir'], stored_name)
            if os.path.isfile(file_path):
                return file_path, entry
            return None
    return None


def delete_staged_share(share_id: str, user_id: int) -> bool:
    """Delete a staged share if owned by user_id."""
    meta = get_staged_share(share_id, user_id)
    if not meta:
        return False
    shutil.rmtree(meta['_stage_dir'], ignore_errors=True)
    return True
