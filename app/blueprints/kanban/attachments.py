from __future__ import annotations

import mimetypes
import os
import uuid
from flask import (
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename
from app import db, limiter
from app.models.kanban import KanbanAttachment, KanbanBoard
from app.utils.access_control import check_module_access
from app.utils.kanban_access import can_edit_board, can_manage_board, can_view_board, is_kanban_module_enabled
from app.utils.onlyoffice import (
    is_onlyoffice_enabled,
    is_onlyoffice_file_type,
    get_onlyoffice_document_server_url,
)
from app.utils.public_share import get_share_by_token, share_is_expired
from app.blueprints.kanban._bp import kanban_bp
from app.blueprints.kanban.helpers import (
    _actor_user_id,
    _cleanup_unreferenced_kanban_files,
    _emit_board,
    _enqueue_kanban_notify,
    _log_activity,
    _require_card_edit,
    _serialize_attachment,
    _serialize_card_detail,
    _share_auth_digest,
    _share_guest_ok,
    _share_token_from_request,
    _upload_root,
    login_or_share_required,
)

def _fetch_url_title(raw_url: str, timeout: float = 3.5) -> str | None:
    import html
    import re
    from urllib.parse import urlparse, unquote

    parsed = urlparse(raw_url)
    if not parsed.scheme or not parsed.netloc:
        if not raw_url.startswith('/'):
            return None

    try:
        from flask_login import current_user as _cu
        from app.utils.portal_links import is_portal_url, resolve_portal_link

        if is_portal_url(raw_url):
            user = _cu if _cu and getattr(_cu, 'is_authenticated', False) else None
            resolved = resolve_portal_link(raw_url, user=user)
            if resolved and resolved.get('access') and resolved.get('title'):
                return resolved['title'][:250]
            return None
    except Exception:
        pass

    try:
        import requests
        from urllib.parse import urljoin
        from app.utils.link_preview import is_public_http_url

        if not is_public_http_url(raw_url):
            raise ValueError('Blocked non-public URL')

        headers = {
            'User-Agent': (
                'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
            ),
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7',
        }
        current_url = raw_url
        resp = None
        for _ in range(5):
            resp = requests.get(current_url, headers=headers, timeout=timeout, stream=True, allow_redirects=False)
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get('Location')
                resp.close()
                if not loc:
                    break
                next_url = urljoin(current_url, loc)
                if not is_public_http_url(next_url):
                    raise ValueError('Blocked redirect to non-public URL')
                current_url = next_url
                continue
            break
        if resp is None or resp.status_code >= 400:
            if resp is not None:
                resp.close()
            raise ValueError('HTTP error')
        try:
            content_type = resp.headers.get('Content-Type', '').lower()
            if 'html' in content_type or not content_type:
                chunk = next(resp.iter_content(chunk_size=65536), b'')
                encoding = resp.encoding or 'utf-8'
                try:
                    html_text = chunk.decode(encoding, errors='replace')
                except Exception:
                    html_text = chunk.decode('utf-8', errors='replace')

                m = re.search(r'<title[^>]*>(.*?)</title>', html_text, re.IGNORECASE | re.DOTALL)
                if m:
                    title = html.unescape(m.group(1)).strip()
                    title = re.sub(r'\s+', ' ', title).strip()
                    if title:
                        return title[:250]
        finally:
            resp.close()
    except Exception:
        pass

    try:
        segments = [s for s in parsed.path.strip('/').split('/') if s]
        if segments:
            clean_seg = unquote(segments[-1]).replace('_', ' ').replace('-', ' ').strip()
            if clean_seg:
                return f"{clean_seg} ({parsed.netloc})"
        return parsed.netloc
    except Exception:
        return None


@kanban_bp.route('/api/fetch-url-title', methods=['GET', 'POST'])
@login_or_share_required
def api_fetch_url_title():
    if not current_user.is_authenticated:
        token = _share_token_from_request()
        share = get_share_by_token(token) if token else None
        if (
            not share
            or share.resource_type != 'kanban_board'
            or share_is_expired(share)
            or (share.password_hash and not _share_guest_ok(token))
        ):
            return jsonify({'error': 'Unauthorized'}), 401
    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        raw_url = (data.get('url') or '').strip()
    else:
        raw_url = (request.args.get('url') or '').strip()
    if not raw_url:
        return jsonify({'error': 'URL required'}), 400
    if not raw_url.startswith(('http://', 'https://', '/')):
        raw_url = 'https://' + raw_url
    title = _fetch_url_title(raw_url)
    return jsonify({'title': title or ''})


@kanban_bp.route('/api/portal-files', methods=['GET'])
@login_required
@check_module_access('module_kanban')
def api_portal_files():
    if not is_kanban_module_enabled():
        return jsonify({'error': 'Forbidden', 'code': 'module_disabled'}), 403
    from sqlalchemy import or_
    from sqlalchemy.orm import joinedload
    from app.models.file import File, Folder
    from app.utils.nextcloud_settings import is_nextcloud_active
    from app.utils.private_files import can_view_file, can_view_folder

    q = (request.args.get('q') or '').strip()
    folder_id_raw = request.args.get('folder_id')
    folder_id = None
    if folder_id_raw is not None and str(folder_id_raw).strip() != '':
        try:
            folder_id = int(folder_id_raw)
        except (TypeError, ValueError):
            return jsonify({'error': 'Invalid folder_id'}), 400

    current_folder = None
    if not q and folder_id is not None:
        current_folder = Folder.query.options(joinedload(Folder.parent)).filter_by(
            id=folder_id,
            deleted_at=None,
        ).first()
        if not current_folder or current_folder.is_personal_root or current_folder.is_team_root:
            return jsonify({'error': 'Folder not found'}), 404
        if not can_view_folder(current_folder, current_user):
            return jsonify({'error': 'Forbidden'}), 403

    if is_nextcloud_active():
        try:
            if current_folder is not None and getattr(current_folder, 'storage_backend', 'local') == 'nextcloud':
                from app.utils.nextcloud_storage import sync_folder_children
                sync_folder_children(current_folder, user_id=current_user.id)
            else:
                from app.utils.nextcloud_storage import sync_accessible_nextcloud_files
                sync_accessible_nextcloud_files(current_user, max_seconds=2.5)
        except Exception:
            pass

    def _serialize_folder(fld):
        parent_name = None
        if fld.parent and not fld.parent.is_personal_root:
            if not fld.parent.is_team_root or q or folder_id is None:
                parent_name = fld.parent.name
        return {
            'id': fld.id,
            'name': fld.name,
            'space': fld.space,
            'parent_name': parent_name,
            'color': fld.color,
        }

    def _serialize_file(f):
        folder_name = None
        if f.folder and not f.folder.is_personal_root and not f.folder.is_team_root:
            folder_name = f.folder.name
        elif f.folder and f.folder.is_team_root:
            folder_name = f.folder.name
        return {
            'id': f.id,
            'name': f.name,
            'space': f.space,
            'folder_name': folder_name,
        }

    breadcrumbs = []
    parent_folder_id = None
    current_folder_payload = None

    if q:
        folder_candidates = (
            Folder.query
            .options(joinedload(Folder.parent))
            .filter(
                Folder.deleted_at.is_(None),
                Folder.is_personal_root.is_(False),
                Folder.is_team_root.is_(False),
                Folder.name.ilike(f'%{q}%'),
            )
            .order_by(Folder.updated_at.desc(), Folder.id.desc())
            .limit(100)
            .all()
        )
        candidates = (
            File.query
            .options(joinedload(File.folder))
            .filter(
                File.deleted_at.is_(None),
                File.is_current.is_(True),
                File.name.ilike(f'%{q}%'),
            )
            .order_by(File.updated_at.desc(), File.id.desc())
            .limit(200)
            .all()
        )
        folder_limit = 25
        file_limit = 50
    elif current_folder is not None:
        current_folder_payload = _serialize_folder(current_folder)
        node = current_folder
        seen = set()
        chain = []
        while node is not None and node.id not in seen:
            seen.add(node.id)
            if node.deleted_at is not None or node.is_personal_root or node.is_team_root:
                break
            if not can_view_folder(node, current_user):
                break
            chain.append({'id': node.id, 'name': node.name})
            node = node.parent
        chain.reverse()
        breadcrumbs = chain
        if len(chain) >= 2:
            parent_folder_id = chain[-2]['id']

        folder_candidates = (
            Folder.query
            .options(joinedload(Folder.parent))
            .filter(
                Folder.deleted_at.is_(None),
                Folder.is_personal_root.is_(False),
                Folder.is_team_root.is_(False),
                Folder.parent_id == current_folder.id,
            )
            .order_by(Folder.name.asc(), Folder.id.asc())
            .limit(200)
            .all()
        )
        candidates = (
            File.query
            .options(joinedload(File.folder))
            .filter(
                File.deleted_at.is_(None),
                File.is_current.is_(True),
                File.folder_id == current_folder.id,
            )
            .order_by(File.name.asc(), File.id.asc())
            .limit(200)
            .all()
        )
        folder_limit = 100
        file_limit = 100
    else:
        folder_candidates = (
            Folder.query
            .options(joinedload(Folder.parent))
            .filter(
                Folder.deleted_at.is_(None),
                Folder.is_personal_root.is_(False),
                Folder.is_team_root.is_(False),
                or_(
                    Folder.parent_id.is_(None),
                    Folder.parent.has(or_(Folder.is_personal_root.is_(True), Folder.is_team_root.is_(True))),
                ),
            )
            .order_by(Folder.name.asc(), Folder.id.asc())
            .limit(200)
            .all()
        )
        candidates = (
            File.query
            .options(joinedload(File.folder))
            .filter(
                File.deleted_at.is_(None),
                File.is_current.is_(True),
                or_(
                    File.folder_id.is_(None),
                    File.folder.has(or_(Folder.is_personal_root.is_(True), Folder.is_team_root.is_(True))),
                ),
            )
            .order_by(File.name.asc(), File.id.asc())
            .limit(200)
            .all()
        )
        folder_limit = 100
        file_limit = 100

    folder_results = []
    for fld in folder_candidates:
        if not can_view_folder(fld, current_user):
            continue
        folder_results.append(_serialize_folder(fld))
        if len(folder_results) >= folder_limit:
            break

    results = []
    for f in candidates:
        if not can_view_file(f, current_user):
            continue
        results.append(_serialize_file(f))
        if len(results) >= file_limit:
            break

    return jsonify({
        'success': True,
        'files': results,
        'folders': folder_results,
        'current_folder': current_folder_payload,
        'parent_folder_id': parent_folder_id,
        'breadcrumbs': breadcrumbs,
        'is_search': bool(q),
    })


@kanban_bp.route('/api/cards/<int:card_id>/attachments', methods=['POST'])
@login_or_share_required
def api_upload_attachment(card_id):
    card, err = _require_card_edit(card_id)
    if err:
        return err
    board = card.list.board

    if request.is_json or (request.content_type or '').startswith('application/json'):
        data = request.get_json(silent=True) or {}
        if data.get('portal_file_id') is not None:
            if not current_user or not getattr(current_user, 'is_authenticated', False):
                return jsonify({'error': 'Forbidden'}), 403
            from app.models.file import File
            from app.utils.private_files import can_view_file
            try:
                file_id = int(data.get('portal_file_id'))
            except (TypeError, ValueError):
                return jsonify({'error': 'Invalid portal_file_id'}), 400
            file_obj = File.query.filter_by(id=file_id, deleted_at=None).first_or_404()
            if not can_view_file(file_obj, current_user):
                return jsonify({'error': 'Forbidden'}), 403
            if getattr(file_obj, 'storage_backend', 'local') == 'nextcloud' and file_obj.folder:
                try:
                    from app.utils.nextcloud_storage import sync_folder_children
                    sync_folder_children(file_obj.folder, user_id=current_user.id)
                except Exception:
                    pass
                file_obj = File.query.filter_by(id=file_id, deleted_at=None).first_or_404()
            title = (file_obj.name or f'Datei #{file_obj.id}')[:255]
            att = KanbanAttachment(
                card_id=card.id,
                filename='portal-file',
                original_filename=title,
                mime_type='text/uri-list',
                file_size=file_obj.file_size,
                storage_path='',
                url=f'portal-file://{file_obj.id}',
                uploaded_by=_actor_user_id(board),
            )
            db.session.add(att)
            _log_activity(board.id, 'attachment_added', title, card.id)
            db.session.commit()
            payload = _serialize_card_detail(card, share_token=_share_token_from_request())
            _emit_board(board.id, 'card_updated', payload)
            return jsonify({
                'success': True,
                'card': payload,
                'attachment': _serialize_attachment(att, share_token=_share_token_from_request()),
            }), 201
        if data.get('portal_folder_id') is not None:
            if not current_user or not getattr(current_user, 'is_authenticated', False):
                return jsonify({'error': 'Forbidden'}), 403
            from app.models.file import Folder
            from app.utils.private_files import can_view_folder
            try:
                folder_id = int(data.get('portal_folder_id'))
            except (TypeError, ValueError):
                return jsonify({'error': 'Invalid portal_folder_id'}), 400
            folder_obj = Folder.query.filter_by(id=folder_id, deleted_at=None).first_or_404()
            if not can_view_folder(folder_obj, current_user):
                return jsonify({'error': 'Forbidden'}), 403
            title = (folder_obj.name or f'Ordner #{folder_obj.id}')[:255]
            att = KanbanAttachment(
                card_id=card.id,
                filename='portal-folder',
                original_filename=title,
                mime_type='text/uri-list',
                file_size=None,
                storage_path='',
                url=f'portal-folder://{folder_obj.id}',
                uploaded_by=_actor_user_id(board),
            )
            db.session.add(att)
            _log_activity(board.id, 'attachment_added', title, card.id)
            db.session.commit()
            payload = _serialize_card_detail(card, share_token=_share_token_from_request())
            _emit_board(board.id, 'card_updated', payload)
            return jsonify({
                'success': True,
                'card': payload,
                'attachment': _serialize_attachment(att, share_token=_share_token_from_request()),
            }), 201
        raw_url = (data.get('url') or '').strip()
        if not raw_url:
            return jsonify({'error': 'URL required'}), 400
        if not raw_url.startswith(('http://', 'https://')):
            raw_url = 'https://' + raw_url
        user_title = (data.get('title') or data.get('name') or '').strip()
        if not user_title or user_title == raw_url:
            resolved_title = _fetch_url_title(raw_url)
            title = resolved_title or raw_url
        else:
            title = user_title
        if len(title) > 255:
            title = title[:252] + '…'
        att = KanbanAttachment(
            card_id=card.id,
            filename='link',
            original_filename=title,
            mime_type='text/uri-list',
            file_size=None,
            storage_path='',
            url=raw_url,
            uploaded_by=_actor_user_id(board),
        )
        db.session.add(att)
        _log_activity(board.id, 'attachment_added', title, card.id)
        db.session.commit()
        payload = _serialize_card_detail(card, share_token=_share_token_from_request())
        _emit_board(board.id, 'card_updated', payload)
        _enqueue_kanban_notify(
            board,
            card.id,
            'upload',
            detail=title,
            push_suffix=f'upload:{att.id}',
        )
        return jsonify({
            'success': True,
            'card': payload,
            'attachment': _serialize_attachment(att, share_token=_share_token_from_request()),
        }), 201

    uploaded_files = [
        f for f in (request.files.getlist('files') + request.files.getlist('file'))
        if f and f.filename
    ]
    if not uploaded_files:
        return jsonify({'error': 'No file'}), 400

    from app.utils.upload_scanner import matches_safe_inline_magic, scan_uploaded_file

    # Alle hochgeladenen Dateien vor dem Speichern mit dem Upload-Virenscanner prüfen
    # (Kanban erlaubt bewusst jeden Dateityp, schützt aber beim Upload und Ausliefern)
    for f in uploaded_files:
        scan_res = scan_uploaded_file(f, f.filename, strict_content_match=False)
        if not scan_res.clean:
            return jsonify({
                'error': scan_res.reason or 'Die Datei wurde aus Sicherheitsgründen abgelehnt.',
                'threat': scan_res.threat,
            }), 400

    saved_paths = []
    created_attachments = []
    actor_id = _actor_user_id(board)
    upload_root = _upload_root()

    try:
        for f in uploaded_files:
            original = secure_filename(f.filename) or 'file'
            stored = f'{uuid.uuid4().hex}_{original}'
            path = os.path.join(upload_root, stored)
            f.save(path)
            try:
                os.chmod(path, 0o644)
            except OSError:
                pass
            saved_paths.append(path)
            mime = mimetypes.guess_type(original)[0] or f.mimetype
            att = KanbanAttachment(
                card_id=card.id,
                filename=stored,
                original_filename=original,
                mime_type=mime,
                file_size=os.path.getsize(path),
                storage_path=path,
                uploaded_by=actor_id,
            )
            db.session.add(att)
            created_attachments.append((att, original, mime))
        db.session.flush()
        for att, original, mime in created_attachments:
            safe_mime = (mime or '').split(';', 1)[0].strip().lower()
            if (
                not card.cover_attachment_id
                and safe_mime in _SAFE_INLINE_IMAGE_MIMES
                and matches_safe_inline_magic(att.storage_path, safe_mime)
            ):
                card.cover_attachment_id = att.id
            _log_activity(board.id, 'attachment_added', original, card.id)
        db.session.commit()
    except Exception:
        db.session.rollback()
        for path in saved_paths:
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError:
                pass
        raise

    share_token = _share_token_from_request()
    payload = _serialize_card_detail(card, share_token=share_token)
    _emit_board(board.id, 'card_updated', payload)
    notify_detail = ', '.join(orig for _, orig, _ in created_attachments[:3])
    if len(created_attachments) > 3:
        notify_detail = f'{notify_detail} (+{len(created_attachments) - 3})'
    _enqueue_kanban_notify(
        board,
        card.id,
        'upload',
        detail=notify_detail,
        push_suffix=f'upload:{created_attachments[0][0].id}',
    )
    serialized = [_serialize_attachment(att, share_token=share_token) for att, _, _ in created_attachments]
    return jsonify({
        'success': True,
        'card': payload,
        'attachment': serialized[0],
        'attachments': serialized,
    }), 201


_SAFE_INLINE_IMAGE_MIMES = frozenset({
    'image/png',
    'image/jpeg',
    'image/jpg',
    'image/gif',
    'image/webp',
})


def _resolve_external_or_portal_redirect(att: KanbanAttachment, *, preview: bool = False, is_share: bool = False):
    import re
    raw_url = (att.url or '').strip()
    portal_match = re.match(r'^portal-file://(\d+)$', raw_url)
    if portal_match:
        if is_share:
            return jsonify({'error': 'Forbidden'}), 403
        file_id = int(portal_match.group(1))
        endpoint = 'files.view_file' if preview else 'files.download_file'
        return redirect(url_for(endpoint, file_id=file_id))
    folder_match = re.match(r'^portal-folder://(\d+)$', raw_url)
    if folder_match:
        if is_share:
            return jsonify({'error': 'Forbidden'}), 403
        folder_id = int(folder_match.group(1))
        return redirect(url_for('files.browse_folder', folder_id=folder_id))
    abort(404)


def _send_attachment_preview(att: KanbanAttachment):
    from app.utils.upload_scanner import matches_safe_inline_magic

    name = att.original_filename or att.filename or 'download'
    guessed = mimetypes.guess_type(name)[0]
    mime = (guessed or att.mime_type or 'application/octet-stream').split(';', 1)[0].strip().lower()
    if (mime in _SAFE_INLINE_IMAGE_MIMES or mime == 'application/pdf') and matches_safe_inline_magic(
        att.storage_path, mime
    ):
        resp = send_file(att.storage_path, mimetype=mime, as_attachment=False)
        resp.headers['Content-Security-Policy'] = 'sandbox'
    else:
        resp = send_file(
            att.storage_path,
            mimetype='application/octet-stream',
            as_attachment=True,
            download_name=name,
        )
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    return resp


@kanban_bp.route('/attachments/<int:attachment_id>/download')
@login_required
@check_module_access('module_kanban')
def download_attachment(attachment_id):
    att = KanbanAttachment.query.get_or_404(attachment_id)
    board = att.card.list.board
    if board.closed_at and not can_manage_board(current_user, board):
        abort(404)
    if not can_view_board(current_user, board):
        abort(404)
    if att.url and not att.storage_path:
        return _resolve_external_or_portal_redirect(att, preview=False, is_share=False)
    if not att.storage_path or not os.path.isfile(att.storage_path):
        abort(404)
    resp = send_file(att.storage_path, as_attachment=True, download_name=att.original_filename or att.filename)
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    return resp


def _kanban_oo_cors(payload, status_code=200):
    response = jsonify(payload)
    onlyoffice_url = get_onlyoffice_document_server_url()
    if onlyoffice_url.startswith('http'):
        from urllib.parse import urlparse
        parsed = urlparse(onlyoffice_url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        response.headers['Access-Control-Allow-Origin'] = origin
        response.headers['Access-Control-Allow-Methods'] = 'GET, HEAD, POST, OPTIONS'
        response.headers['Access-Control-Allow-Headers'] = 'Content-Type, Authorization'
        response.headers['Access-Control-Allow-Credentials'] = 'true'
    return response, status_code


@kanban_bp.route('/attachments/<int:attachment_id>/edit-onlyoffice')
@kanban_bp.route('/attachments/<int:attachment_id>/edit-eurooffice')
@login_required
@check_module_access('module_kanban')
def edit_onlyoffice(attachment_id):
    from types import SimpleNamespace
    from urllib.parse import quote
    import logging

    from app.utils.i18n import get_current_language
    from app.utils.onlyoffice import (
        get_onlyoffice_document_type,
        get_onlyoffice_file_type,
        generate_onlyoffice_access_token,
        generate_onlyoffice_token,
        build_onlyoffice_document_key,
    )

    if not is_onlyoffice_enabled():
        flash('Euro-Office ist nicht aktiviert.', 'warning')
        return redirect(url_for('kanban.index'))

    att = KanbanAttachment.query.get_or_404(attachment_id)
    card = att.card
    board = card.list.board
    if board.closed_at and not can_manage_board(current_user, board):
        abort(404)
    if not can_view_board(current_user, board):
        abort(404)
    if att.url or not att.storage_path or not os.path.isfile(att.storage_path):
        flash('Datei nicht gefunden.', 'danger')
        return redirect(url_for('kanban.board', board_id=board.public_id or board.id, card=card.id))

    can_edit = can_edit_board(current_user, board)
    name = att.original_filename or att.filename or 'Dokument'
    file_ext = os.path.splitext(name)[1].lower()
    if not is_onlyoffice_file_type(file_ext):
        flash('Dieser Dateityp wird von Euro-Office nicht unterstützt.', 'warning')
        return redirect(url_for('kanban.board', board_id=board.public_id or board.id, card=card.id))

    document_type = get_onlyoffice_document_type(file_ext)
    file_type = get_onlyoffice_file_type(file_ext)
    document_key = build_onlyoffice_document_key(
        'kanban_att', att.id, att.file_size or 0, att.storage_path
    )
    access_token = generate_onlyoffice_access_token(att.id, current_user.id)

    public_url = (current_app.config.get('ONLYOFFICE_PUBLIC_URL') or '').strip()
    if public_url:
        public_url = public_url.rstrip('/')
        base_url = url_for('kanban.onlyoffice_document', attachment_id=att.id)
        document_url = f"{public_url}{base_url}?token={quote(access_token, safe='')}"
        callback_url = f"{public_url}{url_for('kanban.onlyoffice_callback', attachment_id=att.id)}"
    else:
        base_url = url_for('kanban.onlyoffice_document', attachment_id=att.id, _external=True)
        document_url = f"{base_url}?token={quote(access_token, safe='')}"
        callback_url = url_for('kanban.onlyoffice_callback', attachment_id=att.id, _external=True)

    onlyoffice_url = get_onlyoffice_document_server_url()
    if onlyoffice_url.startswith('http'):
        api_url = f"{onlyoffice_url.rstrip('/')}/web-apps/apps/api/documents/api.js"
    else:
        if not onlyoffice_url.startswith('/'):
            onlyoffice_url = '/' + onlyoffice_url
        onlyoffice_url = onlyoffice_url.rstrip('/')
        api_url = f"{request.scheme}://{request.host}{onlyoffice_url}/web-apps/apps/api/documents/api.js"

    user_image = None
    if getattr(current_user, 'profile_picture', None):
        try:
            user_image = url_for('settings.profile_picture', filename=current_user.profile_picture, _external=True)
        except Exception:
            user_image = None

    editor_config = {
        "document": {
            "fileType": file_type,
            "key": document_key,
            "title": name,
            "url": document_url,
        },
        "documentType": document_type,
        "editorConfig": {
            "callbackUrl": callback_url,
            "mode": "edit" if can_edit else "view",
            "user": {
                "id": str(current_user.id),
                "name": current_user.full_name or current_user.email,
            },
            "customization": {
                "uiTheme": (
                    "theme-contrast-dark"
                    if getattr(current_user, "oled_mode", False)
                    else ("theme-dark" if getattr(current_user, "dark_mode", False) else "theme-classic-light")
                )
            },
        },
    }
    if user_image:
        editor_config["editorConfig"]["user"]["image"] = user_image

    token = generate_onlyoffice_token(editor_config)
    return_url = url_for('kanban.board', board_id=board.public_id or board.id, card=card.id)
    file_proxy = SimpleNamespace(
        id=att.id,
        name=name,
        created_at=att.created_at,
        updated_at=att.created_at,
        folder_id=None,
        uploader=att.uploader,
    )

    logging.info("Kanban OnlyOffice document_url=%s callback=%s", document_url, callback_url)

    ua = (request.user_agent.string or '').lower()
    is_mobile_ua = any(x in ua for x in ('iphone', 'ipod', 'android', 'mobile', 'ipad'))
    force_desktop = request.args.get('desktop') == '1'

    return render_template(
        'files/edit_onlyoffice.html',
        file=file_proxy,
        document_key=document_key,
        document_type=document_type,
        file_type=file_type,
        document_url=document_url,
        callback_url=callback_url,
        onlyoffice_api_url=api_url,
        onlyoffice_url=onlyoffice_url,
        token=token or '',
        guest_mode=False,
        return_url=return_url,
        download_url=url_for('kanban.download_attachment', attachment_id=att.id),
        accent_color=getattr(current_user, 'accent_color', None) or '#0d6efd',
        accent_style=getattr(current_user, 'accent_style', None) or 'linear-gradient(45deg, #0d6efd, #0d6efd)',
        current_language=get_current_language(),
        user_image=user_image or '',
        presence_enabled=False,
        is_mobile_client=is_mobile_ua and not force_desktop,
        editor_mode="edit" if can_edit else "view",
        theme_dark=bool(getattr(current_user, 'dark_mode', False)),
        theme_oled=bool(getattr(current_user, 'oled_mode', False)),
        onlyoffice_ui_theme=editor_config["editorConfig"]["customization"]["uiTheme"],
        forcesave_url=url_for('kanban.onlyoffice_forcesave', attachment_id=att.id),
    )


@kanban_bp.route('/api/onlyoffice-document/<int:attachment_id>', methods=['GET', 'HEAD', 'OPTIONS'])
@kanban_bp.route('/api/eurooffice-document/<int:attachment_id>', methods=['GET', 'HEAD', 'OPTIONS'])
def onlyoffice_document(attachment_id):
    from app.utils.onlyoffice import validate_onlyoffice_access_token

    if request.method == 'OPTIONS':
        return _kanban_oo_cors({})[0]

    if not is_onlyoffice_enabled():
        return jsonify({'error': 'ONLYOFFICE not enabled'}), 404

    access_token = request.args.get('token')
    if not access_token or not validate_onlyoffice_access_token(access_token, attachment_id):
        return jsonify({'error': 'Invalid access token'}), 403

    att = KanbanAttachment.query.get_or_404(attachment_id)
    if not att.storage_path or not os.path.isfile(att.storage_path):
        return jsonify({'error': 'File not found'}), 404

    name = att.original_filename or att.filename or 'document'
    mime = att.mime_type or 'application/octet-stream'
    response = send_file(att.storage_path, mimetype=mime, download_name=name, as_attachment=False)
    return response


@kanban_bp.route('/onlyoffice-callback/<int:attachment_id>', methods=['POST', 'OPTIONS'])
@kanban_bp.route('/eurooffice-callback/<int:attachment_id>', methods=['POST', 'OPTIONS'])
def onlyoffice_callback(attachment_id):
    import logging

    from app.utils.onlyoffice import (
        is_onlyoffice_callback_download_url_allowed,
        onlyoffice_document_key_matches_resource,
        verify_onlyoffice_callback_token,
    )

    if request.method == 'OPTIONS':
        return _kanban_oo_cors({})[0]

    if not is_onlyoffice_enabled():
        return jsonify({'error': 'ONLYOFFICE not enabled'}), 404

    data = request.get_json(silent=True)
    if not data:
        return _kanban_oo_cors({'error': 'No data'}, 400)[0]

    ok, signed_payload, reason = verify_onlyoffice_callback_token(
        data, request.headers.get('Authorization', '')
    )
    if not ok:
        logging.warning('Kanban OnlyOffice callback rejected: %s', reason)
        return _kanban_oo_cors({'error': 'Unauthorized callback'}, 403)[0]

    payload = signed_payload if isinstance(signed_payload, dict) else data
    key = payload.get('key')
    if not onlyoffice_document_key_matches_resource(key, 'kanban_att', attachment_id):
        logging.warning(
            'Kanban OnlyOffice callback: key/attachment mismatch key=%s attachment_id=%s',
            key,
            attachment_id,
        )
        return _kanban_oo_cors({'error': 'key mismatch'}, 403)[0]

    status = payload.get('status')
    if status in (2, 6):
        saved_url = payload.get('url')
        if saved_url:
            allowed, why = is_onlyoffice_callback_download_url_allowed(saved_url)
            if not allowed:
                logging.warning('Kanban OnlyOffice download blocked: %s', why)
                return _kanban_oo_cors({'error': 0})[0]
            try:
                import requests as http_requests
                resp = http_requests.get(saved_url, timeout=60)
                resp.raise_for_status()
                content = resp.content
            except Exception as exc:
                logging.error('Kanban OnlyOffice download failed: %s', exc)
                return _kanban_oo_cors({'error': 0})[0]

            att = KanbanAttachment.query.get(attachment_id)
            if att and att.storage_path:
                try:
                    os.makedirs(os.path.dirname(att.storage_path) or '.', exist_ok=True)
                    with open(att.storage_path, 'wb') as fh:
                        fh.write(content)
                    att.file_size = len(content)
                    db.session.commit()
                    logging.info('Kanban OnlyOffice saved attachment %s (%s bytes)', attachment_id, len(content))
                except Exception as exc:
                    logging.error('Kanban OnlyOffice write failed: %s', exc)

    return _kanban_oo_cors({'error': 0})[0]


@kanban_bp.route('/api/onlyoffice-forcesave/<int:attachment_id>', methods=['POST'])
@kanban_bp.route('/api/eurooffice-forcesave/<int:attachment_id>', methods=['POST'])
@login_required
@check_module_access('module_kanban')
def onlyoffice_forcesave(attachment_id):
    import logging

    from app.utils.onlyoffice import onlyoffice_document_key_matches_resource, send_onlyoffice_command

    if not is_onlyoffice_enabled():
        return jsonify({'error': 'ONLYOFFICE not enabled'}), 404

    att = KanbanAttachment.query.get_or_404(attachment_id)
    board = att.card.list.board
    if not can_edit_board(current_user, board):
        return jsonify({'success': False, 'error': 'Forbidden'}), 403

    payload = request.get_json(silent=True) or {}
    key = (payload.get('key') or '').strip()
    if not key or len(key) > 128 or not onlyoffice_document_key_matches_resource(key, 'kanban_att', attachment_id):
        return jsonify({'success': False, 'error': 'invalid_key'}), 400

    ok, error_code, detail = send_onlyoffice_command('forcesave', key)
    logging.info(
        'Kanban OnlyOffice forcesave attachment=%s ok=%s error_code=%s detail=%s',
        attachment_id, ok, error_code, detail,
    )
    return jsonify({'success': ok, 'error_code': error_code, 'detail': detail})


@kanban_bp.route('/attachments/<int:attachment_id>/preview')
@login_required
@check_module_access('module_kanban')
def preview_attachment(attachment_id):
    att = KanbanAttachment.query.get_or_404(attachment_id)
    board = att.card.list.board
    if board.closed_at and not can_manage_board(current_user, board):
        abort(404)
    if not can_view_board(current_user, board, allow_closed=True):
        abort(404)
    if att.url and not att.storage_path:
        return _resolve_external_or_portal_redirect(att, preview=True, is_share=False)
    if not att.storage_path or not os.path.isfile(att.storage_path):
        return jsonify({'error': 'Not found'}), 404
    return _send_attachment_preview(att)


def _get_share_attachment(token: str, attachment_id: int):
    share = get_share_by_token(token)
    if not share or share.resource_type not in ('kanban_board', 'kanban_list', 'kanban_card') or share_is_expired(share):
        return None, (jsonify({'error': 'Forbidden'}), 403)
    if share.password_hash and not _share_guest_ok(token):
        return None, (jsonify({'error': 'Forbidden'}), 403)
    try:
        res_id = int(share.resource_id)
    except (TypeError, ValueError):
        return None, (jsonify({'error': 'Forbidden'}), 403)
    att = db.session.get(KanbanAttachment, attachment_id)
    if not att or not att.card or not att.card.list or not att.card.list.board:
        return None, (jsonify({'error': 'Not found'}), 404)
    board = att.card.list.board
    if board.closed_at:
        return None, (jsonify({'error': 'Not found'}), 404)
    if share.resource_type == 'kanban_board':
        if board.id != res_id:
            return None, (jsonify({'error': 'Not found'}), 404)
    elif share.resource_type == 'kanban_list':
        if att.card.archived_at or att.card.list.archived_at or att.card.list_id != res_id:
            return None, (jsonify({'error': 'Not found'}), 404)
    elif share.resource_type == 'kanban_card':
        if att.card.archived_at or att.card.list.archived_at or att.card_id != res_id:
            return None, (jsonify({'error': 'Not found'}), 404)
    return att, None


@kanban_bp.route('/share/<token>/attachments/<int:attachment_id>/preview')
def share_preview_attachment(token, attachment_id):
    att, err = _get_share_attachment(token, attachment_id)
    if err:
        return err
    if att.url and not att.storage_path:
        return _resolve_external_or_portal_redirect(att, preview=True, is_share=True)
    if not att.storage_path or not os.path.isfile(att.storage_path):
        return jsonify({'error': 'Not found'}), 404
    return _send_attachment_preview(att)


@kanban_bp.route('/share/<token>/attachments/<int:attachment_id>/download')
def share_download_attachment(token, attachment_id):
    att, err = _get_share_attachment(token, attachment_id)
    if err:
        return err
    if att.url and not att.storage_path:
        return _resolve_external_or_portal_redirect(att, preview=False, is_share=True)
    if not att.storage_path or not os.path.isfile(att.storage_path):
        return jsonify({'error': 'Not found'}), 404
    resp = send_file(
        att.storage_path,
        as_attachment=True,
        download_name=att.original_filename or att.filename,
    )
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    return resp


@kanban_bp.route('/api/attachments/<int:attachment_id>', methods=['DELETE'])
@login_or_share_required
def api_delete_attachment(attachment_id):
    att = db.session.get(KanbanAttachment, attachment_id)
    if not att or not att.card:
        return jsonify({'error': 'Not found'}), 404
    card, err = _require_card_edit(att.card_id)
    if err:
        return err
    board = card.list.board
    if card.cover_attachment_id == att.id:
        card.cover_attachment_id = None
    att_name = att.original_filename or att.filename or att.url or 'Anhang'
    candidate_files = [att.storage_path] if att.storage_path else []
    db.session.delete(att)
    _log_activity(board.id, 'attachment_deleted', detail=att_name, card_id=card.id)
    db.session.commit()
    _cleanup_unreferenced_kanban_files(candidate_files)
    payload = _serialize_card_detail(card, share_token=_share_token_from_request())
    _emit_board(board.id, 'card_updated', payload)
    return jsonify({'success': True, 'card': payload})


def _serialize_attachment_share(share) -> dict:
    from app.utils.public_share import serialize_share_link
    data = serialize_share_link(share)
    data['created_at'] = share.created_at.isoformat() if share.created_at else None
    data['created_at_display'] = share.created_at.strftime('%d.%m.%Y %H:%M') if share.created_at else None
    return data


@kanban_bp.route('/api/attachments/<int:attachment_id>/shares', methods=['GET', 'POST'])
@login_required
@check_module_access('module_kanban')
def api_attachment_shares(attachment_id):
    from flask import session
    from werkzeug.security import generate_password_hash
    from app.models.public_share import PublicShare
    from app.utils.public_share import generate_unique_share_token, get_shares_for_resource

    att = db.session.get(KanbanAttachment, attachment_id)
    if not att or not att.card or not att.card.list or not att.card.list.board:
        return jsonify({'error': 'Not found'}), 404
    board = att.card.list.board
    if not can_view_board(current_user, board):
        return jsonify({'error': 'Forbidden'}), 403
    if att.is_link or not att.storage_path:
        return jsonify({'error': 'Only uploaded files can be shared directly'}), 400

    if request.method == 'GET':
        shares = get_shares_for_resource('kanban_attachment', att.id)
        return jsonify({'shares': [_serialize_attachment_share(s) for s in shares]})

    if not can_edit_board(current_user, board):
        return jsonify({'error': 'Forbidden'}), 403

    data = request.get_json(silent=True) or {}
    password = (data.get('password') or '').strip() or None
    share = PublicShare(
        resource_type='kanban_attachment',
        resource_id=att.id,
        mode='view',
        token=generate_unique_share_token(),
        enabled=True,
        password_hash=generate_password_hash(password) if password else None,
        created_by=current_user.id,
    )
    db.session.add(share)
    db.session.commit()
    payload = _serialize_attachment_share(share)
    if password:
        payload['password'] = password
    return jsonify({'success': True, 'share': payload}), 201


@kanban_bp.route('/api/attachments/<int:attachment_id>/shares/<int:share_id>', methods=['DELETE'])
@login_required
@check_module_access('module_kanban')
def api_attachment_share_delete(attachment_id, share_id):
    from app.models.public_share import PublicShare

    att = db.session.get(KanbanAttachment, attachment_id)
    if not att or not att.card or not att.card.list or not att.card.list.board:
        return jsonify({'error': 'Not found'}), 404
    board = att.card.list.board
    if not can_edit_board(current_user, board):
        return jsonify({'error': 'Forbidden'}), 403
    share = db.session.get(PublicShare, share_id)
    if not share or share.resource_type != 'kanban_attachment' or int(share.resource_id) != int(att.id):
        return jsonify({'error': 'Not found'}), 404
    db.session.delete(share)
    db.session.commit()
    return jsonify({'success': True})


@kanban_bp.route('/share/file/<token>', methods=['GET', 'POST'])
@limiter.limit('15 per 15 minutes', methods=['POST'])
def public_share_file(token):
    from flask import session
    from werkzeug.security import check_password_hash
    from app.utils.i18n import translate

    share = get_share_by_token(token)
    if not share or share.resource_type != 'kanban_attachment' or share_is_expired(share):
        return render_template('kanban/share_unavailable.html'), 404
    att = db.session.get(KanbanAttachment, share.resource_id)
    if (
        not att
        or not att.storage_path
        or not os.path.isfile(att.storage_path)
        or not att.card
        or att.card.archived_at
        or not att.card.list
        or att.card.list.archived_at
        or not att.card.list.board
        or att.card.list.board.closed_at
    ):
        return render_template('kanban/share_unavailable.html'), 404

    board = att.card.list.board
    filename = att.original_filename or att.filename or 'file'

    if share.password_hash and not _share_guest_ok(token, share):
        if request.method == 'POST':
            from app.utils.share_auth_lockout import (
                clear_share_auth_failures,
                register_share_auth_failure,
                share_auth_locked,
            )
            locked, remaining = share_auth_locked('kanban_file', token)
            if locked:
                flash(f'Zu viele Fehlversuche. Bitte in {remaining} Sekunden erneut versuchen.', 'danger')
                return render_template('kanban/share_auth.html', token=token, board=board, share_title=filename), 429
            pwd = request.form.get('password') or ''
            if check_password_hash(share.password_hash, pwd):
                clear_share_auth_failures('kanban_file', token)
                session[f'share_auth_{token}'] = _share_auth_digest(share.password_hash)
                return redirect(url_for('kanban.public_share_file', token=token))
            locked_now, remaining = register_share_auth_failure('kanban_file', token)
            if locked_now:
                flash(f'Zu viele Fehlversuche. Bitte in {remaining} Sekunden erneut versuchen.', 'danger')
            else:
                flash(translate('kanban.share.wrong_password'), 'danger')
        return render_template('kanban/share_auth.html', token=token, board=board, share_title=filename)

    if request.args.get('download') == '1':
        resp = send_file(att.storage_path, as_attachment=True, download_name=filename)
        resp.headers['X-Content-Type-Options'] = 'nosniff'
        return resp
    if request.args.get('raw') == '1':
        return _send_attachment_preview(att)

    ext = (os.path.splitext(filename)[1] or '').lower().lstrip('.')
    mime = att.mime_type or ''
    is_image = mime.startswith('image/') or ext in ('png', 'jpg', 'jpeg', 'gif', 'webp', 'svg')
    is_pdf = (mime == 'application/pdf' or ext == 'pdf')
    return render_template(
        'kanban/share_file.html',
        token=token,
        att=att,
        filename=filename,
        is_image=is_image,
        is_pdf=is_pdf,
        raw_url=url_for('kanban.public_share_file', token=token, raw=1),
        download_url=url_for('kanban.public_share_file', token=token, download=1),
    )
