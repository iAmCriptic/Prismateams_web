"""API endpoint for external share clients (e.g. Apple Shortcuts)."""

from __future__ import annotations

import os
import re
from typing import Any

from flask import jsonify, request, url_for
from flask_login import current_user

from app.utils.file_storage_limits import resolve_limits_for_user
from app.utils.private_files import sanitize_files_item_name
from app.utils.share_staging import create_staged_share
from app.utils.upload_policy import is_allowed_upload_filename

_URL_IN_TEXT_RE = re.compile(r'https?://[^\s<>"{}|\\^`\[\]]+', re.IGNORECASE)


def _derive_text_filename(title: str, text: str) -> str:
    base = (title or '').strip()
    if not base:
        first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), '')
        base = first_line[:40]
    cleaned = sanitize_files_item_name(base) if base else ''
    if not cleaned:
        cleaned = 'notiz'
    root, ext = os.path.splitext(cleaned)
    if ext.lower() in ('.txt', '.md'):
        candidate = cleaned
    else:
        candidate = f'{cleaned}.txt'
    if not is_allowed_upload_filename(candidate):
        return 'notiz.txt'
    return candidate


def _is_redundant_file_text(text_val: str, staged_files: list[dict[str, Any]], raw_names: list[str]) -> bool:
    """Return True when text_val only repeats the names/stems of already-staged files.

    Apple Shortcuts coerces shared files/images to their filename or stem when
    filling the ``text`` form field, which would otherwise create a bogus ``.txt``.
    """
    if not text_val or not staged_files:
        return False

    known_names: set[str] = set()
    for candidate in [*(f['name'] for f in staged_files), *raw_names]:
        cleaned = candidate.strip()
        if not cleaned:
            continue
        known_names.add(cleaned.casefold())
        stem = os.path.splitext(cleaned)[0].strip()
        if stem:
            known_names.add(stem.casefold())

    lines = [ln.strip() for ln in text_val.splitlines() if ln.strip()]
    if not lines:
        return False

    for line in lines:
        sanitized = sanitize_files_item_name(line).strip()
        if line.casefold() not in known_names and sanitized.casefold() not in known_names:
            return False
    return True


def register_share_routes(api_bp, require_api_auth):
    """Register /api/share route on the API blueprint."""

    @api_bp.route('/share', methods=['POST'])
    @require_api_auth
    def api_share():
        if getattr(current_user, 'is_guest', False):
            return jsonify({'success': False, 'error': 'Gast-Accounts dürfen keine Inhalte teilen.'}), 403

        json_body = request.get_json(silent=True) if request.is_json else None
        source = json_body if isinstance(json_body, dict) else request.form

        title = str(source.get('title') or '').strip()
        url_val = str(source.get('url') or '').strip()
        text_val = str(source.get('text') or '').strip()

        raw_files = []
        if not request.is_json:
            raw_files.extend(request.files.getlist('file'))
            raw_files.extend(request.files.getlist('files'))

        limits = resolve_limits_for_user(current_user.id)
        max_file_size = int(limits.get('max_file_size') or 0)

        staged_files: list[dict[str, Any]] = []
        raw_names: list[str] = []
        for idx, file_storage in enumerate(raw_files):
            if not file_storage or not (file_storage.filename or '').strip():
                continue
            raw_names.append(file_storage.filename)
            orig_name = sanitize_files_item_name(file_storage.filename) or f'shared-file-{idx + 1}'
            if not is_allowed_upload_filename(orig_name):
                return jsonify({
                    'success': False,
                    'error': f'Dateityp nicht erlaubt: {orig_name}',
                }), 400
            data = file_storage.read()
            if not data and not file_storage.filename:
                continue
            if max_file_size > 0 and len(data) > max_file_size:
                return jsonify({
                    'success': False,
                    'error': f'Datei zu groß: {orig_name}',
                }), 413
            staged_files.append({
                'name': orig_name,
                'content_type': file_storage.mimetype or 'application/octet-stream',
                'data': data,
            })

        # Extract URL from text if no explicit url was provided.
        if not url_val and text_val:
            match = _URL_IN_TEXT_RE.search(text_val)
            if match:
                url_val = match.group(0)
                if text_val == url_val:
                    text_val = ''

        # Pure text (not a link) is converted directly into a text file so it
        # behaves uniformly across Files, Kanban, Events, and Chat.
        # Skip if the text is only the filename/stem echoed by Apple Shortcuts.
        if text_val and _is_redundant_file_text(text_val, staged_files, raw_names):
            text_val = ''

        if text_val:
            text_bytes = text_val.encode('utf-8')
            if max_file_size > 0 and len(text_bytes) > max_file_size:
                return jsonify({
                    'success': False,
                    'error': 'Textinhalt überschreitet das Dateigrößenlimit.',
                }), 413
            staged_files.append({
                'name': _derive_text_filename(title, text_val),
                'content_type': 'text/plain; charset=utf-8',
                'data': text_bytes,
            })
            text_val = ''

        if not staged_files and not url_val and not title:
            return jsonify({
                'success': False,
                'error': 'Keine Dateien, Links oder Texte übermittelt.',
            }), 400

        meta = create_staged_share(
            user_id=current_user.id,
            title=title,
            url=url_val,
            text=text_val,
            files=staged_files,
        )
        share_url = url_for('share_target.index', staged=meta['id'], _external=True)

        return jsonify({
            'success': True,
            'share_id': meta['id'],
            'share_url': share_url,
            'file_count': len(meta['files']),
            'has_url': bool(url_val),
            'message': 'Bereit zum Teilen ✓',
        }), 200
