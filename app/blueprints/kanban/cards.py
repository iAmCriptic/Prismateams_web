from __future__ import annotations

from datetime import datetime
import re
from flask import jsonify, request
from flask_login import current_user, login_required
from app import db
from app.models.kanban import (
    KanbanAttachment,
    KanbanCard,
    KanbanCardAssignee,
    KanbanCardFieldEnabled,
    KanbanCardGroup,
    KanbanCardLabel,
    KanbanCardVote,
    KanbanCardFieldValue,
    KanbanChecklist,
    KanbanChecklistItem,
    KanbanChecklistItemAssignee,
    KanbanCustomField,
    KanbanCustomFieldCategory,
    KanbanLabel,
    KanbanList,
)
from app.models.user import User
from app.utils.access_control import check_module_access
from app.utils.common import portal_now_naive
from app.utils.kanban_access import is_effective_board_member
from app.blueprints.kanban._bp import CUSTOM_FIELD_TYPES, kanban_bp
from app.blueprints.kanban.helpers import (
    _actor_user_id,
    _can_edit_card_ctx,
    _card_board_summary_load_options,
    _cleanup_unreferenced_kanban_files,
    _collect_card_file_paths,
    _emit_board,
    _enqueue_kanban_notify,
    _log_activity,
    _parse_custom_field_options,
    _parse_int,
    _parse_int_list,
    _reload_with_options,
    _require_board_edit,
    _require_board_manage,
    _require_board_view,
    _require_card_edit,
    _require_card_view,
    _require_list_edit,
    _serialize_card_detail,
    _serialize_card_summary,
    _serialize_custom_field,
    _serialize_group,
    _share_token_from_request,
    login_or_share_required,
)

@kanban_bp.route('/api/lists/<int:list_id>/groups', methods=['POST'])
@login_or_share_required
def api_create_group(list_id):
    lst, err = _require_list_edit(list_id)
    if err:
        return err
    board = lst.board
    data = request.get_json(silent=True) or {}
    title = (data.get('title') or '').strip()[:200]
    if not title:
        return jsonify({'error': 'Title required'}), 400
    max_pos = db.session.query(db.func.max(KanbanCardGroup.position)).filter_by(list_id=lst.id).scalar()
    group = KanbanCardGroup(
        list_id=lst.id,
        title=title,
        position=(max_pos + 1) if max_pos is not None else 0,
        is_collapsed=bool(data.get('is_collapsed', False)),
    )
    db.session.add(group)
    db.session.flush()

    card_payload = None
    raw_card_id = data.get('card_id')
    if raw_card_id not in (None, ''):
        parsed_cid = _parse_int(raw_card_id)
        if parsed_cid is None:
            return jsonify({'error': 'Invalid card_id'}), 400
        card = db.session.get(KanbanCard, parsed_cid)
        if not card or card.list_id != lst.id:
            return jsonify({'error': 'Card not found in list'}), 404
        card.group_id = group.id
        db.session.flush()
        card = _reload_with_options(KanbanCard, card, *_card_board_summary_load_options())
        card_payload = _serialize_card_summary(card, share_token=_share_token_from_request())

    _log_activity(board.id, 'group_created', title)
    db.session.commit()
    group_payload = _serialize_group(group)
    _emit_board(board.id, 'group_created', group_payload)
    if card_payload:
        _emit_board(board.id, 'card_updated', card_payload)
    resp = {'success': True, 'group': group_payload}
    if card_payload:
        resp['card'] = card_payload
    return jsonify(resp), 201


@kanban_bp.route('/api/groups/<int:group_id>', methods=['PATCH', 'DELETE'])
@login_or_share_required
def api_group(group_id):
    group = KanbanCardGroup.query.get_or_404(group_id)
    lst, err = _require_list_edit(group.list_id)
    if err:
        return err
    board = lst.board

    if request.method == 'DELETE':
        title = group.title
        KanbanCard.query.filter_by(group_id=group.id).update({KanbanCard.group_id: None})
        db.session.delete(group)
        _log_activity(board.id, 'group_deleted', title)
        db.session.commit()
        _emit_board(board.id, 'group_deleted', {'id': group_id, 'list_id': lst.id})
        return jsonify({'success': True})

    data = request.get_json(silent=True) or {}
    if 'title' in data:
        new_title = (data.get('title') or '').strip()[:200]
        if not new_title:
            return jsonify({'error': 'Title required'}), 400
        if new_title != group.title:
            _log_activity(board.id, 'group_updated', f'{group.title} → {new_title}')
            group.title = new_title
    if 'is_collapsed' in data:
        group.is_collapsed = bool(data.get('is_collapsed'))
    if 'position' in data:
        pos = _parse_int(data.get('position'))
        if pos is not None:
            group.position = pos
    db.session.commit()
    group_payload = _serialize_group(group)
    _emit_board(board.id, 'group_updated', group_payload)
    return jsonify({'success': True, 'group': group_payload})


@kanban_bp.route('/api/lists/<int:list_id>/cards', methods=['POST'])
@login_or_share_required
def api_create_card(list_id):
    lst, err = _require_list_edit(list_id)
    if err:
        return err
    board = lst.board
    data = request.get_json(silent=True) or {}
    title = (data.get('title') or '').strip()
    if not title:
        return jsonify({'error': 'Title required'}), 400
    pos_pref = (lst.new_cards_position or 'bottom').strip().lower()
    if pos_pref == 'top':
        KanbanCard.query.filter_by(list_id=lst.id).update({KanbanCard.position: KanbanCard.position + 1})
        card_pos = 0
    else:
        max_pos = db.session.query(db.func.max(KanbanCard.position)).filter_by(list_id=lst.id).scalar()
        card_pos = (max_pos + 1) if max_pos is not None else 0
    card = KanbanCard(
        list_id=lst.id,
        title=title,
        description=(data.get('description') or '').strip() or None,
        position=card_pos,
        created_by=_actor_user_id(board),
    )
    db.session.add(card)
    db.session.flush()
    default_field_ids = lst.get_default_custom_field_ids()
    if default_field_ids:
        valid_fields = {
            f.id
            for f in KanbanCustomField.query.filter(
                KanbanCustomField.board_id == board.id,
                KanbanCustomField.card_id.is_(None),
                KanbanCustomField.id.in_(default_field_ids),
            ).all()
        }
        for fid in default_field_ids:
            if fid in valid_fields:
                db.session.add(KanbanCardFieldEnabled(card_id=card.id, field_id=fid))
    _log_activity(board.id, 'card_created', title, card_id=card.id)
    db.session.commit()
    payload = _serialize_card_summary(card, share_token=_share_token_from_request())
    _emit_board(board.id, 'card_created', payload)
    return jsonify({'success': True, 'card': payload}), 201


@kanban_bp.route('/api/cards/<int:card_id>', methods=['GET', 'PATCH', 'DELETE'])
@login_or_share_required
def api_card(card_id):
    card, err = _require_card_view(card_id)
    if err:
        return err
    board = card.list.board

    if request.method == 'GET':
        return jsonify(_serialize_card_detail(card, share_token=_share_token_from_request()))

    if not _can_edit_card_ctx(card):
        return jsonify({'error': 'Forbidden'}), 403

    if request.method == 'DELETE':
        bid = board.id
        card_title = card.title
        card_id_num = card.id
        candidate_files = _collect_card_file_paths(card.id)
        db.session.delete(card)
        _log_activity(bid, 'card_deleted', detail=card_title, card_id=card_id_num)
        db.session.commit()
        _cleanup_unreferenced_kanban_files(candidate_files)
        _emit_board(bid, 'card_deleted', {'id': card_id})
        return jsonify({'success': True})

    data = request.get_json(silent=True) or {}
    if 'title' in data:
        new_title = (data['title'] or card.title).strip() or card.title
        if new_title != card.title:
            _log_activity(board.id, 'card_updated', detail=f'{card.title} → {new_title}', card_id=card.id)
            card.title = new_title
    if 'description' in data:
        card.description = data.get('description')
    if 'poll_text' in data:
        raw_poll = data.get('poll_text')
        if raw_poll is None or str(raw_poll).strip() == '':
            if card.poll_text:
                _log_activity(board.id, 'poll_deleted', detail=card.poll_text, card_id=card.id)
            card.poll_text = None
            KanbanCardVote.query.filter_by(card_id=card.id).delete()
        else:
            new_poll = str(raw_poll).strip()
            if new_poll != card.poll_text:
                _log_activity(board.id, 'card_updated', detail=f'Abstimmung: {new_poll}', card_id=card.id)
            card.poll_text = new_poll
    if 'due_date' in data:
        raw = data.get('due_date')
        if not raw:
            if card.due_date:
                _log_activity(board.id, 'due_date_cleared', card_id=card.id)
            card.due_date = None
        else:
            try:
                new_due = datetime.fromisoformat(str(raw).replace('Z', '+00:00')).replace(tzinfo=None)
                if new_due != card.due_date:
                    card.due_date = new_due
                    _log_activity(board.id, 'due_date_updated', detail=new_due.strftime('%d.%m.%Y, %H:%M'), card_id=card.id)
            except ValueError:
                pass
    if 'archived' in data:
        card.archived_at = portal_now_naive() if data['archived'] else None
        _log_activity(board.id, 'card_archived' if card.archived_at else 'card_restored', card.title, card.id)
    if 'completed' in data:
        card.completed_at = portal_now_naive() if data['completed'] else None
        _log_activity(
            board.id,
            'card_completed' if card.completed_at else 'card_uncompleted',
            card.title,
            card.id,
        )
    if 'is_template' in data:
        card.is_template = bool(data['is_template'])
    if 'cover_attachment_id' in data:
        cid = data.get('cover_attachment_id')
        if cid is None:
            if card.cover_attachment_id is not None:
                _log_activity(board.id, 'cover_removed', card_id=card.id)
            card.cover_attachment_id = None
        else:
            parsed_cid = _parse_int(cid)
            if parsed_cid is None:
                return jsonify({'error': 'Invalid cover_attachment_id'}), 400
            att = KanbanAttachment.query.filter_by(id=parsed_cid, card_id=card.id).first()
            if att:
                card.cover_attachment_id = att.id
                _log_activity(board.id, 'cover_updated', detail=att.original_filename or att.filename, card_id=card.id)
    if 'list_id' in data or 'position' in data:
        new_list_id = _parse_int(data.get('list_id')) if data.get('list_id') not in (None, '') else card.list_id
        if new_list_id is None:
            return jsonify({'error': 'Invalid list_id'}), 400
        new_list = KanbanList.query.filter_by(id=new_list_id, board_id=board.id).first()
        if new_list:
            old_list_id = card.list_id
            card.list_id = new_list.id
            if 'position' in data:
                try:
                    card.position = int(data['position'])
                except (TypeError, ValueError):
                    pass
            if old_list_id != new_list.id:
                card.group_id = None
                _log_activity(board.id, 'card_moved', f'{card.title} → {new_list.title}', card.id)
    if 'group_id' in data:
        raw_gid = data.get('group_id')
        if raw_gid in (None, '', 0, '0'):
            card.group_id = None
        else:
            parsed_gid = _parse_int(raw_gid)
            if parsed_gid is None:
                return jsonify({'error': 'Invalid group_id'}), 400
            grp = KanbanCardGroup.query.filter_by(id=parsed_gid, list_id=card.list_id).first()
            if not grp:
                return jsonify({'error': 'Group not found in list'}), 400
            card.group_id = grp.id

    db.session.commit()
    payload = _serialize_card_detail(card, share_token=_share_token_from_request())
    _emit_board(board.id, 'card_updated', payload)

    _notify_keys = {'title', 'description', 'due_date', 'completed', 'archived', 'list_id', 'position'}
    if any(k in data for k in _notify_keys):
        _enqueue_kanban_notify(
            board,
            card.id,
            'change',
            push_suffix=f'change:{card.id}:{int(portal_now_naive().timestamp())}',
        )

    return jsonify({'success': True, 'card': payload})


@kanban_bp.route('/api/boards/<int:board_id>/cards/move', methods=['POST'])
@login_or_share_required
def api_move_card(board_id):
    board, err = _require_board_edit(board_id)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    card_id = _parse_int(data.get('card_id'))
    list_id = _parse_int(data.get('list_id'))
    if card_id is None or list_id is None:
        return jsonify({'error': 'card_id and list_id required'}), 400
    position = _parse_int(data.get('position', 0))
    if position is None:
        position = 0
    card = KanbanCard.query.get_or_404(card_id)
    if card.list.board_id != board.id:
        return jsonify({'error': 'Wrong board'}), 400
    old_list_id = card.list_id
    old_list_title = card.list.title if card.list else ''
    lst = KanbanList.query.filter_by(id=list_id, board_id=board.id).first_or_404()
    raw_gid = data.get('group_id')
    target_group_id = None
    if raw_gid not in (None, '', 0, '0'):
        parsed_gid = _parse_int(raw_gid)
        if parsed_gid is None:
            return jsonify({'error': 'Invalid group_id'}), 400
        grp = KanbanCardGroup.query.filter_by(id=parsed_gid, list_id=lst.id).first()
        if not grp:
            return jsonify({'error': 'Group not found in list'}), 400
        target_group_id = grp.id
    card.list_id = lst.id
    card.group_id = target_group_id
    card.position = position
    siblings_q = KanbanCard.query.filter_by(list_id=lst.id).filter(
        KanbanCard.archived_at.is_(None),
        KanbanCard.id != card.id,
    )
    if target_group_id is None:
        siblings_q = siblings_q.filter(KanbanCard.group_id.is_(None))
    else:
        siblings_q = siblings_q.filter(KanbanCard.group_id == target_group_id)
    siblings = siblings_q.order_by(KanbanCard.position).all()
    siblings.insert(max(0, min(position, len(siblings))), card)
    for i, c in enumerate(siblings):
        c.position = i
    if old_list_id != lst.id:
        _log_activity(board.id, 'card_moved', detail=f"{old_list_title} → {lst.title}", card_id=card.id)
    db.session.commit()
    from app.blueprints.kanban.helpers import _card_board_summary_load_options, _reload_with_options
    card = _reload_with_options(KanbanCard, card, *_card_board_summary_load_options())
    payload = _serialize_card_summary(card, share_token=_share_token_from_request())
    _emit_board(board.id, 'card_moved', payload)
    _enqueue_kanban_notify(board, card.id, 'change', push_suffix=f'move:{card.id}:{int(portal_now_naive().timestamp())}')
    return jsonify({'success': True, 'card': payload})


@kanban_bp.route('/api/boards/<int:board_id>/labels', methods=['POST'])
@login_or_share_required
def api_create_label(board_id):
    board, err = _require_board_edit(board_id)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    raw_color = (data.get('color') or '#0d6efd').strip()
    if not re.match(r'^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$', raw_color):
        raw_color = '#0d6efd'
    label = KanbanLabel(
        board_id=board.id,
        name=(data.get('name') or '').strip()[:100],
        color=raw_color,
        position=len(board.labels),
    )
    db.session.add(label)
    db.session.commit()
    payload = {'id': label.id, 'name': label.name, 'color': label.color}
    _emit_board(board.id, 'label_created', payload)
    return jsonify({'success': True, 'label': payload}), 201


@kanban_bp.route('/api/cards/<int:card_id>/labels', methods=['POST'])
@login_or_share_required
def api_toggle_card_label(card_id):
    card, err = _require_card_edit(card_id)
    if err:
        return err
    board = card.list.board
    data = request.get_json(silent=True) or {}
    label_id = _parse_int(data.get('label_id'))
    if label_id is None:
        return jsonify({'error': 'label_id required'}), 400
    label = KanbanLabel.query.filter_by(id=label_id, board_id=board.id).first_or_404()
    existing = KanbanCardLabel.query.filter_by(card_id=card.id, label_id=label.id).first()
    if existing:
        db.session.delete(existing)
        attached = False
        _log_activity(board.id, 'label_removed', detail=label.name, card_id=card.id)
    else:
        db.session.add(KanbanCardLabel(card_id=card.id, label_id=label.id))
        attached = True
        _log_activity(board.id, 'label_added', detail=label.name, card_id=card.id)
    db.session.commit()
    payload = _serialize_card_summary(card, share_token=_share_token_from_request())
    _emit_board(board.id, 'card_updated', payload)
    return jsonify({'success': True, 'attached': attached, 'card': payload})


@kanban_bp.route('/api/cards/<int:card_id>/assignees', methods=['POST'])
@login_or_share_required
def api_toggle_assignee(card_id):
    card, err = _require_card_edit(card_id)
    if err:
        return err
    board = card.list.board
    data = request.get_json(silent=True) or {}
    user_id = _parse_int(data.get('user_id'))
    if user_id is None:
        return jsonify({'error': 'user_id required'}), 400
    if not is_effective_board_member(board, user_id):
        return jsonify({'error': 'Assignee is not a board member'}), 400
    existing = KanbanCardAssignee.query.filter_by(card_id=card.id, user_id=user_id).first()
    target_user = User.query.get(user_id)
    uname = (target_user.full_name or target_user.name or target_user.email) if target_user else str(user_id)
    if existing:
        db.session.delete(existing)
        _log_activity(board.id, 'assignee_removed', detail=f"{user_id}::{uname}", card_id=card.id)
    else:
        db.session.add(KanbanCardAssignee(card_id=card.id, user_id=user_id))
        _log_activity(board.id, 'assignee_added', detail=f"{user_id}::{uname}", card_id=card.id)
    db.session.commit()
    payload = _serialize_card_summary(card, share_token=_share_token_from_request())
    _emit_board(board.id, 'card_updated', payload)
    return jsonify({'success': True, 'card': payload})


@kanban_bp.route('/api/cards/<int:card_id>/checklists', methods=['POST'])
@login_or_share_required
def api_create_checklist(card_id):
    card, err = _require_card_edit(card_id)
    if err:
        return err
    board = card.list.board
    data = request.get_json(silent=True) or {}
    title = (data.get('title') or '').strip() or 'Checkliste'
    cl = KanbanChecklist(
        card_id=card.id,
        title=title,
        position=len(card.checklists),
    )
    db.session.add(cl)
    _log_activity(board.id, 'checklist_added', detail=title, card_id=card.id)
    db.session.commit()
    payload = _serialize_card_detail(card, share_token=_share_token_from_request())
    _emit_board(board.id, 'card_updated', payload)
    return jsonify({'success': True, 'card': payload}), 201


@kanban_bp.route('/api/checklists/<int:checklist_id>', methods=['PATCH', 'DELETE'])
@login_or_share_required
def api_checklist(checklist_id):
    cl = db.session.get(KanbanChecklist, checklist_id)
    if not cl:
        return jsonify({'error': 'Not found'}), 404
    card, err = _require_card_edit(cl.card_id)
    if err:
        return err
    board = card.list.board
    if request.method == 'DELETE':
        cl_title = cl.title
        db.session.delete(cl)
        _log_activity(board.id, 'checklist_deleted', detail=cl_title, card_id=card.id)
        db.session.commit()
        payload = _serialize_card_detail(card, share_token=_share_token_from_request())
        _emit_board(board.id, 'card_updated', payload)
        return jsonify({'success': True, 'card': payload})
    data = request.get_json(silent=True) or {}
    if 'title' in data:
        title = (data.get('title') or '').strip()
        cl.title = title or cl.title
    db.session.commit()
    payload = _serialize_card_detail(card, share_token=_share_token_from_request())
    _emit_board(board.id, 'card_updated', payload)
    return jsonify({'success': True, 'card': payload})


@kanban_bp.route('/api/checklists/<int:checklist_id>/items', methods=['POST'])
@login_or_share_required
def api_add_checklist_item(checklist_id):
    cl = db.session.get(KanbanChecklist, checklist_id)
    if not cl:
        return jsonify({'error': 'Not found'}), 404
    card, err = _require_card_edit(cl.card_id)
    if err:
        return err
    board = card.list.board
    data = request.get_json(silent=True) or {}
    text = (data.get('text') or '').strip()
    if not text:
        return jsonify({'error': 'Text required'}), 400
    item = KanbanChecklistItem(checklist_id=cl.id, text=text, position=len(cl.items))
    db.session.add(item)
    _log_activity(board.id, 'checklist_item_added', detail=text, card_id=cl.card.id)
    db.session.commit()
    payload = _serialize_card_detail(cl.card, share_token=_share_token_from_request())
    _emit_board(board.id, 'card_updated', payload)
    _enqueue_kanban_notify(
        board,
        cl.card.id,
        'checklist',
        detail=text,
        push_suffix=f'checklist-add:{item.id}',
    )
    return jsonify({'success': True, 'card': payload}), 201


@kanban_bp.route('/api/checklist-items/<int:item_id>', methods=['PATCH', 'DELETE'])
@login_or_share_required
def api_checklist_item(item_id):
    item = db.session.get(KanbanChecklistItem, item_id)
    if not item or not item.checklist:
        return jsonify({'error': 'Not found'}), 404
    card, err = _require_card_edit(item.checklist.card_id)
    if err:
        return err
    board = card.list.board
    if request.method == 'DELETE':
        item_text = item.text
        db.session.delete(item)
        _log_activity(board.id, 'checklist_item_deleted', detail=item_text, card_id=card.id)
        db.session.commit()
        payload = _serialize_card_detail(card, share_token=_share_token_from_request())
        _emit_board(board.id, 'card_updated', payload)
        _enqueue_kanban_notify(
            board,
            card.id,
            'checklist',
            detail=item_text,
            push_suffix=f'checklist-del:{item_id}',
        )
        return jsonify({'success': True, 'card': payload})
    data = request.get_json(silent=True) or {}
    if 'done' in data:
        new_done = bool(data['done'])
        if new_done != item.done:
            item.done = new_done
            _log_activity(board.id, 'checklist_item_completed' if new_done else 'checklist_item_uncompleted', detail=item.text, card_id=card.id)
    if 'text' in data:
        item.text = (data['text'] or item.text).strip() or item.text
    if 'due_date' in data:
        raw_due = data.get('due_date')
        if raw_due in (None, ''):
            item.due_date = None
        else:
            try:
                item.due_date = datetime.fromisoformat(str(raw_due).replace('Z', '+00:00')).replace(tzinfo=None)
            except (TypeError, ValueError):
                return jsonify({'error': 'Invalid due_date'}), 400
    assigned_checklist_user_ids: set[int] = set()
    if any(k in data for k in ('assignee_ids', 'toggle_assignee_id', 'assignee_id')):
        current_ids = [a.user_id for a in (item.assignees or [])]
        if not current_ids and item.assignee_id:
            current_ids = [item.assignee_id]

        target_ids: list[int] = []
        if 'assignee_ids' in data:
            raw_list = data.get('assignee_ids')
            if raw_list is None:
                target_ids = []
            elif not isinstance(raw_list, list):
                return jsonify({'error': 'Invalid assignee_ids'}), 400
            else:
                seen_in_req: set[int] = set()
                for raw_uid in raw_list:
                    try:
                        uid = int(raw_uid)
                    except (TypeError, ValueError):
                        return jsonify({'error': 'Invalid assignee_ids'}), 400
                    if uid not in seen_in_req:
                        seen_in_req.add(uid)
                        target_ids.append(uid)
        elif 'toggle_assignee_id' in data:
            try:
                uid = int(data.get('toggle_assignee_id'))
            except (TypeError, ValueError):
                return jsonify({'error': 'Invalid toggle_assignee_id'}), 400
            if uid in current_ids:
                target_ids = [i for i in current_ids if i != uid]
            else:
                target_ids = [*current_ids, uid]
        else:
            raw_assignee = data.get('assignee_id')
            if raw_assignee in (None, ''):
                target_ids = []
            else:
                try:
                    uid = int(raw_assignee)
                except (TypeError, ValueError):
                    return jsonify({'error': 'Invalid assignee_id'}), 400
                target_ids = [uid]

        from app.utils.kanban_access import get_board_member_roles
        board_roles = get_board_member_roles(board)
        for uid in target_ids:
            if uid not in board_roles:
                return jsonify({'error': 'Assignee is not a board member'}), 400

        cl_title = item.checklist.title if item.checklist else 'Checkliste'
        target_set = set(target_ids)
        current_set = set(current_ids)
        removed_ids = [uid for uid in current_ids if uid not in target_set]
        added_ids = [uid for uid in target_ids if uid not in current_set]

        lookup_ids = list(set(removed_ids) | set(added_ids))
        users_by_id = (
            {u.id: u for u in User.query.filter(User.id.in_(lookup_ids)).all()}
            if lookup_ids else {}
        )

        for uid in removed_ids:
            prev_user = users_by_id.get(uid)
            pname = (prev_user.full_name or prev_user.email) if prev_user else str(uid)
            _log_activity(board.id, 'checklist_assignee_removed', detail=f"{uid}::{pname}::{cl_title}::{item.text}", card_id=card.id)

        existing_rows = {a.user_id: a for a in (item.assignees or [])}
        for uid, row in list(existing_rows.items()):
            if uid not in target_set:
                db.session.delete(row)

        for uid in target_ids:
            if uid not in existing_rows:
                db.session.add(KanbanChecklistItemAssignee(item_id=item.id, user_id=uid))

        existing_card_assignees = (
            {
                a.user_id
                for a in KanbanCardAssignee.query.filter(
                    KanbanCardAssignee.card_id == card.id,
                    KanbanCardAssignee.user_id.in_(added_ids),
                ).all()
            }
            if added_ids else set()
        )
        for uid in added_ids:
            assigned_checklist_user_ids.add(uid)
            target_user = users_by_id.get(uid)
            uname = (target_user.full_name or target_user.name or target_user.email) if target_user else str(uid)
            _log_activity(board.id, 'checklist_assignee_added', detail=f"{uid}::{uname}::{cl_title}::{item.text}", card_id=card.id)
            if uid not in existing_card_assignees:
                db.session.add(KanbanCardAssignee(card_id=card.id, user_id=uid))
                existing_card_assignees.add(uid)
                _log_activity(board.id, 'assignee_added', detail=f"{uid}::{uname}", card_id=card.id)

        item.assignee_id = target_ids[0] if target_ids else None
    db.session.commit()
    payload = _serialize_card_detail(card, share_token=_share_token_from_request())
    _emit_board(board.id, 'card_updated', payload)
    if any(k in data for k in ('done', 'text')):
        _enqueue_kanban_notify(
            board,
            card.id,
            'checklist',
            detail=item.text,
            push_suffix=f'checklist-upd:{item.id}:{int(portal_now_naive().timestamp())}',
        )
    if assigned_checklist_user_ids:
        uid_tag = '-'.join(str(u) for u in sorted(assigned_checklist_user_ids))
        _enqueue_kanban_notify(
            board,
            card.id,
            'checklist',
            detail=item.text,
            push_suffix=f'checklist-assign:{item.id}:{uid_tag}:{int(portal_now_naive().timestamp())}',
            target_user_ids=assigned_checklist_user_ids,
            is_checklist_assignment=True,
        )
    return jsonify({'success': True, 'card': payload})


@kanban_bp.route('/api/checklists/<int:checklist_id>/items/reorder', methods=['POST'])
@login_or_share_required
def api_reorder_checklist_items(checklist_id):
    cl = db.session.get(KanbanChecklist, checklist_id)
    if not cl:
        return jsonify({'error': 'Not found'}), 404
    card, err = _require_card_edit(cl.card_id)
    if err:
        return err
    board = card.list.board
    data = request.get_json(silent=True) or {}
    raw_order = data.get('order')
    if raw_order is None:
        raw_order = []
    elif not isinstance(raw_order, list):
        return jsonify({'error': 'order must be a list'}), 400
    order = _parse_int_list(raw_order)

    touched_checklist_ids = {cl.id}
    seen_ids: set[int] = set()
    pos = 0
    if order:
        items_by_id = {
            it.id: it
            for it in KanbanChecklistItem.query.join(KanbanChecklist)
            .filter(
                KanbanChecklist.card_id == card.id,
                KanbanChecklistItem.id.in_(order),
            )
            .all()
        }
        for item_id in order:
            if item_id in seen_ids:
                continue
            it = items_by_id.get(item_id)
            if not it:
                continue
            seen_ids.add(item_id)
            if it.checklist_id != cl.id:
                touched_checklist_ids.add(it.checklist_id)
                it.checklist_id = cl.id
            it.position = pos
            pos += 1

    remaining_q = KanbanChecklistItem.query.filter(
        KanbanChecklistItem.checklist_id == cl.id,
    )
    if seen_ids:
        remaining_q = remaining_q.filter(~KanbanChecklistItem.id.in_(seen_ids))
    for it in remaining_q.order_by(KanbanChecklistItem.position, KanbanChecklistItem.id).all():
        it.position = pos
        pos += 1

    other_cl_ids = [src_cl_id for src_cl_id in touched_checklist_ids if src_cl_id != cl.id]
    if other_cl_ids:
        src_q = KanbanChecklistItem.query.filter(
            KanbanChecklistItem.checklist_id.in_(other_cl_ids),
        )
        if seen_ids:
            src_q = src_q.filter(~KanbanChecklistItem.id.in_(seen_ids))
        by_cl = {}
        for it in src_q.order_by(KanbanChecklistItem.position, KanbanChecklistItem.id).all():
            by_cl.setdefault(it.checklist_id, []).append(it)
        for src_cl_id in other_cl_ids:
            for idx, it in enumerate(by_cl.get(src_cl_id, [])):
                it.position = idx

    db.session.commit()
    db.session.expire(card, ['checklists'])
    payload = _serialize_card_detail(card, share_token=_share_token_from_request())
    _emit_board(board.id, 'card_updated', payload)
    return jsonify({'success': True, 'card': payload})


@kanban_bp.route('/api/boards/<int:board_id>/custom-fields', methods=['GET', 'POST'])
@login_or_share_required
def api_board_custom_fields(board_id):
    if request.method == 'GET':
        board, err = _require_board_view(board_id)
        if err:
            return err
        return jsonify({
            'success': True,
            'custom_fields': [_serialize_custom_field(f) for f in board.custom_fields],
        })
    board, err = _require_board_manage(board_id)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    field_type = (data.get('field_type') or 'text').strip().lower()
    if field_type not in CUSTOM_FIELD_TYPES:
        return jsonify({'error': 'Invalid field type'}), 400
    label = (data.get('label') or '').strip()
    if not label:
        return jsonify({'error': 'Label required'}), 400
    category_id = data.get('category_id')
    if category_id not in (None, ''):
        try:
            category_id = int(category_id)
        except (TypeError, ValueError):
            return jsonify({'error': 'Invalid category_id'}), 400
        if not KanbanCustomFieldCategory.query.filter_by(
            id=category_id, board_id=board.id
        ).first():
            return jsonify({'error': 'Category not found'}), 400
    else:
        category_id = None
    field = KanbanCustomField(
        board_id=board.id,
        category_id=category_id,
        field_type=field_type,
        label=label[:200],
        position=len(board.custom_fields),
        options=_parse_custom_field_options(data.get('options'), field_type),
        placeholder=(data.get('placeholder') or '').strip()[:255] or None,
    )
    db.session.add(field)
    db.session.commit()
    payload = _serialize_custom_field(field)
    _emit_board(board.id, 'custom_field_created', payload)
    return jsonify({'success': True, 'custom_field': payload, 'custom_fields': [_serialize_custom_field(f) for f in board.custom_fields]}), 201


@kanban_bp.route('/api/boards/<int:board_id>/default-custom-fields', methods=['PUT'])
@login_or_share_required
def api_board_default_custom_fields(board_id):
    board, err = _require_board_edit(board_id)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    raw_ids = data.get('field_ids') or []
    if not isinstance(raw_ids, list):
        raw_ids = []
    valid_ids = {f.id for f in board.custom_fields if f.card_id is None}
    parsed_ids: list[int] = []
    for item in raw_ids:
        try:
            fid = int(item)
        except (TypeError, ValueError):
            continue
        if fid in valid_ids and fid not in parsed_ids:
            parsed_ids.append(fid)
    for lst in board.lists:
        lst.set_default_custom_field_ids(parsed_ids)
    db.session.commit()
    _emit_board(board.id, 'board_updated', {'board_id': board.id, 'default_custom_field_ids': parsed_ids})
    return jsonify({'success': True, 'field_ids': parsed_ids})


@kanban_bp.route('/api/boards/<int:board_id>/custom-field-categories', methods=['GET', 'POST'])
@login_or_share_required
def api_custom_field_categories(board_id):
    if request.method == 'GET':
        board, err = _require_board_view(board_id)
        if err:
            return err
        return jsonify({
            'success': True,
            'categories': [
                {'id': c.id, 'name': c.name, 'position': c.position}
                for c in board.custom_field_categories
            ],
        })

    board, err = _require_board_manage(board_id)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    if not name:
        return jsonify({'error': 'Name required'}), 400
    category = KanbanCustomFieldCategory(
        board_id=board.id,
        name=name[:200],
        position=len(board.custom_field_categories),
    )
    db.session.add(category)
    db.session.commit()
    payload = {'id': category.id, 'name': category.name, 'position': category.position}
    return jsonify({'success': True, 'category': payload}), 201


@kanban_bp.route('/api/custom-field-categories/<int:category_id>', methods=['PATCH', 'DELETE'])
@login_or_share_required
def api_custom_field_category(category_id):
    category = db.session.get(KanbanCustomFieldCategory, category_id)
    if not category:
        return jsonify({'error': 'Not found'}), 404
    board, err = _require_board_manage(category.board_id)
    if err:
        return err
    if request.method == 'DELETE':
        cat_name = category.name
        db.session.delete(category)
        _log_activity(board.id, 'custom_field_category_deleted', detail=cat_name)
        db.session.commit()
        return jsonify({'success': True})
    data = request.get_json(silent=True) or {}
    if 'name' in data:
        name = (data.get('name') or '').strip()
        if not name:
            return jsonify({'error': 'Name required'}), 400
        category.name = name[:200]
    if 'position' in data:
        try:
            category.position = int(data['position'])
        except (TypeError, ValueError):
            return jsonify({'error': 'Invalid position'}), 400
    db.session.commit()
    return jsonify({
        'success': True,
        'category': {'id': category.id, 'name': category.name, 'position': category.position},
    })


@kanban_bp.route('/api/custom-fields/<int:field_id>', methods=['PATCH', 'DELETE'])
@login_or_share_required
def api_custom_field(field_id):
    field = db.session.get(KanbanCustomField, field_id)
    if not field:
        return jsonify({'error': 'Not found'}), 404
    if field.card_id:
        board, err = _require_board_edit(field.board_id)
    else:
        board, err = _require_board_manage(field.board_id)
    if err:
        return err
    if request.method == 'DELETE':
        card_id = field.card_id
        field_label = field.label
        db.session.delete(field)
        _log_activity(board.id, 'custom_field_deleted', detail=field_label, card_id=card_id)
        db.session.commit()
        fields = [_serialize_custom_field(f) for f in board.custom_fields]
        _emit_board(board.id, 'custom_field_deleted', {'id': field_id})
        result = {'success': True, 'custom_fields': fields}
        if card_id:
            card = KanbanCard.query.get(card_id)
            if card:
                payload = _serialize_card_detail(card)
                _emit_board(board.id, 'card_updated', payload)
                result['card'] = payload
        return jsonify(result)
    data = request.get_json(silent=True) or {}
    if 'label' in data:
        label = (data.get('label') or '').strip()
        if label:
            field.label = label[:200]
    if 'field_type' in data:
        field_type = (data.get('field_type') or field.field_type).strip().lower()
        if field_type not in CUSTOM_FIELD_TYPES:
            return jsonify({'error': 'Invalid field type'}), 400
        field.field_type = field_type
    if 'placeholder' in data:
        field.placeholder = (data.get('placeholder') or '').strip()[:255] or None
    if 'category_id' in data:
        raw_category = data.get('category_id')
        if raw_category in (None, ''):
            field.category_id = None
        else:
            try:
                category_id = int(raw_category)
            except (TypeError, ValueError):
                return jsonify({'error': 'Invalid category_id'}), 400
            if not KanbanCustomFieldCategory.query.filter_by(
                id=category_id, board_id=board.id
            ).first():
                return jsonify({'error': 'Category not found'}), 400
            field.category_id = category_id
    if 'options' in data or 'field_type' in data:
        field.options = _parse_custom_field_options(data.get('options', field.options), field.field_type)
    if 'position' in data:
        try:
            field.position = int(data['position'])
        except (TypeError, ValueError):
            pass
    db.session.commit()
    payload = _serialize_custom_field(field)
    _emit_board(board.id, 'custom_field_updated', payload)
    return jsonify({
        'success': True,
        'custom_field': payload,
        'custom_fields': [_serialize_custom_field(f) for f in board.custom_fields],
    })


@kanban_bp.route('/api/cards/<int:card_id>/custom-fields', methods=['POST'])
@login_or_share_required
def api_create_card_custom_field(card_id):
    card, err = _require_card_edit(card_id)
    if err:
        return err
    board = card.list.board
    data = request.get_json(silent=True) or {}
    label = (data.get('label') or '').strip()
    if not label:
        return jsonify({'error': 'Label required'}), 400
    field_type = (data.get('field_type') or 'text').strip().lower()
    if field_type not in CUSTOM_FIELD_TYPES:
        return jsonify({'error': 'Invalid field type'}), 400
    field = KanbanCustomField(
        board_id=board.id,
        card_id=card.id,
        label=label[:200],
        field_type=field_type,
        position=len(card.local_fields),
        options=_parse_custom_field_options(data.get('options'), field_type),
        placeholder=(data.get('placeholder') or '').strip()[:255] or None,
    )
    db.session.add(field)
    db.session.commit()
    payload = _serialize_card_detail(card, share_token=_share_token_from_request())
    _emit_board(board.id, 'card_updated', payload)
    return jsonify({'success': True, 'custom_field': _serialize_custom_field(field), 'card': payload}), 201


@kanban_bp.route('/api/cards/<int:card_id>/custom-fields/enable', methods=['POST'])
@login_or_share_required
def api_enable_card_custom_field(card_id):
    card, err = _require_card_edit(card_id)
    if err:
        return err
    board = card.list.board
    data = request.get_json(silent=True) or {}
    try:
        field_id = int(data.get('field_id'))
    except (TypeError, ValueError):
        return jsonify({'error': 'field_id required'}), 400
    field = KanbanCustomField.query.filter_by(
        id=field_id, board_id=board.id, card_id=None
    ).first_or_404()
    enabled = KanbanCardFieldEnabled.query.filter_by(
        card_id=card.id, field_id=field.id
    ).first()
    if not enabled:
        db.session.add(KanbanCardFieldEnabled(card_id=card.id, field_id=field.id))
        db.session.commit()
    payload = _serialize_card_detail(card, share_token=_share_token_from_request())
    _emit_board(board.id, 'card_updated', payload)
    return jsonify({'success': True, 'card': payload})


@kanban_bp.route('/api/cards/<int:card_id>/custom-fields/enable/<int:field_id>', methods=['DELETE'])
@login_or_share_required
def api_disable_card_custom_field(card_id, field_id):
    card, err = _require_card_edit(card_id)
    if err:
        return err
    board = card.list.board
    enabled = KanbanCardFieldEnabled.query.filter_by(
        card_id=card.id, field_id=field_id
    ).first_or_404()
    if not enabled.field or enabled.field.board_id != board.id or enabled.field.card_id is not None:
        return jsonify({'error': 'Wrong board'}), 400
    db.session.delete(enabled)
    db.session.commit()
    payload = _serialize_card_detail(card, share_token=_share_token_from_request())
    _emit_board(board.id, 'card_updated', payload)
    return jsonify({'success': True, 'card': payload})


@kanban_bp.route('/api/cards/<int:card_id>/custom-field-values', methods=['PUT'])
@login_or_share_required
def api_set_card_custom_field_value(card_id):
    card, err = _require_card_edit(card_id)
    if err:
        return err
    board = card.list.board
    data = request.get_json(silent=True) or {}
    try:
        field_id = int(data.get('field_id'))
    except (TypeError, ValueError):
        return jsonify({'error': 'field_id required'}), 400
    field = KanbanCustomField.query.filter_by(id=field_id, board_id=board.id).first_or_404()
    raw = data.get('value')
    if field.field_type == 'checkbox':
        value = 'true' if raw in (True, 'true', '1', 1, 'on') else 'false'
    else:
        value = '' if raw is None else str(raw).strip()
    existing = KanbanCardFieldValue.query.filter_by(card_id=card.id, field_id=field.id).first()
    old_value = existing.value if existing else ''
    if old_value != value:
        if value:
            _log_activity(board.id, 'custom_field_value_updated', detail=f'{field.label}: {value}', card_id=card.id)
        else:
            _log_activity(board.id, 'custom_field_value_cleared', detail=field.label, card_id=card.id)
    if existing:
        existing.value = value
    else:
        db.session.add(KanbanCardFieldValue(card_id=card.id, field_id=field.id, value=value))
    db.session.commit()
    payload = _serialize_card_detail(card, share_token=_share_token_from_request())
    _emit_board(board.id, 'card_updated', payload)
    return jsonify({'success': True, 'card': payload})


@kanban_bp.route('/api/cards/<int:card_id>/vote', methods=['POST'])
@login_or_share_required
def api_vote_card(card_id):
    if not current_user.is_authenticated:
        return jsonify({'error': 'Unauthorized'}), 401
    from app.utils.access_control import has_module_access
    if not has_module_access(current_user, 'module_kanban'):
        return jsonify({'error': 'Forbidden'}), 403
    card, err = _require_card_view(card_id)
    if err:
        return err
    board = card.list.board
    if not (card.poll_text or '').strip():
        return jsonify({'error': 'Keine Abstimmung vorhanden'}), 400
    actor_id = current_user.id
    existing = KanbanCardVote.query.filter_by(card_id=card.id, user_id=actor_id).first()
    if existing:
        db.session.delete(existing)
        voted = False
    else:
        db.session.add(KanbanCardVote(card_id=card.id, user_id=actor_id))
        voted = True
    db.session.commit()
    payload = _serialize_card_detail(card, share_token=_share_token_from_request())
    _emit_board(board.id, 'card_updated', payload)
    return jsonify({'success': True, 'voted': voted, 'card': payload})


@kanban_bp.route('/api/cards/<int:card_id>/copy', methods=['POST'])
@login_required
@check_module_access('module_kanban')
def api_copy_card(card_id):
    from app.utils.kanban_transfer import copy_card

    source_card, err = _require_card_edit(card_id)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    target_list_id = data.get('target_list_id') or source_card.list_id
    target_list = db.session.get(KanbanList, target_list_id)
    if not target_list or target_list.archived_at or not target_list.board or target_list.board.closed_at:
        return jsonify({'error': 'Target list not found'}), 404
    _, target_err = _require_board_edit(target_list.board_id)
    if target_err:
        return target_err

    new_card = copy_card(
        source_card,
        target_list,
        current_user.id,
        title=data.get('title'),
        position=data.get('position'),
    )
    _log_activity(target_list.board_id, 'card_created', new_card.title, new_card.id)
    db.session.commit()

    payload = _serialize_card_summary(new_card)
    _emit_board(target_list.board_id, 'card_created', payload)
    return jsonify({
        'success': True,
        'card': payload,
        'target_board_id': target_list.board_id,
        'target_list_id': target_list.id,
    }), 201


@kanban_bp.route('/api/cards/<int:card_id>/move', methods=['POST'])
@login_required
@check_module_access('module_kanban')
def api_move_card_cross_board(card_id):
    from app.utils.kanban_transfer import move_card_to_list

    card, err = _require_card_edit(card_id)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    target_list_id = data.get('target_list_id')
    if not target_list_id:
        return jsonify({'error': 'target_list_id required'}), 400
    target_list = db.session.get(KanbanList, target_list_id)
    if not target_list or target_list.archived_at or not target_list.board or target_list.board.closed_at:
        return jsonify({'error': 'Target list not found'}), 404
    _, target_err = _require_board_edit(target_list.board_id)
    if target_err:
        return target_err

    source_board_id = card.list.board_id
    old_list_title = card.list.title
    move_card_to_list(card, target_list, position=data.get('position'))
    _log_activity(
        target_list.board_id,
        'card_moved',
        detail=f"{old_list_title} → {target_list.title}",
        card_id=card.id,
    )
    db.session.commit()

    payload = _serialize_card_summary(card)
    if source_board_id != target_list.board_id:
        _emit_board(source_board_id, 'card_deleted', {'id': card.id})
        _emit_board(target_list.board_id, 'card_created', payload)
    else:
        _emit_board(target_list.board_id, 'card_moved', payload)
    return jsonify({
        'success': True,
        'card': payload,
        'source_board_id': source_board_id,
        'target_board_id': target_list.board_id,
    })


@kanban_bp.route('/api/checklists/<int:checklist_id>/copy', methods=['POST'])
@login_required
@check_module_access('module_kanban')
def api_copy_checklist(checklist_id):
    from app.utils.kanban_transfer import copy_checklist

    cl = db.session.get(KanbanChecklist, checklist_id)
    if not cl:
        return jsonify({'error': 'Not found'}), 404
    source_card, err = _require_card_edit(cl.card_id)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    target_card_id = data.get('target_card_id') or source_card.id
    target_card, target_err = _require_card_edit(target_card_id)
    if target_err:
        return target_err

    new_cl = copy_checklist(cl, target_card, position=data.get('position'))
    _log_activity(target_card.list.board_id, 'checklist_added', detail=new_cl.title, card_id=target_card.id)
    db.session.commit()

    payload = _serialize_card_detail(target_card, share_token=_share_token_from_request())
    _emit_board(target_card.list.board_id, 'card_updated', payload)
    return jsonify({'success': True, 'card': payload, 'checklist_id': new_cl.id}), 201


@kanban_bp.route('/api/checklists/<int:checklist_id>/move', methods=['POST'])
@login_required
@check_module_access('module_kanban')
def api_move_checklist(checklist_id):
    from app.utils.kanban_transfer import move_checklist

    cl = db.session.get(KanbanChecklist, checklist_id)
    if not cl:
        return jsonify({'error': 'Not found'}), 404
    source_card, err = _require_card_edit(cl.card_id)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    target_card_id = data.get('target_card_id')
    if not target_card_id:
        return jsonify({'error': 'target_card_id required'}), 400
    target_card, target_err = _require_card_edit(target_card_id)
    if target_err:
        return target_err

    source_board_id = source_card.list.board_id
    move_checklist(cl, target_card, position=data.get('position'))
    db.session.commit()

    if source_card.id != target_card.id:
        src_payload = _serialize_card_detail(source_card, share_token=_share_token_from_request())
        _emit_board(source_board_id, 'card_updated', src_payload)
    tgt_payload = _serialize_card_detail(target_card, share_token=_share_token_from_request())
    _emit_board(target_card.list.board_id, 'card_updated', tgt_payload)
    return jsonify({'success': True, 'card': tgt_payload})
