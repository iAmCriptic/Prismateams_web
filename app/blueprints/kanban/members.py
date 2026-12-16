from __future__ import annotations

import json
import os
from datetime import datetime
from flask import (
    abort,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy.orm import joinedload
from werkzeug.security import check_password_hash, generate_password_hash
from app import db, limiter
from app.models.public_share import PublicShare
from app.models.kanban import (
    KanbanActivity,
    KanbanActivityRead,
    KanbanBoard,
    KanbanBoardMember,
    KanbanBoardTemplate,
    KanbanCard,
    KanbanList,
)
from app.models.team import Team
from app.models.user import User
from app.utils.access_control import check_module_access, has_module_access
from app.utils.common import portal_now_naive
from app.utils.i18n import translate
from app.utils.kanban_access import accessible_boards_query, can_manage_board, get_board_member_roles
from app.utils.public_share import (
    generate_unique_share_token,
    get_share_by_token,
    get_shares_for_resource,
    serialize_share_link,
    share_is_expired,
)
from app.blueprints.kanban._bp import BOARD_BACKGROUNDS, kanban_bp
from app.blueprints.kanban.helpers import (
    _actor_user_id,
    _board_background_css,
    _board_cover_url,
    _board_full_load_options,
    _emit_board,
    _log_activity,
    _parse_int,
    _parse_int_list,
    _reload_with_options,
    _require_board_manage,
    _require_board_view,
    _serialize_board,
    _serialize_board_members,
    _share_auth_digest,
    _share_guest_ok,
    _user_brief,
    card_search_text,
    kanban_activity_label,
    login_or_share_required,
)

@kanban_bp.route('/api/boards/<int:board_id>/members', methods=['GET', 'POST'])
@login_required
@check_module_access('module_kanban')
def api_board_members(board_id):
    board, err = _require_board_view(board_id)
    if err:
        return err
    if request.method == 'GET':
        my_member = KanbanBoardMember.query.filter_by(board_id=board.id, user_id=current_user.id).first()
        can_transfer = bool(
            (board.created_by and board.created_by == current_user.id)
            or getattr(current_user, 'is_admin', False)
            or (my_member is not None and my_member.role == 'owner')
        )
        return jsonify({
            'members': _serialize_board_members(board),
            'can_manage': can_manage_board(current_user, board),
            'can_transfer_ownership': can_transfer,
            'visibility': board.visibility,
            'team_name': board.team.name if (board.team or board.team_id) else None,
            'created_by': board.created_by,
        })
    if not can_manage_board(current_user, board):
        return jsonify({'error': 'Forbidden'}), 403
    data = request.get_json(silent=True) or {}
    try:
        user_id = int(data['user_id'])
    except (KeyError, TypeError, ValueError):
        return jsonify({'error': 'User ID required'}), 400

    target_user = User.query.get(user_id)
    if not target_user or not target_user.is_active:
        return jsonify({'error': 'User not found or inactive'}), 404
    if not has_module_access(target_user, 'module_kanban'):
        return jsonify({'error': 'User does not have access to Boards module'}), 400

    role = (data.get('role') or 'member').strip().lower()
    if user_id == board.created_by:
        role = 'owner'
    elif role == 'owner':
        return jsonify({'error': 'Forbidden'}), 403
    elif role not in ('admin', 'member'):
        role = 'member'
    existing = KanbanBoardMember.query.filter_by(board_id=board.id, user_id=user_id).first()
    is_update = existing is not None
    if existing:
        existing.role = role
    else:
        db.session.add(KanbanBoardMember(board_id=board.id, user_id=user_id, role=role))
    role_labels = {'owner': 'Inhaber', 'admin': 'Administrator', 'member': 'Mitglied'}
    user_name = target_user.full_name or target_user.email
    act_type = 'member_updated' if is_update else 'member_added'
    _log_activity(board.id, act_type, f"{user_id}::{user_name} ({role_labels.get(role, role)})")
    db.session.commit()
    _emit_board(board.id, 'members_updated', {'board_id': board.id})
    return jsonify({
        'success': True,
        'members': _serialize_board_members(board),
    })


@kanban_bp.route('/api/boards/<int:board_id>/transfer-ownership', methods=['POST'])
@login_required
@check_module_access('module_kanban')
def api_transfer_board_ownership(board_id):
    board, err = _require_board_view(board_id)
    if err:
        return err
    my_member = KanbanBoardMember.query.filter_by(board_id=board.id, user_id=current_user.id).first()
    if board.created_by:
        is_owner = bool(
            board.created_by == current_user.id
            or getattr(current_user, 'is_admin', False)
        )
    else:
        is_owner = bool(
            getattr(current_user, 'is_admin', False)
            or (my_member is not None and my_member.role == 'owner')
        )
    if not is_owner:
        return jsonify({'error': 'Forbidden'}), 403
    data = request.get_json(silent=True) or {}
    try:
        new_owner_id = int(data['user_id'])
    except (KeyError, TypeError, ValueError):
        return jsonify({'error': 'User ID required'}), 400
    target_user = User.query.get(new_owner_id)
    if not target_user or not target_user.is_active:
        return jsonify({'error': 'User not found or inactive'}), 404
    if not has_module_access(target_user, 'module_kanban'):
        return jsonify({'error': 'User does not have access to Boards module'}), 400

    old_creator_id = board.created_by
    for m in KanbanBoardMember.query.filter_by(board_id=board.id, role='owner').all():
        if m.user_id != new_owner_id:
            m.role = 'admin'
    if old_creator_id and old_creator_id != new_owner_id:
        old_creator_member = KanbanBoardMember.query.filter_by(board_id=board.id, user_id=old_creator_id).first()
        if old_creator_member is None:
            db.session.add(KanbanBoardMember(board_id=board.id, user_id=old_creator_id, role='admin'))
        elif old_creator_member.role == 'owner':
            old_creator_member.role = 'admin'

    board.created_by = new_owner_id
    target_member = KanbanBoardMember.query.filter_by(board_id=board.id, user_id=new_owner_id).first()
    if target_member is None:
        db.session.add(KanbanBoardMember(board_id=board.id, user_id=new_owner_id, role='owner'))
    else:
        target_member.role = 'owner'

    target_name = target_user.full_name or target_user.email
    _log_activity(board.id, 'ownership_transferred', f"{new_owner_id}::{target_name}")
    db.session.commit()
    _emit_board(board.id, 'members_updated', {'board_id': board.id})
    _emit_board(board.id, 'board_updated', _serialize_board(board, full=True))
    return jsonify({
        'success': True,
        'created_by': board.created_by,
        'members': _serialize_board_members(board),
    })


@kanban_bp.route('/api/boards/<int:board_id>/candidate_users')
@login_required
@check_module_access('module_kanban')
def api_candidate_users(board_id):
    board, err = _require_board_view(board_id)
    if err:
        return err
    if not can_manage_board(current_user, board):
        return jsonify({'error': 'Forbidden'}), 403

    q = (request.args.get('q') or '').strip().lower()
    all_users = User.query.filter_by(is_active=True).order_by(User.first_name, User.last_name).all()
    existing_roles = get_board_member_roles(board)

    candidates = []
    for u in all_users:
        if not has_module_access(u, 'module_kanban'):
            continue
        display_name = u.full_name or u.email or f'User {u.id}'
        search_haystack = f"{display_name} {u.email or ''}".lower()
        if q and q not in search_haystack:
            continue
        brief = _user_brief(u)
        if not brief:
            continue
        brief['is_member'] = u.id in existing_roles
        brief['current_role'] = existing_roles.get(u.id)
        candidates.append(brief)

    return jsonify({'users': candidates})


@kanban_bp.route('/api/boards/<int:board_id>/members/<int:user_id>', methods=['DELETE'])
@login_required
@check_module_access('module_kanban')
def api_remove_member(board_id, user_id):
    board, err = _require_board_view(board_id)
    if err:
        return err
    if not can_manage_board(current_user, board):
        return jsonify({'error': 'Forbidden'}), 403
    if user_id == board.created_by:
        return jsonify({'error': 'Der Board-Ersteller kann nicht entfernt werden'}), 400
    m = KanbanBoardMember.query.filter_by(board_id=board.id, user_id=user_id).first()
    if m:
        target_user = User.query.get(user_id)
        user_name = (target_user.full_name or target_user.email) if target_user else str(user_id)
        db.session.delete(m)
        _log_activity(board.id, 'member_removed', f"{user_id}::{user_name}")
        db.session.commit()
        _emit_board(board.id, 'members_updated', {'board_id': board.id})
    return jsonify({
        'success': True,
        'members': _serialize_board_members(board),
    })


@kanban_bp.route('/api/boards/<int:board_id>/activity')
@login_or_share_required
def api_board_activity(board_id):
    board, err = _require_board_view(board_id)
    if err:
        return err
    card_id = request.args.get('card_id', type=int)
    q = KanbanActivity.query.filter_by(board_id=board.id).options(joinedload(KanbanActivity.user))
    if card_id:
        q = q.filter_by(card_id=card_id)
    rows = q.order_by(KanbanActivity.created_at.desc()).limit(100).all()
    return jsonify({
        'activities': [
            {
                'id': a.id,
                'action': a.action,
                'action_label': _activity_label(a.action),
                'detail': a.detail,
                'card_id': a.card_id,
                'user': _user_brief(a.user),
                'created_at': a.created_at.isoformat() if a.created_at else None,
                'created_at_display': a.created_at.strftime('%d.%m.%Y, %H:%M') if a.created_at else None,
            }
            for a in rows
        ]
    })


def _activity_label(action: str) -> str:
    from .helpers import kanban_activity_label
    return kanban_activity_label(action)


def _relative_time_de(dt) -> str:
    if not dt:
        return ''
    now = datetime.utcnow()
    diff = now - dt
    seconds = int(diff.total_seconds())
    if seconds < 0 or seconds < 45:
        return 'gerade eben'
    minutes = seconds // 60
    if minutes < 60:
        return 'vor 1 Minute' if minutes == 1 else f'vor {minutes} Minuten'
    hours = minutes // 60
    if hours < 24:
        return 'vor 1 Stunde' if hours == 1 else f'vor {hours} Stunden'
    days = hours // 24
    if days == 1:
        return f'Gestern, {dt.strftime("%H:%M")}'
    if days < 7:
        return f'vor {days} Tagen'
    return dt.strftime('%d.%m.%Y, %H:%M')


def _format_notification_text(activity: KanbanActivity, current_user) -> tuple[str, bool]:
    action = activity.action
    detail = activity.detail or ''
    is_me = bool(activity.user_id and activity.user_id == current_user.id)
    actor_name = activity.user.full_name if (activity.user and activity.user.full_name) else (
        activity.user.email if activity.user else 'Jemand'
    )

    prefix = "Du hast" if is_me else "Hat"
    is_for_me = False

    target_id = None
    target_name = detail
    rest = ''
    if '::' in detail:
        parts = detail.split('::')
        try:
            target_id = int(parts[0].strip())
            target_name = parts[1].strip()
            if len(parts) > 2:
                rest = '::'.join(parts[2:]).strip()
        except (ValueError, TypeError):
            pass

    my_name = (current_user.full_name or '').lower().strip()
    my_email = (current_user.email or '').lower().strip()
    t_name_lower = (target_name or '').lower().strip()

    user_matches_target = (target_id is not None and target_id == current_user.id) or (
        bool(t_name_lower) and (
            (bool(my_name) and (t_name_lower == my_name or t_name_lower.startswith(my_name))) or
            (bool(my_email) and t_name_lower == my_email)
        )
    )

    if user_matches_target and not is_me:
        is_for_me = True

    if action == 'member_added':
        if user_matches_target:
            return ("Hat Sie zum Board hinzugefügt", True) if not is_me else ("Du wurdest zum Board hinzugefügt", False)
        return (f"{prefix} {target_name or detail} zum Board hinzugefügt", False)

    elif action == 'member_removed':
        if user_matches_target:
            return ("Hat Sie vom Board entfernt", True) if not is_me else ("Du wurdest vom Board entfernt", False)
        return (f"{prefix} {target_name or detail} vom Board entfernt", False)

    elif action == 'member_updated':
        if user_matches_target:
            return (f"Hat Ihre Rolle geändert ({rest or target_name})", True) if not is_me else (f"Deine Rolle wurde geändert ({rest or target_name})", False)
        return (f"{prefix} die Rolle von {target_name} geändert", False)

    elif action == 'assignee_added':
        if user_matches_target:
            return ("Hat Sie dieser Karte zugewiesen", True) if not is_me else ("Du hast dich dieser Karte zugewiesen", False)
        return (f"{prefix} {target_name} dieser Karte zugewiesen", False)

    elif action == 'assignee_removed':
        if user_matches_target:
            return ("Hat Ihre Zuweisung zu dieser Karte entfernt", True) if not is_me else ("Du hast deine Zuweisung entfernt", False)
        return (f"{prefix} {target_name} von dieser Karte entfernt", False)

    elif action == 'checklist_assignee_added':
        parts = detail.split('::')
        item_text = parts[3].strip() if len(parts) > 3 else (rest or 'Aufgabe')
        cl_name = parts[2].strip() if len(parts) > 2 else 'Checkliste'
        if user_matches_target:
            return (f"Hat Ihnen '{item_text}' auf der Checkliste '{cl_name}' zugewiesen", True) if not is_me else (f"Du hast dir '{item_text}' zugewiesen", False)
        return (f"{prefix} {target_name} '{item_text}' auf der Checkliste '{cl_name}' zugewiesen", False)

    elif action == 'checklist_assignee_removed':
        parts = detail.split('::')
        item_text = parts[3].strip() if len(parts) > 3 else (rest or 'Aufgabe')
        cl_name = parts[2].strip() if len(parts) > 2 else 'Checkliste'
        if user_matches_target:
            return (f"Hat Ihre Zuweisung für '{item_text}' auf '{cl_name}' entfernt", True) if not is_me else (f"Du hast deine Zuweisung für '{item_text}' entfernt", False)
        return (f"{prefix} die Zuweisung von {target_name} für '{item_text}' entfernt", False)

    elif action == 'attachment_added':
        return (f"{prefix} '{detail}' angehängt", False)

    elif action == 'attachment_deleted':
        return (f"{prefix} Anhang '{detail}' gelöscht", False)

    elif action == 'card_moved':
        if '→' in detail:
            src, dst = detail.split('→', 1)
            return (f"{prefix} die Karte nach '{dst.strip()}' verschoben", False)
        return (f"{prefix} die Karte nach '{detail}' verschoben", False)

    elif action == 'card_created':
        return (f"{prefix} die Karte erstellt", False)

    elif action == 'card_completed':
        return (f"{prefix} die Karte als erledigt markiert", False)

    elif action == 'card_uncompleted':
        return (f"{prefix} die Karte wieder als offen markiert", False)

    elif action == 'checklist_added':
        return (f"{prefix} Checkliste '{detail}' hinzugefügt", False)

    elif action == 'checklist_deleted':
        return (f"{prefix} Checkliste '{detail}' gelöscht", False)

    elif action == 'checklist_item_added':
        return (f"{prefix} '{detail}' zur Checkliste hinzugefügt", False)

    elif action == 'checklist_item_completed':
        return (f"{prefix} '{detail}' erledigt", False)

    elif action == 'checklist_item_uncompleted':
        return (f"{prefix} '{detail}' wieder als offen markiert", False)

    elif action == 'comment_added':
        return (f"{prefix} einen Kommentar hinterlassen: \"{detail}\"", False)

    elif action == 'due_date_updated':
        return (f"{prefix} das Fälligkeitsdatum aktualisiert", False)

    elif action == 'due_date_cleared':
        return (f"{prefix} das Fälligkeitsdatum entfernt", False)

    elif action == 'label_added':
        return (f"{prefix} Label '{detail}' zugewiesen", False)

    elif action == 'label_removed':
        return (f"{prefix} Label '{detail}' entfernt", False)

    elif action == 'card_updated':
        return (f"{prefix} die Karte aktualisiert", False)

    elif action == 'board_updated':
        if detail and detail.lstrip().startswith('{'):
            try:
                parsed = json.loads(detail)
                if isinstance(parsed, dict) and 'visibility' in parsed:
                    vis_map = {'private': 'Privat', 'team': 'Team', 'public': 'Öffentlich'}
                    vis_label = vis_map.get(parsed.get('visibility'), str(parsed.get('visibility') or ''))
                    team_id = parsed.get('team_id')
                    if parsed.get('visibility') == 'team' and team_id:
                        team = Team.query.get(team_id)
                        if team and team.name:
                            vis_label = f"Team ({team.name})"
                    return (f"{prefix} die Board-Sichtbarkeit auf '{vis_label}' geändert", False)
            except (ValueError, TypeError):
                pass
        return (f"{prefix} das Board aktualisiert", False)

    elif action == 'ownership_transferred':
        if user_matches_target:
            return ("Hat Ihnen die Eigentumsrechte am Board übertragen", True) if not is_me else ("Du hast die Eigentumsrechte am Board übernommen", False)
        return (f"{prefix} die Eigentumsrechte an {target_name or detail} übertragen", False)

    return (f"{prefix} {_activity_label(action)}: {detail}" if detail else f"{prefix} {_activity_label(action)}", False)


def _get_unread_notifications_count(board_id: int, user_id: int) -> int:
    try:
        from sqlalchemy import select
        read_subq = select(KanbanActivityRead.activity_id).filter_by(user_id=user_id)
        return (
            KanbanActivity.query
            .filter(KanbanActivity.board_id == board_id)
            .filter(KanbanActivity.user_id != user_id)
            .filter(KanbanActivity.id.not_in(read_subq))
            .count()
        )
    except Exception:
        return 0


@kanban_bp.route('/api/boards/<int:board_id>/notifications')
@login_required
@check_module_access('module_kanban')
def api_board_notifications(board_id):
    board, err = _require_board_view(board_id)
    if err:
        return err

    unread_only = request.args.get('unread_only') in ('1', 'true', 'True')
    limit = min(request.args.get('limit', 50, type=int), 100)

    try:
        read_ids = set(
            r[0] for r in db.session.query(KanbanActivityRead.activity_id)
            .filter_by(user_id=current_user.id)
            .all()
        )
    except Exception:
        read_ids = set()

    q = (
        KanbanActivity.query
        .filter_by(board_id=board.id)
        .options(
            joinedload(KanbanActivity.user),
            joinedload(KanbanActivity.card).joinedload(KanbanCard.list),
        )
        .order_by(KanbanActivity.created_at.desc())
    )

    rows = q.limit(limit * 2 if unread_only else limit).all()

    items = []
    for a in rows:
        is_own = bool(a.user_id and a.user_id == current_user.id)
        is_read = is_own or (a.id in read_ids)
        if unread_only and is_read:
            continue

        action_text, is_for_me = _format_notification_text(a, current_user)
        card_obj = a.card
        list_title = card_obj.list.title if (card_obj and card_obj.list) else None

        items.append({
            'id': a.id,
            'board_id': board.id,
            'board_title': board.title,
            'card_id': a.card_id,
            'card_title': card_obj.title if card_obj else None,
            'list_title': list_title,
            'actor': _user_brief(a.user),
            'action': a.action,
            'action_text': action_text,
            'detail': a.detail,
            'is_read': is_read,
            'is_own': is_own,
            'is_for_me': is_for_me,
            'created_at': a.created_at.isoformat() if a.created_at else None,
            'created_at_relative': _relative_time_de(a.created_at),
            'created_at_display': a.created_at.strftime('%d.%m.%Y, %H:%M') if a.created_at else None,
        })
        if len(items) >= limit:
            break

    unread_count = _get_unread_notifications_count(board.id, current_user.id)

    return jsonify({
        'notifications': items,
        'unread_count': unread_count,
    })


@kanban_bp.route('/api/boards/<int:board_id>/notifications/mark_read', methods=['POST'])
@login_required
@check_module_access('module_kanban')
def api_mark_notifications_read(board_id):
    board, err = _require_board_view(board_id)
    if err:
        return err

    data = request.get_json(silent=True) or {}
    activity_id = data.get('activity_id')
    mark_all = data.get('all', False)
    now = portal_now_naive()

    if mark_all:
        activities = KanbanActivity.query.filter_by(board_id=board.id).all()
        existing_read_ids = {
            r[0] for r in db.session.query(KanbanActivityRead.activity_id)
            .filter_by(user_id=current_user.id)
            .filter(KanbanActivityRead.activity_id.in_([a.id for a in activities]))
            .all()
        } if activities else set()
        for a in activities:
            if a.id not in existing_read_ids:
                db.session.add(KanbanActivityRead(activity_id=a.id, user_id=current_user.id, read_at=now))
        db.session.commit()
    elif activity_id:
        try:
            aid = int(activity_id)
        except (ValueError, TypeError):
            return jsonify({'error': 'Invalid activity_id'}), 400
        act = KanbanActivity.query.filter_by(id=aid, board_id=board.id).first()
        if not act:
            return jsonify({'error': 'Not found'}), 404
        existing = KanbanActivityRead.query.filter_by(activity_id=aid, user_id=current_user.id).first()
        if not existing:
            db.session.add(KanbanActivityRead(activity_id=aid, user_id=current_user.id, read_at=now))
            db.session.commit()

    unread_count = _get_unread_notifications_count(board.id, current_user.id)
    return jsonify({
        'success': True,
        'unread_count': unread_count,
    })


@kanban_bp.route('/api/boards/<int:board_id>/notifications/count')
@login_required
@check_module_access('module_kanban')
def api_board_notifications_count(board_id):
    board, err = _require_board_view(board_id)
    if err:
        return err
    count = _get_unread_notifications_count(board.id, current_user.id)
    return jsonify({'unread_count': count})


@kanban_bp.route('/api/boards/<int:board_id>/notification-preference', methods=['GET', 'PATCH'])
@login_required
@check_module_access('module_kanban')
def api_board_notification_preference(board_id):
    from app.models.kanban import KanbanBoardNotificationPreference

    board, err = _require_board_view(board_id)
    if err:
        return err

    if request.method == 'GET':
        pref = KanbanBoardNotificationPreference.query.filter_by(
            board_id=board.id,
            user_id=current_user.id,
        ).first()
        return jsonify({'mode': pref.mode if pref else 'all'})

    data = request.get_json(silent=True) or {}
    mode = (data.get('mode') or '').strip()
    if mode not in ('all', 'mentions_checklist', 'assigned'):
        return jsonify({'error': 'Invalid notification mode'}), 400

    pref = KanbanBoardNotificationPreference.query.filter_by(
        board_id=board.id,
        user_id=current_user.id,
    ).first()
    if not pref:
        pref = KanbanBoardNotificationPreference(
            board_id=board.id,
            user_id=current_user.id,
            mode=mode,
        )
        db.session.add(pref)
    else:
        pref.mode = mode
    db.session.commit()
    return jsonify({'success': True, 'mode': pref.mode})


@kanban_bp.route('/api/boards/unread_counts')
@login_required
@check_module_access('module_kanban')
def api_boards_unread_counts():
    try:
        from sqlalchemy import func, select
        boards = accessible_boards_query(current_user, include_closed=False).with_entities(KanbanBoard.id).all()
        board_ids = [b[0] for b in boards]
        if not board_ids:
            return jsonify({'unread_counts': {}})
        read_subq = select(KanbanActivityRead.activity_id).filter_by(user_id=current_user.id)
        counts = (
            db.session.query(KanbanActivity.board_id, func.count(KanbanActivity.id))
            .filter(KanbanActivity.board_id.in_(board_ids))
            .filter(KanbanActivity.user_id != current_user.id)
            .filter(KanbanActivity.id.not_in(read_subq))
            .group_by(KanbanActivity.board_id)
            .all()
        )
        return jsonify({'unread_counts': {str(bid): cnt for bid, cnt in counts if cnt > 0}})
    except Exception:
        current_app.logger.exception('Failed to fetch kanban unread counts')
        return jsonify({'unread_counts': {}, 'error': 'Internal error'}), 500


@kanban_bp.route('/api/boards/<int:board_id>/filter', methods=['GET', 'POST'])
@login_or_share_required
def api_filter_cards(board_id):
    board, err = _require_board_view(board_id)
    if err:
        return err
    from app.blueprints.kanban.helpers import _board_full_load_options, _reload_with_options, card_search_text
    board = _reload_with_options(KanbanBoard, board, *_board_full_load_options())
    actor_id = _actor_user_id(board)

    data = request.get_json(silent=True) or {}
    q = (data.get('q') if 'q' in data else request.args.get('q') or '').strip().lower()
    label_ids = _parse_int_list(data.get('label_ids'))
    if not label_ids and request.args.get('label_id'):
        lid = _parse_int(request.args.get('label_id'))
        if lid is not None:
            label_ids = [lid]
    assignee_ids = _parse_int_list(data.get('assignee_ids'))
    if not assignee_ids and request.args.get('assignee_id'):
        aid = _parse_int(request.args.get('assignee_id'))
        if aid is not None:
            assignee_ids = [aid]

    no_members = bool(data.get('no_members'))
    assigned_to_me = bool(data.get('assigned_to_me'))
    completed = data.get('completed')
    if completed is None and request.args.get('completed') is not None:
        completed = request.args.get('completed') in ('1', 'true', 'yes')
    no_labels = bool(data.get('no_labels'))

    due = data.get('due') or request.args.get('due')
    activity = data.get('activity')

    matching = []
    matching_list_ids = []
    now = portal_now_naive()
    from datetime import timedelta
    for lst in board.lists:
        if lst.archived_at:
            continue
        list_title_matches = bool(q and q in (lst.title or '').lower())
        if list_title_matches:
            matching_list_ids.append(lst.id)
        list_has_matching_cards = False
        for card in lst.cards:
            if card.archived_at:
                continue
            if q and not list_title_matches:
                if q not in card_search_text(card):
                    continue
            if no_members and card.assignees:
                continue
            if assigned_to_me and not any(a.user_id == actor_id for a in card.assignees):
                continue
            if assignee_ids and not any(a.user_id in assignee_ids for a in card.assignees):
                continue
            if completed is True and not card.completed_at:
                continue
            if completed is False and card.completed_at:
                continue
            if no_labels and card.card_labels:
                continue
            if label_ids and not any(cl.label_id in label_ids for cl in card.card_labels):
                continue
            if due == 'none' and card.due_date:
                continue
            if due == 'overdue' and (not card.due_date or card.due_date >= now):
                continue
            if due == 'day' and (not card.due_date or card.due_date < now or card.due_date > now + timedelta(days=1)):
                continue
            if due == 'week' and (not card.due_date or card.due_date < now or card.due_date > now + timedelta(days=7)):
                continue
            if due == 'month' and (not card.due_date or card.due_date < now or card.due_date > now + timedelta(days=30)):
                continue
            if activity:
                stamp = card.updated_at or card.created_at
                if activity == 'week' and (not stamp or stamp < now - timedelta(days=7)):
                    continue
                if activity == 'two_weeks' and (not stamp or stamp < now - timedelta(days=14)):
                    continue
                if activity == 'four_weeks' and (not stamp or stamp < now - timedelta(days=28)):
                    continue
                if activity == 'none_four_weeks' and stamp and stamp >= now - timedelta(days=28):
                    continue
            matching.append(card.id)
            list_has_matching_cards = True
        if list_has_matching_cards and lst.id not in matching_list_ids:
            matching_list_ids.append(lst.id)
    return jsonify({
        'ok': True,
        'card_ids': matching,
        'list_ids': matching_list_ids,
        'count': len(matching),
    })


@kanban_bp.route('/api/templates', methods=['GET', 'POST'])
@login_required
@check_module_access('module_kanban')
def api_templates():
    if request.method == 'GET':
        rows = KanbanBoardTemplate.query.filter(
            db.or_(
                KanbanBoardTemplate.is_global.is_(True),
                KanbanBoardTemplate.created_by == current_user.id,
            )
        ).order_by(KanbanBoardTemplate.name).all()
        return jsonify({
            'templates': [
                {'id': t.id, 'name': t.name, 'description': t.description, 'is_global': t.is_global}
                for t in rows
            ]
        })
    data = request.get_json(silent=True) or {}
    board_id = data.get('board_id')
    board, err = _require_board_manage(board_id)
    if err:
        return err
    payload = {
        'lists': [{'title': l.title} for l in board.lists if not l.archived_at],
        'labels': [{'name': lb.name, 'color': lb.color} for lb in board.labels],
    }
    tmpl = KanbanBoardTemplate(
        name=(data.get('name') or f'Vorlage: {board.title}').strip(),
        description=(data.get('description') or '').strip() or None,
        payload_json=json.dumps(payload),
        created_by=current_user.id,
        is_global=bool(data.get('is_global')) and getattr(current_user, 'is_admin', False),
    )
    db.session.add(tmpl)
    db.session.commit()
    return jsonify({'success': True, 'id': tmpl.id}), 201


def _serialize_kanban_share(share: PublicShare, *, list_map: dict[int, KanbanList] | None = None, card_map: dict[int, KanbanCard] | None = None) -> dict:
    data = serialize_share_link(share)
    creator = User.query.get(share.created_by) if share.created_by else None
    data['created_by'] = _user_brief(creator)
    data['created_at'] = share.created_at.isoformat() if share.created_at else None
    data['created_at_display'] = share.created_at.strftime('%d.%m.%Y %H:%M') if share.created_at else None
    data['mode_label'] = 'Bearbeiten' if share.mode == 'edit' else 'Nur ansehen'
    if share.resource_type == 'kanban_list':
        lst = list_map.get(share.resource_id) if list_map is not None else db.session.get(KanbanList, share.resource_id)
        data['scope'] = 'list'
        data['scope_id'] = share.resource_id
        data['scope_title'] = lst.title if lst else ''
    elif share.resource_type == 'kanban_card':
        card = card_map.get(share.resource_id) if card_map is not None else db.session.get(KanbanCard, share.resource_id)
        data['scope'] = 'card'
        data['scope_id'] = share.resource_id
        data['scope_title'] = card.title if card else ''
    else:
        data['scope'] = 'board'
        data['scope_id'] = share.resource_id
        data['scope_title'] = ''
    return data


def _board_list_and_card_maps(board: KanbanBoard) -> tuple[dict[int, KanbanList], dict[int, KanbanCard]]:
    lists = KanbanList.query.filter_by(board_id=board.id).all()
    list_map = {lst.id: lst for lst in lists}
    if lists:
        cards = KanbanCard.query.filter(KanbanCard.list_id.in_(list(list_map.keys()))).all()
    else:
        cards = []
    card_map = {c.id: c for c in cards}
    return list_map, card_map


def _find_board_share(board: KanbanBoard, share_id: int) -> PublicShare | None:
    share = db.session.get(PublicShare, share_id)
    if not share:
        return None
    if share.resource_type == 'kanban_board' and int(share.resource_id) == int(board.id):
        return share
    if share.resource_type == 'kanban_list':
        lst = db.session.get(KanbanList, share.resource_id)
        if lst and int(lst.board_id) == int(board.id):
            return share
    if share.resource_type == 'kanban_card':
        card = db.session.get(KanbanCard, share.resource_id)
        if card and card.list and int(card.list.board_id) == int(board.id):
            return share
    return None


@kanban_bp.route('/api/boards/<int:board_id>/shares', methods=['GET', 'POST'])
@login_required
@check_module_access('module_kanban')
def api_board_shares(board_id):
    board, err = _require_board_view(board_id)
    if err:
        return err
    if not can_manage_board(current_user, board):
        return jsonify({'error': 'Forbidden'}), 403

    list_map, card_map = _board_list_and_card_maps(board)

    if request.method == 'GET':
        filters = [
            db.and_(PublicShare.resource_type == 'kanban_board', PublicShare.resource_id == board.id),
        ]
        if list_map:
            filters.append(db.and_(PublicShare.resource_type == 'kanban_list', PublicShare.resource_id.in_(list(list_map.keys()))))
        if card_map:
            filters.append(db.and_(PublicShare.resource_type == 'kanban_card', PublicShare.resource_id.in_(list(card_map.keys()))))
        shares = PublicShare.query.filter(db.or_(*filters)).order_by(PublicShare.id.asc()).all()
        return jsonify({'shares': [_serialize_kanban_share(s, list_map=list_map, card_map=card_map) for s in shares]})

    data = request.get_json(silent=True) or {}
    mode = (data.get('mode') or 'view').strip().lower()
    if mode not in ('view', 'edit'):
        mode = 'view'

    raw_scope = str(data.get('scope') or 'board').strip().lower()
    raw_scope_id = data.get('scope_id')
    if ':' in raw_scope:
        scope_kind, _, scope_id_part = raw_scope.partition(':')
        raw_scope = scope_kind.strip()
        if raw_scope_id is None:
            raw_scope_id = scope_id_part.strip()

    resource_type = 'kanban_board'
    resource_id = board.id
    if raw_scope == 'list':
        try:
            lid = int(raw_scope_id if raw_scope_id is not None else data.get('list_id'))
        except (TypeError, ValueError):
            return jsonify({'error': 'Invalid list'}), 400
        lst = list_map.get(lid)
        if not lst or lst.archived_at:
            return jsonify({'error': 'List not found'}), 404
        resource_type = 'kanban_list'
        resource_id = lst.id
    elif raw_scope == 'card':
        try:
            cid = int(raw_scope_id if raw_scope_id is not None else data.get('card_id'))
        except (TypeError, ValueError):
            return jsonify({'error': 'Invalid card'}), 400
        card = card_map.get(cid)
        if not card or card.archived_at or not card.list or card.list.archived_at:
            return jsonify({'error': 'Card not found'}), 404
        resource_type = 'kanban_card'
        resource_id = card.id

    password = (data.get('password') or '').strip() or None
    expires_at = None
    if data.get('expires_at'):
        try:
            expires_at = datetime.fromisoformat(str(data['expires_at']).replace('Z', ''))
        except ValueError:
            pass
    share = PublicShare(
        resource_type=resource_type,
        resource_id=resource_id,
        mode=mode,
        token=generate_unique_share_token(),
        enabled=True,
        password_hash=generate_password_hash(password) if password else None,
        expires_at=expires_at,
        label=(data.get('label') or '').strip() or None,
        created_by=current_user.id,
    )
    db.session.add(share)
    db.session.commit()
    payload = _serialize_kanban_share(share, list_map=list_map, card_map=card_map)
    if password:
        payload['password'] = password
    return jsonify({'success': True, 'share': payload}), 201


@kanban_bp.route('/api/boards/<int:board_id>/shares/<int:share_id>', methods=['PATCH', 'DELETE'])
@login_required
@check_module_access('module_kanban')
def api_board_share_detail(board_id, share_id):
    board, err = _require_board_view(board_id)
    if err:
        return err
    if not can_manage_board(current_user, board):
        return jsonify({'error': 'Forbidden'}), 403

    share = _find_board_share(board, share_id)
    if not share:
        return jsonify({'error': 'Not found'}), 404

    if request.method == 'DELETE':
        db.session.delete(share)
        db.session.commit()
        return jsonify({'success': True})

    data = request.get_json(silent=True) or {}
    if 'mode' in data:
        mode = (data.get('mode') or 'view').strip().lower()
        if mode in ('view', 'edit'):
            share.mode = mode
    new_password = None
    if data.get('clear_password'):
        share.password_hash = None
    elif 'password' in data:
        raw = (data.get('password') or '').strip()
        if raw:
            share.password_hash = generate_password_hash(raw)
            new_password = raw
    if 'enabled' in data:
        share.enabled = bool(data.get('enabled'))
    if 'expires_at' in data:
        raw_exp = data.get('expires_at')
        if not raw_exp:
            share.expires_at = None
        else:
            try:
                share.expires_at = datetime.fromisoformat(str(raw_exp).replace('Z', ''))
            except ValueError:
                pass
    db.session.commit()
    payload = _serialize_kanban_share(share)
    if new_password:
        payload['password'] = new_password
    return jsonify({'success': True, 'share': payload})


@kanban_bp.route('/share/<token>', methods=['GET', 'POST'])
@limiter.limit('15 per 15 minutes', methods=['POST'])
def public_share(token):
    share = get_share_by_token(token)
    if not share or share.resource_type not in ('kanban_board', 'kanban_list', 'kanban_card') or share_is_expired(share):
        return render_template('kanban/share_unavailable.html'), 404

    share_scope = 'board'
    shared_list_id = None
    shared_card_id = None
    share_title = None
    board = None

    if share.resource_type == 'kanban_board':
        board = db.session.get(KanbanBoard, share.resource_id)
        if not board or board.closed_at:
            return render_template('kanban/share_unavailable.html'), 404
        share_title = board.title
    elif share.resource_type == 'kanban_list':
        lst = db.session.get(KanbanList, share.resource_id)
        if not lst or lst.archived_at or not lst.board or lst.board.closed_at:
            return render_template('kanban/share_unavailable.html'), 404
        board = lst.board
        share_scope = 'list'
        shared_list_id = lst.id
        share_title = lst.title
    elif share.resource_type == 'kanban_card':
        card = db.session.get(KanbanCard, share.resource_id)
        if not card or card.archived_at or not card.list or card.list.archived_at or not card.list.board or card.list.board.closed_at:
            return render_template('kanban/share_unavailable.html'), 404
        board = card.list.board
        share_scope = 'card'
        shared_card_id = card.id
        share_title = card.title

    if share.password_hash and not _share_guest_ok(token, share):
        if request.method == 'POST':
            from app.utils.share_auth_lockout import (
                clear_share_auth_failures,
                register_share_auth_failure,
                share_auth_locked,
            )
            locked, remaining = share_auth_locked('kanban', token)
            if locked:
                flash(f'Zu viele Fehlversuche. Bitte in {remaining} Sekunden erneut versuchen.', 'danger')
                return render_template('kanban/share_auth.html', token=token, board=board, share_title=share_title), 429
            pwd = request.form.get('password') or ''
            if check_password_hash(share.password_hash, pwd):
                clear_share_auth_failures('kanban', token)
                session[f'share_auth_{token}'] = _share_auth_digest(share.password_hash)
                return redirect(url_for('kanban.public_share', token=token))
            locked_now, remaining = register_share_auth_failure('kanban', token)
            if locked_now:
                flash(f'Zu viele Fehlversuche. Bitte in {remaining} Sekunden erneut versuchen.', 'danger')
            else:
                flash(translate('kanban.share.wrong_password'), 'danger')
        return render_template('kanban/share_auth.html', token=token, board=board, share_title=share_title)

    session['kanban_share_token'] = token
    session.modified = True
    g.kanban_share_token = token
    can_edit_share = share.mode == 'edit'
    cover_url = _board_cover_url(board) if share_scope == 'board' else None
    board_json = _serialize_board(
        board,
        full=True,
        share_token=token,
        only_list_id=shared_list_id,
        only_card_id=shared_card_id,
    )
    return render_template(
        'kanban/board.html',
        board=board,
        board_json=board_json,
        can_edit=can_edit_share,
        can_manage=False,
        background_css=_board_background_css(board),
        background_image_url=cover_url,
        backgrounds=BOARD_BACKGROUNDS,
        onlyoffice_enabled=False,
        share_token=token,
        is_share=True,
        share_scope=share_scope,
        shared_list_id=shared_list_id,
        shared_card_id=shared_card_id,
        share_title=share_title,
        kanban_sse_url='',
    )


def _resolve_share_board(share: PublicShare) -> KanbanBoard | None:
    if share.resource_type == 'kanban_board':
        board = db.session.get(KanbanBoard, share.resource_id)
        return board if (board and not board.closed_at) else None
    if share.resource_type == 'kanban_list':
        lst = db.session.get(KanbanList, share.resource_id)
        if not lst or lst.archived_at or not lst.board or lst.board.closed_at:
            return None
        return lst.board
    if share.resource_type == 'kanban_card':
        card = db.session.get(KanbanCard, share.resource_id)
        if not card or card.archived_at or not card.list or card.list.archived_at or not card.list.board or card.list.board.closed_at:
            return None
        return card.list.board
    return None


@kanban_bp.route('/share/<token>/avatar/<int:user_id>')
def share_avatar(token, user_id):
    share = get_share_by_token(token)
    if not share or share.resource_type not in ('kanban_board', 'kanban_list', 'kanban_card') or share_is_expired(share):
        abort(404)
    board = _resolve_share_board(share)
    if not board:
        abort(404)
    if share.password_hash and not _share_guest_ok(token):
        abort(403)
    user = db.session.get(User, user_id)
    if not user or not user.profile_picture:
        abort(404)

    allowed_ids = set(get_board_member_roles(board).keys())
    if board.created_by:
        allowed_ids.add(board.created_by)
    if share.created_by:
        allowed_ids.add(share.created_by)
    if user_id not in allowed_ids:
        from app.models.kanban import KanbanCardAssignee, KanbanChecklist, KanbanChecklistItem
        has_card_link = (
            db.session.query(KanbanCardAssignee.id)
            .join(KanbanCard, KanbanCardAssignee.card_id == KanbanCard.id)
            .join(KanbanList, KanbanCard.list_id == KanbanList.id)
            .filter(KanbanList.board_id == board.id, KanbanCardAssignee.user_id == user_id)
            .first()
        )
        if not has_card_link:
            has_cl_link = (
                db.session.query(KanbanChecklistItem.id)
                .join(KanbanChecklist, KanbanChecklistItem.checklist_id == KanbanChecklist.id)
                .join(KanbanCard, KanbanChecklist.card_id == KanbanCard.id)
                .join(KanbanList, KanbanCard.list_id == KanbanList.id)
                .filter(KanbanList.board_id == board.id, KanbanChecklistItem.assigned_to == user_id)
                .first()
            )
            if not has_cl_link:
                abort(404)

    upload_dir = current_app.config.get('UPLOAD_FOLDER', 'uploads')
    if not os.path.isabs(upload_dir):
        project_root = os.path.dirname(current_app.root_path)
        upload_dir = os.path.join(project_root, upload_dir)
    profile_dir = os.path.realpath(os.path.join(upload_dir, 'profile_pics'))
    file_path = os.path.realpath(os.path.join(profile_dir, user.profile_picture))
    if not (file_path == profile_dir or file_path.startswith(profile_dir + os.sep)):
        abort(404)
    if not os.path.isfile(file_path):
        abort(404)
    return send_file(file_path, max_age=3600, conditional=True)
