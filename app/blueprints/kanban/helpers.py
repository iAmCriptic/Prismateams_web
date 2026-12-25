from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from functools import wraps
from flask import (
    current_app,
    g,
    jsonify,
    request,
    session,
    url_for,
)
from flask_login import current_user
from sqlalchemy.orm import joinedload, selectinload
from app import db
from app.models.comment import Comment
from app.models.public_share import PublicShare
from app.models.kanban import (
    KanbanActivity,
    KanbanActivityRead,
    KanbanAttachment,
    KanbanBoard,
    KanbanBoardMember,
    KanbanBoardView,
    KanbanCard,
    KanbanCardAssignee,
    KanbanCardFieldEnabled,
    KanbanCardGroup,
    KanbanCardLabel,
    KanbanChecklist,
    KanbanChecklistItem,
    KanbanChecklistItemAssignee,
    KanbanCustomField,
    KanbanList,
)
from app.models.team import Team, TeamMember
from app.models.user import User
from app.utils.common import portal_now_naive
from app.utils.i18n import translate
from app.utils.kanban_access import (
    VISIBILITY_TEAM,
    can_edit_board,
    can_manage_board,
    can_view_board,
    get_allowed_visibilities,
    get_board_member_roles,
)
from app.utils.onlyoffice import is_onlyoffice_enabled, is_onlyoffice_file_type
from app.utils.public_share import get_share_by_token, share_is_expired
from app.blueprints.kanban._bp import BOARD_BACKGROUNDS, kanban_bp

_COMMENT_COUNT_CHUNK = 500


def _card_board_summary_load_options():
    return (
        selectinload(KanbanCard.card_labels).joinedload(KanbanCardLabel.label),
        selectinload(KanbanCard.assignees).joinedload(KanbanCardAssignee.user),
        selectinload(KanbanCard.checklists).selectinload(KanbanChecklist.items),
        selectinload(KanbanCard.attachments),
        selectinload(KanbanCard.votes),
        selectinload(KanbanCard.field_values),
    )


def _board_full_load_options():
    cards = selectinload(KanbanBoard.lists).selectinload(KanbanList.cards)
    return (
        joinedload(KanbanBoard.team),
        selectinload(KanbanBoard.labels),
        selectinload(KanbanBoard.members).joinedload(KanbanBoardMember.user),
        selectinload(KanbanBoard.custom_fields),
        selectinload(KanbanBoard.custom_field_categories),
        selectinload(KanbanBoard.lists).selectinload(KanbanList.groups),
        cards.options(*_card_board_summary_load_options()),
    )


def _list_full_load_options():
    return (
        joinedload(KanbanList.board),
        selectinload(KanbanList.groups),
        selectinload(KanbanList.cards).options(*_card_board_summary_load_options()),
    )


def _card_detail_load_options():
    return (
        joinedload(KanbanCard.list).joinedload(KanbanList.board),
        selectinload(KanbanCard.card_labels).joinedload(KanbanCardLabel.label),
        selectinload(KanbanCard.assignees).joinedload(KanbanCardAssignee.user),
        selectinload(KanbanCard.checklists)
        .selectinload(KanbanChecklist.items)
        .options(
            joinedload(KanbanChecklistItem.assignee),
            selectinload(KanbanChecklistItem.assignees).joinedload(KanbanChecklistItemAssignee.user),
        ),
        selectinload(KanbanCard.attachments),
        selectinload(KanbanCard.votes),
        selectinload(KanbanCard.field_values),
        selectinload(KanbanCard.enabled_fields).joinedload(KanbanCardFieldEnabled.field),
        selectinload(KanbanCard.local_fields),
    )


def _reload_with_options(model, obj, *options):
    if obj is None or getattr(obj, 'id', None) is None:
        return obj
    loaded = db.session.get(
        model,
        obj.id,
        options=list(options),
        populate_existing=True,
    )
    return loaded or obj


def _kanban_comment_counts(card_ids) -> dict[int, int]:
    ids = []
    seen = set()
    for raw in card_ids or ():
        if raw is None:
            continue
        cid = int(raw)
        if cid in seen:
            continue
        seen.add(cid)
        ids.append(cid)
    if not ids:
        return {}
    counts: dict[int, int] = {}
    for offset in range(0, len(ids), _COMMENT_COUNT_CHUNK):
        chunk = ids[offset:offset + _COMMENT_COUNT_CHUNK]
        rows = (
            db.session.query(Comment.content_id, db.func.count(Comment.id))
            .filter(
                Comment.content_type == 'kanban_card',
                Comment.content_id.in_(chunk),
                Comment.is_deleted.is_(False),
            )
            .group_by(Comment.content_id)
            .all()
        )
        for content_id, cnt in rows:
            counts[int(content_id)] = int(cnt)
    return counts


def _visible_cards_in_list(lst: KanbanList, include_archived_cards: bool = False) -> list[KanbanCard]:
    return [c for c in lst.cards if include_archived_cards or not c.archived_at]


def _share_token_from_request() -> str | None:
    token = (request.headers.get('X-Share-Token') or request.args.get('share_token') or '').strip()
    if not token:
        token = (session.get('kanban_share_token') or '').strip()
    return token or None


def _get_valid_share(token: str | None = None) -> PublicShare | None:
    tok = (token or _share_token_from_request() or '').strip()
    if not tok:
        return None
    share = get_share_by_token(tok)
    if not share or share.resource_type not in ('kanban_board', 'kanban_list', 'kanban_card'):
        return None
    if share_is_expired(share):
        return None
    if share.password_hash and not _share_guest_ok(tok):
        return None
    try:
        res_id = int(share.resource_id)
    except (TypeError, ValueError):
        return None
    if share.resource_type == 'kanban_board':
        board = db.session.get(KanbanBoard, res_id)
        if not board or board.closed_at:
            return None
    elif share.resource_type == 'kanban_list':
        lst = db.session.get(KanbanList, res_id)
        if not lst or lst.archived_at or not lst.board or lst.board.closed_at:
            return None
    elif share.resource_type == 'kanban_card':
        card = db.session.get(KanbanCard, res_id)
        if not card or card.archived_at or not card.list or card.list.archived_at or not card.list.board or card.list.board.closed_at:
            return None
    return share


def _get_valid_share_for_board(board_id: int) -> PublicShare | None:
    share = _get_valid_share()
    if not share or share.resource_type != 'kanban_board':
        return None
    return share if int(share.resource_id) == int(board_id) else None


def _get_valid_share_for_list(lst: KanbanList) -> PublicShare | None:
    if not lst or lst.archived_at or not lst.board or lst.board.closed_at:
        return None
    share = _get_valid_share()
    if not share:
        return None
    if share.resource_type == 'kanban_board' and int(share.resource_id) == int(lst.board_id):
        return share
    if share.resource_type == 'kanban_list' and int(share.resource_id) == int(lst.id):
        return share
    return None


def _get_valid_share_for_card(card: KanbanCard) -> PublicShare | None:
    if not card or card.archived_at or not card.list or card.list.archived_at or not card.list.board or card.list.board.closed_at:
        return None
    share = _get_valid_share()
    if not share:
        return None
    if share.resource_type == 'kanban_board' and int(share.resource_id) == int(card.list.board_id):
        return share
    if share.resource_type == 'kanban_list' and int(share.resource_id) == int(card.list_id):
        return share
    if share.resource_type == 'kanban_card' and int(share.resource_id) == int(card.id):
        return share
    return None


def _actor_user_id(board: KanbanBoard | None = None) -> int | None:
    if current_user.is_authenticated:
        return current_user.id
    if board and board.created_by:
        return board.created_by
    return None


def _enqueue_kanban_notify(
    board: KanbanBoard,
    card_id: int,
    event_kind: str,
    *,
    detail: str | None = None,
    push_suffix: str | None = None,
    target_user_ids: set[int] | None = None,
    is_checklist_assignment: bool = False,
) -> None:
    from app.utils.notifications import enqueue_kanban_notification

    actor_id = _actor_user_id(board)
    if not actor_id:
        return
    enqueue_kanban_notification(
        board_id=board.id,
        actor_id=actor_id,
        event_kind=event_kind,
        card_id=card_id,
        detail=detail,
        push_suffix=push_suffix,
        target_user_ids=target_user_ids,
        is_checklist_assignment=is_checklist_assignment,
    )


def _can_view_board_ctx(board: KanbanBoard) -> bool:
    if current_user.is_authenticated:
        if can_view_board(current_user, board):
            return True
        if board.closed_at and can_manage_board(current_user, board):
            return True
    return _get_valid_share_for_board(board.id) is not None


def _can_edit_board_ctx(board: KanbanBoard) -> bool:
    if current_user.is_authenticated and can_edit_board(current_user, board):
        return True
    share = _get_valid_share_for_board(board.id)
    return bool(share and share.mode == 'edit')


def _can_edit_list_ctx(lst: KanbanList) -> bool:
    if current_user.is_authenticated and lst.board and can_edit_board(current_user, lst.board):
        return True
    share = _get_valid_share_for_list(lst)
    return bool(share and share.mode == 'edit')


def _can_edit_card_ctx(card: KanbanCard) -> bool:
    if current_user.is_authenticated and card.list and card.list.board and can_edit_board(current_user, card.list.board):
        return True
    share = _get_valid_share_for_card(card)
    return bool(share and share.mode == 'edit')


def _can_manage_board_ctx(board: KanbanBoard) -> bool:
    return bool(current_user.is_authenticated and can_manage_board(current_user, board))


@kanban_bp.app_template_global('kanban_board_cover_url')
def kanban_board_cover_url(board: KanbanBoard) -> str | None:
    return _board_cover_url(board)


def login_or_share_required(f):
    @wraps(f)
    def wrapped(*args, **kwargs):
        if current_user.is_authenticated:
            return f(*args, **kwargs)
        token = _share_token_from_request()
        if token:
            g.kanban_share_token = token
            return f(*args, **kwargs)
        return jsonify({'error': 'Unauthorized'}), 401
    return wrapped


def _kanban_sse_url(board_id, is_share=False):
    if is_share or not current_app.config.get('REDIS_ENABLED'):
        return ''
    return url_for('sse.kanban_events', board_id=board_id)


def _emit_board(board_id: int, event_type: str, data: dict):
    try:
        from app.blueprints.sse import emit_kanban_update
        emit_kanban_update(board_id, event_type, data)
    except Exception:
        pass


def _log_activity(board_id: int, action: str, detail: str = None, card_id: int = None, user_id: int = None):
    try:
        actor_id = user_id or (current_user.id if getattr(current_user, 'is_authenticated', False) else None)
        act = KanbanActivity(
            board_id=board_id,
            card_id=card_id,
            user_id=actor_id,
            action=action,
            detail=detail,
        )
        db.session.add(act)
        db.session.flush()
        if actor_id:
            db.session.add(KanbanActivityRead(activity_id=act.id, user_id=actor_id, read_at=portal_now_naive()))
            db.session.flush()
        _emit_board(board_id, 'activity_added', {'id': act.id, 'action': action, 'card_id': card_id})
        return act
    except Exception:
        pass
    return None


KANBAN_ACTIVITY_LABELS = {
    'board_created': 'Board erstellt',
    'board_imported': 'Board importiert',
    'board_closed': 'Board geschlossen',
    'board_reopened': 'Board wieder geöffnet',
    'board_updated': 'Board aktualisiert',
    'list_created': 'Liste erstellt',
    'list_updated': 'Liste aktualisiert',
    'list_deleted': 'Liste gelöscht',
    'card_created': 'Karte erstellt',
    'card_updated': 'Karte aktualisiert',
    'card_deleted': 'Karte gelöscht',
    'card_moved': 'Karte verschoben',
    'card_archived': 'Karte archiviert',
    'card_restored': 'Karte wiederhergestellt',
    'card_completed': 'Karte als erledigt markiert',
    'card_uncompleted': 'Erledigt-Status entfernt',
    'attachment_added': 'Anhang hinzugefügt',
    'attachment_deleted': 'Anhang gelöscht',
    'checklist_added': 'Checkliste hinzugefügt',
    'checklist_deleted': 'Checkliste gelöscht',
    'checklist_item_added': 'Checklisten-Eintrag hinzugefügt',
    'checklist_item_deleted': 'Checklisten-Eintrag gelöscht',
    'checklist_item_completed': 'Checklisten-Eintrag erledigt',
    'checklist_item_uncompleted': 'Checklisten-Eintrag unerledigt',
    'checklist_assignee_added': 'Checklisten-Aufgabe zugewiesen',
    'checklist_assignee_removed': 'Checklisten-Zuweisung entfernt',
    'label_created': 'Label erstellt',
    'label_added': 'Label zugewiesen',
    'label_removed': 'Label entfernt',
    'assignee_added': 'Mitglied zugewiesen',
    'assignee_removed': 'Mitgliedszuweisung entfernt',
    'member_added': 'Mitglied hinzugefügt',
    'member_updated': 'Mitgliederrolle geändert',
    'member_removed': 'Mitglied entfernt',
    'ownership_transferred': 'Eigentümerschaft übertragen',
    'comment_added': 'Kommentar hinzugefügt',
    'custom_field_created': 'Feld erstellt',
    'custom_field_deleted': 'Feld gelöscht',
    'custom_field_category_deleted': 'Feld-Kategorie gelöscht',
    'custom_field_value_updated': 'Feldwert aktualisiert',
    'custom_field_value_cleared': 'Feldwert entfernt',
    'cover_updated': 'Titelbild gesetzt',
    'cover_removed': 'Titelbild entfernt',
    'background_removed': 'Board-Hintergrund entfernt',
    'poll_deleted': 'Abstimmung gelöscht',
    'due_date_cleared': 'Fälligkeitsdatum entfernt',
    'due_date_updated': 'Fälligkeitsdatum aktualisiert',
}


def kanban_activity_label(action: str) -> str:
    return KANBAN_ACTIVITY_LABELS.get(action or '', action or 'Aktivität')


def _upload_root():
    root = os.path.join(current_app.config.get('UPLOAD_FOLDER', 'uploads'), 'kanban')
    os.makedirs(root, exist_ok=True)
    return root


def _boards_upload_root():
    root = os.path.join(_upload_root(), 'boards')
    os.makedirs(root, exist_ok=True)
    return root


def _board_cover_file_path(board: KanbanBoard) -> str | None:
    return _resolve_kanban_file_path(board.cover_path)


def _board_cover_url(board: KanbanBoard) -> str | None:
    path = (board.cover_path or '').strip()
    if not path:
        return None
    if path.startswith(('http://', 'https://')):
        return path
    if _board_cover_file_path(board):
        return url_for('kanban.board_background', board_id=board.id)
    if path.startswith('/') and not path.startswith('//'):
        return path
    return None


def _board_background_css(board: KanbanBoard) -> str:
    bg = next(
        (b for b in BOARD_BACKGROUNDS if b['key'] == (board.background or 'teal')),
        BOARD_BACKGROUNDS[0],
    )
    return bg['css']


def _delete_board_cover_file(board: KanbanBoard) -> None:
    path = _board_cover_file_path(board)
    if path:
        abs_path = os.path.abspath(path)
        if abs_path not in _referenced_kanban_file_paths(exclude_board_id=board.id):
            try:
                os.remove(abs_path)
            except OSError:
                pass
    board.cover_path = None


def _resolve_kanban_file_path(raw_path: str | None) -> str | None:
    path = (raw_path or '').strip()
    if not path or path.startswith(('http://', 'https://', 'portal-file://')):
        return None
    kanban_root = os.path.abspath(_upload_root())
    candidates = [
        path,
        os.path.join(kanban_root, path),
        os.path.join(kanban_root, os.path.basename(path)),
        os.path.join(os.path.abspath(_boards_upload_root()), os.path.basename(path)),
    ]
    for candidate in candidates:
        abs_candidate = os.path.abspath(candidate)
        try:
            if os.path.commonpath([kanban_root, abs_candidate]) != kanban_root:
                continue
        except ValueError:
            continue
        if os.path.isfile(abs_candidate):
            return abs_candidate
    return None


def _referenced_kanban_file_paths(exclude_board_id: int | None = None) -> set[str]:
    refs: set[str] = set()
    att_rows = (
        db.session.query(KanbanAttachment.storage_path)
        .filter(
            KanbanAttachment.storage_path.isnot(None),
            KanbanAttachment.storage_path != '',
        )
        .all()
    )
    for (raw_path,) in att_rows:
        resolved = _resolve_kanban_file_path(raw_path)
        if resolved:
            refs.add(resolved)

    board_query = db.session.query(KanbanBoard.cover_path).filter(
        KanbanBoard.cover_path.isnot(None),
        KanbanBoard.cover_path != '',
    )
    if exclude_board_id is not None:
        board_query = board_query.filter(KanbanBoard.id != exclude_board_id)
    for (raw_cover,) in board_query.all():
        resolved = _resolve_kanban_file_path(raw_cover)
        if resolved:
            refs.add(resolved)
    return refs


def _collect_board_file_paths(board: KanbanBoard) -> list[str]:
    paths: list[str] = []
    if board.cover_path:
        paths.append(board.cover_path)
    att_rows = (
        db.session.query(KanbanAttachment.storage_path)
        .join(KanbanCard, KanbanAttachment.card_id == KanbanCard.id)
        .join(KanbanList, KanbanCard.list_id == KanbanList.id)
        .filter(
            KanbanList.board_id == board.id,
            KanbanAttachment.storage_path.isnot(None),
            KanbanAttachment.storage_path != '',
        )
        .all()
    )
    paths.extend(row[0] for row in att_rows if row[0])
    return paths


def _collect_list_file_paths(list_id: int) -> list[str]:
    att_rows = (
        db.session.query(KanbanAttachment.storage_path)
        .join(KanbanCard, KanbanAttachment.card_id == KanbanCard.id)
        .filter(
            KanbanCard.list_id == list_id,
            KanbanAttachment.storage_path.isnot(None),
            KanbanAttachment.storage_path != '',
        )
        .all()
    )
    return [row[0] for row in att_rows if row[0]]


def _collect_card_file_paths(card_id: int) -> list[str]:
    att_rows = (
        db.session.query(KanbanAttachment.storage_path)
        .filter(
            KanbanAttachment.card_id == card_id,
            KanbanAttachment.storage_path.isnot(None),
            KanbanAttachment.storage_path != '',
        )
        .all()
    )
    return [row[0] for row in att_rows if row[0]]


def _cleanup_unreferenced_kanban_files(candidate_paths: list[str] | set[str]) -> int:
    resolved_candidates = {
        resolved
        for raw_path in candidate_paths
        if (resolved := _resolve_kanban_file_path(raw_path)) is not None
    }
    if not resolved_candidates:
        return 0
    basenames = {os.path.basename(p) for p in resolved_candidates if os.path.basename(p)}
    referenced: set[str] = set()
    if basenames:
        att_filters = [KanbanAttachment.storage_path.endswith(name) for name in basenames]
        att_rows = (
            db.session.query(KanbanAttachment.storage_path)
            .filter(
                KanbanAttachment.storage_path.isnot(None),
                KanbanAttachment.storage_path != '',
                db.or_(*att_filters),
            )
            .all()
        )
        for (raw_path,) in att_rows:
            resolved = _resolve_kanban_file_path(raw_path)
            if resolved:
                referenced.add(resolved)

        cover_filters = [KanbanBoard.cover_path.endswith(name) for name in basenames]
        board_rows = (
            db.session.query(KanbanBoard.cover_path)
            .filter(
                KanbanBoard.cover_path.isnot(None),
                KanbanBoard.cover_path != '',
                db.or_(*cover_filters),
            )
            .all()
        )
        for (raw_cover,) in board_rows:
            resolved = _resolve_kanban_file_path(raw_cover)
            if resolved:
                referenced.add(resolved)

    removed = 0
    for path in resolved_candidates - referenced:
        try:
            os.remove(path)
            removed += 1
        except OSError:
            pass
    return removed


def _serialize_board_members(board: KanbanBoard, *, share_token: str | None = None) -> list[dict]:
    roles = get_board_member_roles(board)
    if not roles:
        return []
    users = {
        user.id: user
        for user in User.query.filter(User.id.in_(roles)).all()
    }
    role_order = {'owner': 0, 'admin': 1, 'member': 2}
    role_labels = {'owner': 'Inhaber', 'admin': 'Administrator', 'member': 'Mitglied'}
    explicit_ids = {m.user_id for m in (board.members or []) if m.user_id}
    entries = []
    for user_id, role in roles.items():
        user = users.get(user_id)
        if not user:
            continue
        entries.append((
            role_order.get(role, 3),
            (user.full_name or user.email or '').lower(),
            user,
            role,
        ))
    entries.sort()
    return [
        {
            **(_user_brief(user, share_token=share_token) or {}),
            'email': user.email,
            'role': role,
            'role_label': role_labels.get(role, role),
            'is_owner': (user.id == board.created_by or role == 'owner'),
            'is_creator': (user.id == board.created_by),
            'is_explicit': (user.id in explicit_ids),
        }
        for _, _, user, role in entries
    ]


def _user_brief(user: User | None, *, share_token: str | None = None) -> dict | None:
    if not user:
        return None
    initials = ''
    if user.first_name:
        initials += user.first_name[:1]
    if user.last_name:
        initials += user.last_name[:1]
    if not initials and user.email:
        initials = user.email[:2]
    eff_token = share_token if share_token is not None else getattr(g, 'kanban_share_token', None)
    avatar_url = None
    if getattr(user, 'profile_picture', None):
        try:
            if eff_token:
                avatar_url = url_for('kanban.share_avatar', token=eff_token, user_id=user.id)
            else:
                avatar_url = url_for('settings.profile_picture', filename=user.profile_picture)
        except Exception:
            avatar_url = None
    return {
        'id': user.id,
        'name': user.full_name or user.email,
        'initials': initials.upper(),
        'profile_picture': avatar_url,
        'avatar_url': avatar_url,
    }


def _attachment_url(att: KanbanAttachment) -> str:
    if att.url:
        return att.url
    if not att.storage_path:
        return '#'
    return url_for('kanban.download_attachment', attachment_id=att.id)


_GOOGLE_SHEET_META_CACHE: dict[tuple[int, str], tuple[float, bool, str | None]] = {}


def _resolve_google_spreadsheet_info(file_id: str) -> tuple[bool, str | None]:
    import time
    from flask_login import current_user
    if not current_user or not getattr(current_user, 'is_authenticated', False):
        return False, None
    user_id = getattr(current_user, 'id', None)
    if not user_id or not file_id:
        return False, None

    now = time.monotonic()
    cache_key = (int(user_id), file_id)
    cached = _GOOGLE_SHEET_META_CACHE.get(cache_key)
    if cached and cached[0] > now:
        return cached[1], cached[2]

    try:
        from app.models.cloud_import import CloudImportConnection
        from app.utils.cloud_import.base import decrypt_credentials, encrypt_credentials
        from app.utils.cloud_import.google_drive import build_google_drive_provider

        conn = (
            CloudImportConnection.query
            .filter_by(user_id=user_id, provider='google_drive')
            .order_by(CloudImportConnection.id.desc())
            .first()
        )
        if not conn:
            _GOOGLE_SHEET_META_CACHE[cache_key] = (now + 20.0, False, None)
            return False, None

        creds = decrypt_credentials(conn.credentials_enc)

        def _on_refresh(new_token, new_exp):
            try:
                creds['access_token'] = new_token
                if new_exp is not None:
                    creds['expires_at'] = new_exp.isoformat()
                conn.credentials_enc = encrypt_credentials(creds)
                db.session.commit()
            except Exception:
                db.session.rollback()

        provider = build_google_drive_provider(creds, on_token_refresh=_on_refresh)
        meta = provider._get_meta(file_id)
        title = (meta or {}).get('name') or None
        if title:
            _GOOGLE_SHEET_META_CACHE[cache_key] = (now + 60.0, True, title)
            return True, title
    except Exception as exc:
        current_app.logger.debug('Google Spreadsheet lookup failed for %s: %s', file_id, exc)

    _GOOGLE_SHEET_META_CACHE[cache_key] = (now + 20.0, False, None)
    return False, None


def _serialize_attachment(att: KanbanAttachment, share_token: str | None = None) -> dict:
    is_link = bool(att.url)
    mime = att.mime_type or ''
    name = att.original_filename or att.filename or (att.url or 'Link')
    ext = (os.path.splitext(name)[1] or '').lower().lstrip('.')
    is_image = mime.startswith('image/') or ext in ('png', 'jpg', 'jpeg', 'gif', 'webp', 'svg')
    favicon_url = None
    google_access = None
    is_portal_file = False
    is_portal_folder = False
    portal_file_access = None
    portal_file_id_val = None
    portal_folder_id_val = None
    portal_download_url = None
    is_portal_link = False
    portal_link_access = None
    portal_icon = None
    portal_module = None
    portal_module_label = None
    portal_subtitle = None
    if is_link:
        raw_att_url = (att.url or '').strip()
        is_safe_link = raw_att_url.lower().startswith(('http://', 'https://')) or (
            raw_att_url.startswith('/') and not raw_att_url.startswith('//')
        )
        file_url = raw_att_url if is_safe_link else '#'
        preview_url = raw_att_url if (is_image and is_safe_link) else None
        portal_folder_match = re.match(r'^portal-folder://(\d+)$', raw_att_url)
        if not portal_folder_match:
            try:
                from urllib.parse import urlparse
                p_url = urlparse(raw_att_url)
                portal_folder_match = re.match(
                    r'^/files/folder/(\d+)(?:[/?#]|$)',
                    p_url.path or '',
                )
            except Exception:
                portal_folder_match = None
        portal_match = None if portal_folder_match else re.match(r'^portal-file://(\d+)$', raw_att_url)
        if not portal_folder_match and not portal_match:
            try:
                from urllib.parse import urlparse
                p_url = urlparse(raw_att_url)
                portal_match = re.match(
                    r'^/files/(?:view|edit-onlyoffice|edit|download)/(\d+)(?:[/?#]|$)',
                    p_url.path or '',
                )
            except Exception:
                portal_match = None

        if portal_folder_match:
            is_portal_file = True
            is_portal_folder = True
            portal_folder_id = int(portal_folder_match.group(1))
            has_access = False
            folder_obj = None
            if not share_token and current_user and getattr(current_user, 'is_authenticated', False):
                from app.models.file import Folder
                from app.utils.private_files import can_view_folder
                folder_obj = Folder.query.filter_by(id=portal_folder_id, deleted_at=None).first()
                if folder_obj and can_view_folder(folder_obj, current_user):
                    has_access = True
            if has_access and folder_obj:
                portal_file_access = True
                portal_folder_id_val = folder_obj.id
                name = folder_obj.name or name
                is_image = False
                preview_url = None
                file_url = url_for('files.browse_folder', folder_id=folder_obj.id)
            else:
                portal_file_access = False
                is_image = False
                preview_url = None
                name = translate('kanban.card.google_access_required')
                file_url = '#'
        elif portal_match:
            is_portal_file = True
            portal_file_id = int(portal_match.group(1))
            has_access = False
            file_obj = None
            if not share_token and current_user and getattr(current_user, 'is_authenticated', False):
                from app.models.file import File
                from app.utils.private_files import can_view_file
                file_obj = File.query.filter_by(id=portal_file_id, deleted_at=None).first()
                if file_obj and can_view_file(file_obj, current_user):
                    if getattr(file_obj, 'storage_backend', 'local') == 'nextcloud' and file_obj.folder:
                        try:
                            from app.utils.nextcloud_storage import sync_folder_children
                            sync_folder_children(file_obj.folder, user_id=current_user.id)
                            file_obj = File.query.filter_by(id=portal_file_id, deleted_at=None).first()
                        except Exception:
                            pass
                    if file_obj and can_view_file(file_obj, current_user):
                        has_access = True
            if has_access and file_obj:
                portal_file_access = True
                portal_file_id_val = file_obj.id
                portal_download_url = url_for('files.download_file', file_id=file_obj.id)
                name = file_obj.name or name
                ext_f = (os.path.splitext(file_obj.name or '')[1] or '').lower().lstrip('.')
                file_mime = file_obj.mime_type or ''
                is_image = file_mime.startswith('image/') or ext_f in ('png', 'jpg', 'jpeg', 'gif', 'webp', 'svg')
                preview_url = url_for('files.serve_media', file_id=file_obj.id) if is_image else None
                if is_onlyoffice_enabled() and ext_f and is_onlyoffice_file_type(ext_f):
                    file_url = url_for('files.edit_onlyoffice', file_id=file_obj.id)
                else:
                    file_url = url_for('files.view_file', file_id=file_obj.id)
            else:
                portal_file_access = False
                is_image = False
                preview_url = None
                name = translate('kanban.card.google_access_required')
                file_url = '#'
        else:
            portal_info = None
            try:
                from app.utils.portal_links import resolve_portal_link
                portal_user = (
                    current_user
                    if not share_token and current_user and getattr(current_user, 'is_authenticated', False)
                    else None
                )
                portal_info = resolve_portal_link(raw_att_url, user=portal_user)
            except Exception:
                portal_info = None

            if portal_info is not None:
                is_portal_link = True
                portal_link_access = bool(portal_info.get('access'))
                portal_icon = portal_info.get('icon') or 'bi-link-45deg'
                portal_module = portal_info.get('module') or ''
                portal_module_label = portal_info.get('module_label') or ''
                portal_subtitle = portal_info.get('subtitle') or portal_module_label
                if portal_link_access:
                    file_url = portal_info.get('url') or file_url
                    resolved_title = (portal_info.get('title') or '').strip()
                    if resolved_title:
                        looks_like_fallback = (
                            not att.original_filename
                            or name == raw_att_url
                            or name.startswith(('http://', 'https://', '/'))
                            or (raw_att_url and f'({urlparse(raw_att_url).netloc})' in name)
                        )
                        if looks_like_fallback or name == resolved_title:
                            name = resolved_title
                        elif resolved_title not in portal_subtitle:
                            portal_subtitle = f'{portal_subtitle} · {resolved_title}'
                else:
                    is_image = False
                    preview_url = None
                    name = translate('kanban.card.google_access_required')
                    file_url = '#'
            else:
                try:
                    from urllib.parse import urlparse
                    p_fav = urlparse(raw_att_url)
                    fav_host = (p_fav.hostname or '').strip().lower().rstrip('.')
                    if fav_host and fav_host not in {'localhost', '127.0.0.1', '::1'} and not fav_host.endswith('.local'):
                        favicon_url = f'https://www.google.com/s2/favicons?domain={fav_host}&sz=64'
                except Exception:
                    favicon_url = None
                sheet_match = re.match(
                    r'^https?://docs\.google\.com/spreadsheets/d/([a-zA-Z0-9_-]+)',
                    raw_att_url,
                )
                if sheet_match:
                    if share_token:
                        google_access = False
                        name = translate('kanban.card.google_access_required')
                    else:
                        has_access, sheet_title = _resolve_google_spreadsheet_info(sheet_match.group(1))
                        google_access = has_access
                        if has_access and sheet_title:
                            name = sheet_title
                        else:
                            name = translate('kanban.card.google_access_required')
                elif name.startswith(('http://', 'https://')):
                    try:
                        from urllib.parse import urlparse, unquote
                        p = urlparse(name)
                        segments = [s for s in p.path.strip('/').split('/') if s]
                        if segments:
                            clean_seg = unquote(segments[-1]).replace('_', ' ').replace('-', ' ').strip()
                            name = f"{clean_seg} ({p.netloc})" if clean_seg else p.netloc
                        else:
                            name = p.netloc or name
                    except Exception:
                        pass
    elif share_token:
        file_url = url_for('kanban.share_download_attachment', token=share_token, attachment_id=att.id)
        preview_url = url_for('kanban.share_preview_attachment', token=share_token, attachment_id=att.id)
    else:
        file_url = url_for('kanban.download_attachment', attachment_id=att.id)
        preview_url = url_for('kanban.preview_attachment', attachment_id=att.id)
    return {
        'id': att.id,
        'filename': name,
        'mime_type': mime,
        'file_size': att.file_size,
        'url': file_url,
        'external_url': att.url,
        'preview_url': preview_url,
        'is_link': is_link,
        'favicon_url': favicon_url,
        'google_access': google_access,
        'is_portal_file': is_portal_file,
        'is_portal_folder': is_portal_folder,
        'portal_file_access': portal_file_access,
        'portal_file_id': portal_file_id_val,
        'portal_folder_id': portal_folder_id_val,
        'download_url': portal_download_url,
        'is_portal_link': is_portal_link,
        'portal_link_access': portal_link_access,
        'portal_icon': portal_icon,
        'portal_module': portal_module,
        'portal_module_label': portal_module_label,
        'portal_subtitle': portal_subtitle,
        'is_image': is_image and (not is_link or bool(preview_url)),
        'is_pdf': (not is_link) and (mime == 'application/pdf' or ext == 'pdf'),
        'is_office': (not is_link) and (is_onlyoffice_file_type(ext) if ext else False),
        'onlyoffice_enabled': is_onlyoffice_enabled() and not share_token,
        'onlyoffice_url': (
            url_for('kanban.edit_onlyoffice', attachment_id=att.id)
            if (not is_link) and not share_token and is_onlyoffice_enabled() and ext and is_onlyoffice_file_type(ext)
            else None
        ),
        'created_at': att.created_at.isoformat() if att.created_at else None,
    }


def _checklist_progress(card: KanbanCard) -> dict:
    total = done = 0
    next_due = None
    for cl in card.checklists:
        for item in cl.items:
            total += 1
            if item.done:
                done += 1
            elif item.due_date is not None:
                if next_due is None or item.due_date < next_due:
                    next_due = item.due_date
    return {
        'done': done,
        'total': total,
        'next_due': next_due.isoformat() if next_due else None,
    }


def _serialize_checklist_item(it: KanbanChecklistItem) -> dict:
    assignees: list[dict] = []
    seen_uid: set[int] = set()
    for a in (it.assignees or []):
        if a.user and a.user_id not in seen_uid:
            seen_uid.add(a.user_id)
            assignees.append(_user_brief(a.user))
    if not assignees and it.assignee_id and it.assignee:
        assignees.append(_user_brief(it.assignee))
    first_assignee = assignees[0] if assignees else None
    return {
        'id': it.id,
        'text': it.text,
        'done': it.done,
        'position': it.position,
        'due_date': it.due_date.isoformat() if it.due_date else None,
        'assignee_id': first_assignee['id'] if first_assignee else None,
        'assignee': first_assignee,
        'assignees': assignees,
        'assignee_ids': [a['id'] for a in assignees],
    }


def card_search_text(card: KanbanCard) -> str:
    parts: list[str] = []
    if card.title:
        parts.append(card.title)
    if card.description:
        parts.append(card.description)
    if card.poll_text:
        parts.append(card.poll_text)
    if card.due_date:
        parts.append(card.due_date.strftime('%Y-%m-%d %H:%M'))
        parts.append(card.due_date.strftime('%d.%m.%Y %H:%M'))
        parts.append(f'{card.due_date.day}.{card.due_date.month}.{card.due_date.year}')
    for cl in card.card_labels:
        if cl.label and cl.label.name:
            parts.append(cl.label.name)
    for a in card.assignees:
        if a.user:
            if getattr(a.user, 'full_name', None):
                parts.append(a.user.full_name)
            if getattr(a.user, 'email', None):
                parts.append(a.user.email)
    for chk in card.checklists:
        if chk.title:
            parts.append(chk.title)
        for item in chk.items:
            if item.text:
                parts.append(item.text)
    for att in card.attachments:
        if att.filename:
            parts.append(att.filename)
        if att.url:
            parts.append(att.url)
    for fv in card.field_values:
        val = (fv.value or '').strip()
        if not val:
            continue
        parts.append(val)
        if len(val) >= 10 and val[4:5] == '-' and val[7:8] == '-':
            try:
                y, m, d = int(val[:4]), int(val[5:7]), int(val[8:10])
                parts.append(f'{d:02d}.{m:02d}.{y:04d}')
                parts.append(f'{d}.{m}.{y}')
            except ValueError:
                pass
    return ' '.join(parts).lower()


def _serialize_card_summary(
    card: KanbanCard,
    share_token: str | None = None,
    *,
    comment_count: int | None = None,
    comment_counts: dict[int, int] | None = None,
) -> dict:
    cover = None
    if card.cover_attachment_id:
        att = next((a for a in card.attachments if a.id == card.cover_attachment_id), None)
        if not att:
            att = db.session.get(KanbanAttachment, card.cover_attachment_id)
        if att:
            cover = _serialize_attachment(att, share_token=share_token)
    if comment_count is None:
        if comment_counts is not None:
            comment_count = comment_counts.get(card.id, 0)
        else:
            comment_count = _kanban_comment_counts([card.id]).get(card.id, 0)
    return {
        'id': card.id,
        'list_id': card.list_id,
        'group_id': card.group_id,
        'title': card.title,
        'description': card.description,
        'poll_text': card.poll_text,
        'due_date': card.due_date.isoformat() if card.due_date else None,
        'position': card.position,
        'archived': bool(card.archived_at),
        'completed': bool(card.completed_at),
        'is_template': bool(card.is_template),
        'cover': cover,
        'cover_attachment_id': card.cover_attachment_id,
        'labels': [
            {'id': cl.label.id, 'name': cl.label.name, 'color': cl.label.color}
            for cl in card.card_labels if cl.label
        ],
        'assignees': [_user_brief(a.user, share_token=share_token) for a in card.assignees if a.user],
        'checklist': _checklist_progress(card),
        'attachment_count': len(card.attachments),
        'comment_count': comment_count,
        'vote_count': len(card.votes),
        'voted_by_me': bool(
            getattr(current_user, 'is_authenticated', False)
            and any(v.user_id == current_user.id for v in card.votes)
        ),
        'search_text': card_search_text(card),
    }


def _parse_custom_field_options(raw, field_type: str) -> str | None:
    if field_type != 'select':
        return None
    opts: list[str] = []
    if isinstance(raw, list):
        opts = [str(x).strip() for x in raw if str(x).strip()]
    else:
        text = (raw or '').strip()
        if text:
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    opts = [str(x).strip() for x in parsed if str(x).strip()]
                else:
                    opts = [ln.strip() for ln in text.splitlines() if ln.strip()]
            except Exception:
                opts = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return json.dumps(opts)


def _serialize_custom_field(field: KanbanCustomField) -> dict:
    options = []
    if field.options:
        try:
            parsed = json.loads(field.options)
            if isinstance(parsed, list):
                options = [str(x) for x in parsed]
        except Exception:
            options = [ln.strip() for ln in field.options.splitlines() if ln.strip()]
    return {
        'id': field.id,
        'board_id': field.board_id,
        'card_id': field.card_id,
        'category_id': field.category_id,
        'field_type': field.field_type,
        'label': field.label,
        'position': field.position,
        'options': options,
        'placeholder': field.placeholder,
    }


def _serialize_card_detail(card: KanbanCard, share_token: str | None = None) -> dict:
    from app.utils.markdown import process_markdown

    card = _reload_with_options(KanbanCard, card, *_card_detail_load_options())
    token = share_token if share_token is not None else _share_token_from_request()
    data = _serialize_card_summary(card, share_token=token)
    raw_desc = (card.description or '').strip()
    data.update({
        'description_html': process_markdown(card.description, wiki_mode=False) if raw_desc else '',
        'checklists': [
            {
                'id': cl.id,
                'title': cl.title,
                'position': cl.position,
                'items': [_serialize_checklist_item(it) for it in cl.items],
            }
            for cl in card.checklists
        ],
        'attachments': [_serialize_attachment(a, share_token=token) for a in card.attachments],
        'custom_field_values': {str(fv.field_id): fv.value for fv in card.field_values},
        'custom_fields': [
            _serialize_custom_field(f)
            for f in (
                [enabled.field for enabled in card.enabled_fields if enabled.field]
                + list(card.local_fields)
            )
        ],
        'enabled_field_ids': [e.field_id for e in card.enabled_fields],
        'cover_attachment_id': card.cover_attachment_id,
        'board_id': card.list.board_id if card.list else None,
        'list_title': card.list.title if card.list else None,
    })
    return data


def _serialize_group(group: KanbanCardGroup) -> dict:
    return {
        'id': group.id,
        'list_id': group.list_id,
        'title': group.title,
        'position': group.position,
        'is_collapsed': bool(group.is_collapsed),
    }


def _serialize_list(
    lst: KanbanList,
    include_archived_cards: bool = False,
    share_token: str | None = None,
    *,
    comment_counts: dict[int, int] | None = None,
    already_loaded: bool = False,
) -> dict:
    if not already_loaded:
        lst = _reload_with_options(KanbanList, lst, *_list_full_load_options())
    cards = _visible_cards_in_list(lst, include_archived_cards)
    if comment_counts is None:
        comment_counts = _kanban_comment_counts([c.id for c in cards])
    return {
        'id': lst.id,
        'title': lst.title,
        'position': lst.position,
        'archived': bool(lst.archived_at),
        'new_cards_position': (lst.new_cards_position or 'bottom'),
        'default_custom_field_ids': lst.get_default_custom_field_ids(),
        'groups': [_serialize_group(g) for g in (lst.groups or [])],
        'card_count': len(cards),
        'cards': [
            _serialize_card_summary(c, share_token=share_token, comment_counts=comment_counts)
            for c in cards
        ],
    }


def _serialize_board(
    board: KanbanBoard,
    *,
    full: bool = False,
    share_token: str | None = None,
    only_list_id: int | None = None,
    only_card_id: int | None = None,
) -> dict:
    if full:
        board = _reload_with_options(KanbanBoard, board, *_board_full_load_options())
    scoped_share = only_list_id is not None or only_card_id is not None
    data = {
        'id': board.id,
        'public_id': None if scoped_share else board.public_id,
        'title': '' if scoped_share else board.title,
        'description': None if scoped_share else board.description,
        'cover_path': None if scoped_share else _board_cover_url(board),
        'has_cover_image': False if scoped_share else bool(_board_cover_url(board)),
        'background': board.background or 'teal',
        'background_css': _board_background_css(board),
        'visibility': board.visibility,
        'team_id': None if scoped_share else board.team_id,
        'team_name': None if scoped_share else (board.team.name if board.team else None),
        'closed': bool(board.closed_at),
        'created_at': board.created_at.isoformat() if board.created_at else None,
        'member_count': 0 if scoped_share else len(get_board_member_roles(board)),
        'url': None if scoped_share else url_for('kanban.board', board_id=board.public_id or board.id),
    }
    if full:
        if only_card_id is not None:
            lists = []
        elif only_list_id is not None:
            lists = [lst for lst in board.lists if not lst.archived_at and lst.id == only_list_id]
        else:
            lists = [lst for lst in board.lists if not lst.archived_at]
        comment_counts = _kanban_comment_counts([
            card.id
            for lst in lists
            for card in _visible_cards_in_list(lst)
        ])
        data['lists'] = [
            _serialize_list(
                lst,
                share_token=share_token,
                comment_counts=comment_counts,
                already_loaded=True,
            )
            for lst in lists
        ]
        data['labels'] = [
            {'id': lb.id, 'name': lb.name, 'color': lb.color, 'position': lb.position}
            for lb in sorted(board.labels, key=lambda x: x.position)
        ]
        data['members'] = [] if (only_card_id is not None or only_list_id is not None) else _serialize_board_members(board, share_token=share_token)
        if share_token:
            share = get_share_by_token(share_token)
            share_ok = bool(share and not share_is_expired(share))
            if only_card_id is not None:
                data['share_scope'] = 'card'
                data['shared_card_id'] = only_card_id
                shared_card = db.session.get(KanbanCard, only_card_id)
                data['title'] = shared_card.title if shared_card else ''
                data['shared_card'] = _serialize_card_detail(shared_card, share_token=share_token) if shared_card else None
                data['can_edit'] = bool(
                    share_ok
                    and share.resource_type == 'kanban_card'
                    and str(share.resource_id) == str(only_card_id)
                    and share.mode == 'edit'
                )
            elif only_list_id is not None:
                data['share_scope'] = 'list'
                data['shared_list_id'] = only_list_id
                data['title'] = lists[0].title if lists else ''
                data['can_edit'] = bool(
                    share_ok
                    and share.resource_type == 'kanban_list'
                    and str(share.resource_id) == str(only_list_id)
                    and share.mode == 'edit'
                )
            else:
                data['share_scope'] = 'board'
                data['can_edit'] = bool(
                    share_ok
                    and share.resource_type == 'kanban_board'
                    and str(share.resource_id) == str(board.id)
                    and share.mode == 'edit'
                )
            data['can_manage'] = False
        else:
            data['can_edit'] = _can_edit_board_ctx(board)
            data['can_manage'] = _can_manage_board_ctx(board)
            from app.utils.public_share import get_shares_for_resource
            data['has_public_board_share'] = any(
                s.enabled and not share_is_expired(s)
                for s in get_shares_for_resource('kanban_board', board.id)
            )
        data['custom_fields'] = [_serialize_custom_field(f) for f in board.custom_fields]
        data['custom_field_categories'] = [
            {'id': c.id, 'name': c.name, 'position': c.position}
            for c in board.custom_field_categories
        ]
        data['share_token'] = share_token
    return data


def find_board(board_ref) -> KanbanBoard | None:
    if not board_ref:
        return None
    ref_str = str(board_ref).strip()
    if not ref_str:
        return None
    board = KanbanBoard.query.filter_by(public_id=ref_str).first()
    if not board and ref_str.isdigit():
        board = KanbanBoard.query.get(int(ref_str))
    return board


def _require_board_view(board_id):
    from app.utils.kanban_access import is_kanban_module_enabled
    if not is_kanban_module_enabled():
        return None, (jsonify({'error': 'Forbidden', 'code': 'module_disabled'}), 403)
    board = find_board(board_id)
    if not board:
        return None, (jsonify({'error': 'Not found'}), 404)
    if _get_valid_share_for_board(board.id):
        return board, None
    if not current_user.is_authenticated:
        return None, (jsonify({'error': 'Unauthorized'}), 401)
    if board.closed_at:
        if not can_manage_board(current_user, board):
            return None, (jsonify({'error': 'Not found'}), 404)
    elif not can_view_board(current_user, board):
        return None, (jsonify({'error': 'Not found'}), 404)
    return board, None


def _require_board_edit(board_id):
    board, err = _require_board_view(board_id)
    if err:
        return None, err
    if _can_edit_board_ctx(board):
        return board, None
    if not current_user.is_authenticated:
        return None, (jsonify({'error': 'Unauthorized'}), 401)
    return None, (jsonify({'error': 'Forbidden'}), 403)


def _require_board_manage(board_id):
    board, err = _require_board_view(board_id)
    if err:
        return None, err
    if can_manage_board(current_user, board):
        return board, None
    if not current_user.is_authenticated:
        return None, (jsonify({'error': 'Unauthorized'}), 401)
    return None, (jsonify({'error': 'Forbidden'}), 403)


def _require_card_view(card_id: int):
    from app.utils.kanban_access import is_kanban_module_enabled
    if not is_kanban_module_enabled():
        return None, (jsonify({'error': 'Forbidden', 'code': 'module_disabled'}), 403)
    card = KanbanCard.query.get(card_id)
    if not card or not card.list or not card.list.board:
        return None, (jsonify({'error': 'Not found'}), 404)
    if _get_valid_share_for_card(card):
        return card, None
    board, err = _require_board_view(card.list.board.id)
    if err:
        return None, err
    return card, None


def _require_card_edit(card_id: int):
    card, err = _require_card_view(card_id)
    if err:
        return None, err
    if not _can_edit_card_ctx(card):
        if not current_user.is_authenticated:
            return None, (jsonify({'error': 'Unauthorized'}), 401)
        return None, (jsonify({'error': 'Forbidden'}), 403)
    return card, None


def _require_list_edit(list_id: int):
    from app.utils.kanban_access import is_kanban_module_enabled
    if not is_kanban_module_enabled():
        return None, (jsonify({'error': 'Forbidden', 'code': 'module_disabled'}), 403)
    lst = db.session.get(KanbanList, list_id)
    if not lst or not lst.board:
        return None, (jsonify({'error': 'Not found'}), 404)
    if _get_valid_share_for_list(lst):
        if _can_edit_list_ctx(lst):
            return lst, None
        return None, (jsonify({'error': 'Forbidden'}), 403)
    board, err = _require_board_edit(lst.board.id)
    if err:
        return None, err
    return lst, None


def _track_view(board: KanbanBoard):
    if not current_user.is_authenticated:
        return
    from sqlalchemy.exc import IntegrityError
    now = portal_now_naive()
    view = KanbanBoardView.query.filter_by(board_id=board.id, user_id=current_user.id).first()
    if view:
        view.viewed_at = now
    else:
        try:
            with db.session.begin_nested():
                db.session.add(KanbanBoardView(board_id=board.id, user_id=current_user.id, viewed_at=now))
                db.session.flush()
        except IntegrityError:
            existing = KanbanBoardView.query.filter_by(board_id=board.id, user_id=current_user.id).first()
            if existing:
                existing.viewed_at = now
    board.last_viewed_at = now


def _share_auth_digest(password_hash: str) -> str:
    return hashlib.sha256(password_hash.encode('utf-8')).hexdigest()[:16]


def _share_guest_ok(token: str, share: PublicShare | None = None) -> bool:
    val = session.get(f'share_auth_{token}')
    if not val:
        return False
    if share is None:
        share = get_share_by_token(token)
    if not share or not share.password_hash:
        return bool(val)
    return hmac.compare_digest(str(val), _share_auth_digest(share.password_hash))


def _user_kanban_teams(user):
    if VISIBILITY_TEAM not in get_allowed_visibilities(user):
        return []
    from app.utils.team_module_settings import is_team_section_enabled
    team_ids = [m.team_id for m in TeamMember.query.filter_by(user_id=user.id).all()]
    led_ids = [t.id for t in Team.query.filter_by(leader_id=user.id).all()]
    all_ids = {tid for tid in (set(team_ids) | set(led_ids)) if is_team_section_enabled(tid, 'kanban')}
    if not all_ids:
        return []
    return Team.query.filter(Team.id.in_(all_ids)).order_by(Team.name).all()


def _user_may_use_team(user, team_id: int) -> bool:
    return any(t.id == team_id for t in _user_kanban_teams(user))


def _parse_int(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_int_list(raw) -> list[int]:
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[int] = []
    for item in raw:
        val = _parse_int(item)
        if val is not None:
            out.append(val)
    return out


__all__ = [
    '_share_token_from_request',
    '_get_valid_share_for_board',
    '_actor_user_id',
    '_enqueue_kanban_notify',
    '_can_view_board_ctx',
    '_can_edit_board_ctx',
    '_can_manage_board_ctx',
    'kanban_board_cover_url',
    'login_or_share_required',
    '_kanban_sse_url',
    '_emit_board',
    '_log_activity',
    '_upload_root',
    '_boards_upload_root',
    '_board_cover_file_path',
    '_board_cover_url',
    '_board_background_css',
    '_delete_board_cover_file',
    '_resolve_kanban_file_path',
    '_referenced_kanban_file_paths',
    '_collect_board_file_paths',
    '_collect_list_file_paths',
    '_collect_card_file_paths',
    '_cleanup_unreferenced_kanban_files',
    '_serialize_board_members',
    '_user_brief',
    '_attachment_url',
    '_serialize_attachment',
    '_checklist_progress',
    '_serialize_checklist_item',
    '_serialize_card_summary',
    '_parse_custom_field_options',
    '_serialize_custom_field',
    '_serialize_card_detail',
    '_serialize_list',
    '_serialize_board',
    'find_board',
    '_require_board_view',
    '_require_board_edit',
    '_require_board_manage',
    '_require_card_view',
    '_require_card_edit',
    '_require_list_edit',
    '_track_view',
    '_share_auth_digest',
    '_share_guest_ok',
    '_user_kanban_teams',
    '_user_may_use_team',
    '_parse_int',
    '_parse_int_list',
]
