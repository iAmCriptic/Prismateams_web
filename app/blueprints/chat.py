from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, send_from_directory, current_app
from flask_login import login_required, current_user
from app import db
from app.models.calendar import CalendarEvent, EventParticipant
from app.models.chat import Chat, ChatMessage, ChatMember
from app.models.user import User
from app.models.file import Folder
from app.utils.private_files import can_view_folder
from app.utils.access_control import check_module_access, get_guest_accessible_items
from app.utils.chat_service import (
    has_structured_message_content as _has_structured_message_content,
    persist_outgoing_message,
    resolve_message_type as _resolve_message_type,
    safe_upload_filename as _safe_upload_filename,
    sanitize_poll_metadata as _sanitize_poll_metadata,
    user_can_manage_chat as _user_can_manage_chat,
    user_can_view_calendar_event as _user_can_view_calendar_event,
)
from app.utils.dashboard_events import emit_dashboard_update_multiple
from app.utils.i18n import translate
from app.utils.chat_visibility import visible_chat_user_filters, selectable_chat_user_filters
from app.utils.chat_nav import (
    CHAT_PINS_MAX,
    CHAT_WITH_MEMBERS,
    MESSAGE_WITH_SENDER,
    build_chat_nav_items,
    ensure_user_in_main_chat,
    get_main_chat,
    toggle_chat_pin,
    user_is_chat_member,
    wants_desktop_chat_layout,
)
from app.utils.meetings import meetings_module_available, meetings_runtime_ready
from datetime import datetime
from werkzeug.utils import secure_filename
import os
import json
import logging

logger = logging.getLogger(__name__)

chat_bp = Blueprint('chat', __name__)

# Initial page load: newest N messages; older via API ?before=
CHAT_INITIAL_MESSAGE_LIMIT = 50


def _chat_sse_url(chat_id):
    """SSE-URL nur mit Redis; sonst pollt der Client inkrementell."""
    if not current_app.config.get('REDIS_ENABLED'):
        return ''
    return url_for('sse.chat_events', chat_id=chat_id)


def allowed_file(filename):
    """Check if file extension is allowed."""
    ALLOWED_EXTENSIONS = {
        'png', 'jpg', 'jpeg', 'gif', 'webp',
        'mp4', 'webm', 'mov', 'avi',
        'ogg', 'mp3', 'wav', 'm4a', 'aac',
        'pdf', 'txt', 'csv', 'json', 'zip', '7z', 'rar',
        'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx'
    }
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def _build_calendar_message_metadata(event, current_user_status='pending'):
    is_all_day = False
    if event.start_time and event.end_time:
        starts_midnight = event.start_time.hour == 0 and event.start_time.minute == 0
        ends_same_day_2359 = (
            event.end_time.date() == event.start_time.date()
            and event.end_time.hour == 23
            and event.end_time.minute == 59
        )
        ends_next_day_midnight = (
            event.end_time.date() > event.start_time.date()
            and event.end_time.hour == 0
            and event.end_time.minute == 0
        )
        is_all_day = bool(starts_midnight and (ends_same_day_2359 or ends_next_day_midnight))
    participants = EventParticipant.query.filter_by(event_id=event.id).all()
    accepted_count = sum(1 for participant in participants if participant.status == 'accepted')
    declined_count = sum(1 for participant in participants if participant.status == 'declined')
    pending_count = sum(1 for participant in participants if participant.status == 'pending')
    from app.utils import get_local_time
    return {
        'event_id': event.id,
        'title': event.title,
        'description': event.description or '',
        'location': event.location or '',
        'start_time': event.start_time.isoformat() if event.start_time else None,
        'end_time': event.end_time.isoformat() if event.end_time else None,
        'start_time_label': 'Ganztägig' if is_all_day else (get_local_time(event.start_time).strftime('%H:%M') if event.start_time else ''),
        'end_time_label': '' if is_all_day else (get_local_time(event.end_time).strftime('%H:%M') if event.end_time else ''),
        'is_all_day': is_all_day,
        'event_url': url_for('calendar.view_event', event_id=event.id),
        'accepted_count': accepted_count,
        'declined_count': declined_count,
        'pending_count': pending_count,
        'participant_count': len(participants),
        'current_user_status': current_user_status or 'pending',
    }


@chat_bp.route('/')
@login_required
@check_module_access('module_chat')
def index():
    """List chats (mobile) or redirect to main chat (desktop shell)."""
    # Fresh installs: Haupt-Chat may exist before admin — self-heal membership
    membership = ensure_user_in_main_chat(current_user)
    main_chat = get_main_chat()

    # ?list=1 forces the list view and breaks desktop redirect loops
    force_list = request.args.get('list') == '1'
    if not force_list and wants_desktop_chat_layout(current_user, request) and main_chat:
        is_member = bool(membership) or user_is_chat_member(current_user, main_chat.id)
        if is_member:
            return redirect(url_for('chat.view_chat', chat_id=1))

    nav_items = build_chat_nav_items(current_user)
    preferred = (getattr(current_user, 'preferred_layout', None) or 'auto').strip().lower()
    # Client fallback only when layout is auto/desktop — never override explicit mobile preference
    desktop_main_chat_url = None
    if main_chat and preferred != 'mobile':
        desktop_main_chat_url = url_for('chat.view_chat', chat_id=1)

    return render_template(
        'chat/index.html',
        nav_items=nav_items,
        active_chat_id=None,
        desktop_main_chat_url=desktop_main_chat_url,
    )


@chat_bp.route('/api/search', methods=['GET'])
@login_required
@check_module_access('module_chat')
def search_chats_api():
    """Search accessible chats and chat messages for the navbar search."""
    q = (request.args.get('q') or '').strip()
    if not q:
        return jsonify({'success': True, 'query': '', 'chats': [], 'messages': []})

    from app.utils import get_local_time
    from app.utils.chat_nav import (
        CHAT_MEMBERS_WITH_USER,
        _visible_team_chat_ids,
        display_name_for_chat,
        other_user_for_chat,
    )

    memberships = (
        ChatMember.query.options(CHAT_MEMBERS_WITH_USER)
        .filter_by(user_id=current_user.id)
        .all()
    )
    chats = [m.chat for m in memberships if m.chat is not None]
    team_ids_present = {c.team_id for c in chats if c.team_id}
    visible_teams = _visible_team_chat_ids(team_ids_present)
    accessible_chats = [
        c for c in chats
        if c.is_main_chat or not c.team_id or c.team_id in visible_teams
    ]

    q_lower = q.lower()
    chat_by_id = {}
    matched_chats = []
    for chat in accessible_chats:
        chat_by_id[chat.id] = chat
        display_name = display_name_for_chat(chat, current_user.id)
        nav_id = 1 if chat.is_main_chat else chat.id
        other = other_user_for_chat(chat, current_user.id) if chat.is_direct_message else None
        name_hit = q_lower in (display_name or '').lower()
        email_hit = bool(other and other.email and q_lower in other.email.lower())
        if name_hit or email_hit:
            matched_chats.append({
                'id': chat.id,
                'nav_id': nav_id,
                'name': display_name,
                'is_main_chat': bool(chat.is_main_chat),
                'is_direct_message': bool(chat.is_direct_message),
                'is_team_chat': bool(chat.team_id),
                'member_count': len(chat.members) if chat.members is not None else 0,
                'url': url_for('chat.view_chat', chat_id=nav_id),
            })

    matched_chats = matched_chats[:10]

    matched_messages = []
    accessible_ids = list(chat_by_id.keys())
    if accessible_ids:
        msg_rows = (
            ChatMessage.query.options(MESSAGE_WITH_SENDER)
            .filter(
                ChatMessage.chat_id.in_(accessible_ids),
                ChatMessage.is_deleted.is_(False),
                ChatMessage.content.isnot(None),
                ChatMessage.content.ilike(f'%{q}%'),
            )
            .order_by(ChatMessage.created_at.desc())
            .limit(20)
            .all()
        )
        for msg in msg_rows:
            chat = chat_by_id.get(msg.chat_id)
            if not chat:
                continue
            nav_id = 1 if chat.is_main_chat else chat.id
            chat_name = display_name_for_chat(chat, current_user.id)
            sender_name = msg.sender.full_name if msg.sender else translate('chat.view.message.unknown_user')
            content_text = (msg.content or '').strip()
            snippet = content_text[:120] + ('…' if len(content_text) > 120 else '')
            matched_messages.append({
                'id': msg.id,
                'chat_id': msg.chat_id,
                'nav_id': nav_id,
                'chat_name': chat_name,
                'sender_name': sender_name,
                'content_snippet': snippet,
                'created_at': get_local_time(msg.created_at).strftime('%d.%m.%Y %H:%M'),
                'url': url_for('chat.view_chat', chat_id=nav_id, highlight=msg.id),
            })

    return jsonify({
        'success': True,
        'query': q,
        'chats': matched_chats,
        'messages': matched_messages,
    })


@chat_bp.route('/api/pin/<int:chat_id>', methods=['POST'])
@login_required
@check_module_access('module_chat')
def pin_chat_api(chat_id):
    """Toggle a chat pin (max CHAT_PINS_MAX)."""
    if hasattr(current_user, 'is_guest') and current_user.is_guest:
        return jsonify({'success': False, 'error': 'Keine Berechtigung.'}), 403

    if chat_id == 1:
        main_chat = Chat.query.filter_by(is_main_chat=True).first()
        if main_chat:
            chat_id = main_chat.id

    ok, pinned, error, count = toggle_chat_pin(current_user, chat_id)
    if not ok:
        return jsonify({
            'success': False,
            'error': error or 'Pin konnte nicht geändert werden.',
            'pinned': pinned,
            'count': count,
            'max': CHAT_PINS_MAX,
        }), 400

    return jsonify({
        'success': True,
        'pinned': pinned,
        'count': count,
        'max': CHAT_PINS_MAX,
        'chat_id': chat_id,
    })


@chat_bp.route('/<int:chat_id>')
@login_required
@check_module_access('module_chat')
def view_chat(chat_id):
    """View a specific chat."""
    # Special handling: If chat_id is 1, load the actual main chat
    # This ensures /chat/1 always shows the main chat, even if it has a different ID
    if chat_id == 1:
        main_chat = Chat.query.filter_by(is_main_chat=True).first()
        if main_chat:
            # Use the actual main chat ID for all operations, but keep URL as /chat/1
            actual_chat_id = main_chat.id
        else:
            flash(translate('chat.flash.main_chat_not_found'), 'danger')
            return redirect(url_for('chat.index', list=1))
    else:
        actual_chat_id = chat_id
    
    chat = Chat.query.options(CHAT_WITH_MEMBERS).filter_by(id=actual_chat_id).first_or_404()

    if chat.is_main_chat:
        ensure_user_in_main_chat(current_user)
    
    # Check if user is a member
    membership = ChatMember.query.filter_by(
        chat_id=actual_chat_id,
        user_id=current_user.id
    ).first()
    
    if not membership:
        flash(translate('chat.flash.not_member'), 'danger')
        # list=1 prevents /chat/ → /chat/1 redirect loop on desktop
        return redirect(url_for('chat.index', list=1))
    
    # Get newest messages only (older history via API cursor)
    highlight_id = request.args.get('highlight', type=int)
    messages = (
        ChatMessage.query.options(MESSAGE_WITH_SENDER)
        .filter_by(
            chat_id=actual_chat_id,
            is_deleted=False,
        )
        .order_by(ChatMessage.created_at.desc())
        .limit(CHAT_INITIAL_MESSAGE_LIMIT)
        .all()
    )
    if highlight_id and not any(m.id == highlight_id for m in messages):
        target_msg = ChatMessage.query.filter_by(
            id=highlight_id,
            chat_id=actual_chat_id,
            is_deleted=False,
        ).first()
        if target_msg:
            messages = (
                ChatMessage.query.options(MESSAGE_WITH_SENDER)
                .filter(
                    ChatMessage.chat_id == actual_chat_id,
                    ChatMessage.is_deleted.is_(False),
                    ChatMessage.id >= target_msg.id,
                )
                .order_by(ChatMessage.created_at.desc())
                .limit(200)
                .all()
            )
            if not any(m.id == highlight_id for m in messages):
                messages.append(target_msg)
    messages.reverse()

    has_older_messages = False
    if messages:
        oldest_id = messages[0].id
        has_older_messages = (
            db.session.query(ChatMessage.id)
            .filter(
                ChatMessage.chat_id == actual_chat_id,
                ChatMessage.is_deleted.is_(False),
                ChatMessage.id < oldest_id,
            )
            .limit(1)
            .first()
            is not None
        )
    
    # Update last read timestamp
    membership.last_read_at = datetime.utcnow()
    # Update user's last_seen for online status
    current_user.last_seen = datetime.utcnow()
    mentions_cleared = 0
    try:
        from app.utils.chat_mentions import mark_chat_mentions_read
        mentions_cleared = mark_chat_mentions_read(current_user.id, actual_chat_id)
    except Exception:
        pass
    try:
        from app.utils.notifications import mark_in_app_notifications_read
        mark_in_app_notifications_read(
            current_user.id,
            notification_type='chat',
            source_id=actual_chat_id,
        )
    except Exception:
        pass
    db.session.commit()
    if mentions_cleared:
        try:
            from app.utils.chat_mentions import unread_mention_count_for_user
            from app.utils.chat_unread import total_unread_count_for_user
            from app.utils.dashboard_events import emit_dashboard_update
            emit_dashboard_update(
                current_user.id,
                'chat_update',
                {
                    'count': total_unread_count_for_user(current_user.id),
                    'mention_count': unread_mention_count_for_user(current_user.id),
                },
            )
        except Exception:
            pass
    
    # Get chat members - use ChatMember as base to ensure all members are included
    chat_memberships = ChatMember.query.filter_by(chat_id=actual_chat_id).all()
    member_ids = [cm.user_id for cm in chat_memberships]
    if member_ids:
        members = User.query.filter(
            User.id.in_(member_ids),
            *visible_chat_user_filters(),
        ).all()
    else:
        members = []

    nav_items = build_chat_nav_items(current_user)
    active_nav_id = 1 if chat.is_main_chat else chat.id
    
    return render_template(
        'chat/view.html',
        chat=chat,
        messages=messages,
        has_older_messages=has_older_messages,
        members=members,
        nav_items=nav_items,
        active_chat_id=active_nav_id,
        can_start_meeting=meetings_module_available(current_user),
        meetings_enabled=meetings_runtime_ready(),
        chat_sse_url=_chat_sse_url(chat.id),
    )


@chat_bp.route('/<int:chat_id>/send', methods=['POST'])
@login_required
@check_module_access('module_chat')
def send_message(chat_id):
    """Send a message in a chat."""
    # Special handling: If chat_id is 1, use the actual main chat ID
    if chat_id == 1:
        main_chat = Chat.query.filter_by(is_main_chat=True).first()
        if main_chat:
            actual_chat_id = main_chat.id
        else:
            return jsonify({'error': 'Haupt-Chat nicht gefunden'}), 404
    else:
        actual_chat_id = chat_id
    
    chat = Chat.query.get_or_404(actual_chat_id)
    
    # Check if user is a member
    membership = ChatMember.query.filter_by(
        chat_id=actual_chat_id,
        user_id=current_user.id
    ).first()
    
    if not membership:
        return jsonify({'error': translate('chat.errors.unauthorized')}), 403
    
    payload = request.get_json(silent=True) if request.is_json else {}
    content = (payload.get('content') if payload else request.form.get('content', '')) or ''
    content = content.strip()
    file = request.files.get('file')
    requested_message_type = (payload.get('message_type') if payload else request.form.get('message_type', 'text')) or 'text'
    requested_message_type = requested_message_type.strip().lower()
    metadata = payload.get('metadata') if payload else None
    if metadata is None:
        metadata_raw = request.form.get('metadata')
        if metadata_raw:
            try:
                metadata = json.loads(metadata_raw)
            except Exception:
                metadata = None
    
    message_type = requested_message_type if requested_message_type in {'text', 'folder_link', 'calendar_event', 'poll'} else 'text'
    media_url = None
    
    # Handle file upload
    if file and file.filename:
        if not allowed_file(file.filename):
            return jsonify({'error': 'Dateityp nicht erlaubt'}), 400
        timestamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
        filename, original_filename = _safe_upload_filename(file.filename, timestamp)
        
        # Use absolute path with UPLOAD_FOLDER config
        project_root = os.path.dirname(current_app.root_path)
        upload_dir = os.path.join(project_root, current_app.config['UPLOAD_FOLDER'], 'chat')
        os.makedirs(upload_dir, exist_ok=True)
        filepath = os.path.join(upload_dir, filename)
        file.save(filepath)
        
        # Store only the filename for URL generation
        media_url = filename
        
        message_type = _resolve_message_type(filename, file.mimetype)
        if not isinstance(metadata, dict):
            metadata = {}
        metadata.setdefault('original_name', original_filename)
        try:
            metadata.setdefault('size_bytes', os.path.getsize(filepath))
        except Exception:
            pass
    
    if message_type == 'folder_link':
        if not isinstance(metadata, dict):
            metadata = {}
        raw_folder_id = metadata.get('folder_id')
        try:
            folder_id = int(raw_folder_id)
        except (TypeError, ValueError):
            return jsonify({'error': 'Bitte einen Ordner auswählen.'}), 400
        folder = Folder.query.get(folder_id)
        if not folder:
            return jsonify({'error': 'Ordner wurde nicht gefunden.'}), 404

        if not can_view_folder(folder, current_user):
            return jsonify({'error': 'Keine Berechtigung für diesen Ordner.'}), 403

        if current_user.is_guest:
            _, guest_folders = get_guest_accessible_items(current_user)
            accessible_folder_ids = {item.id for item in guest_folders}
            if folder.id not in accessible_folder_ids:
                return jsonify({'error': 'Gast Accounts haben keinen Zugriff auf diese Funktion'}), 403

        metadata = {
            'folder_id': folder.id,
            'folder_name': folder.name,
            'folder_path': folder.path,
            'folder_url': url_for('files.browse_folder', folder_id=folder.id),
        }
    if message_type == 'calendar_event':
        if not isinstance(metadata, dict):
            metadata = {}
        raw_event_id = metadata.get('event_id')
        try:
            event_id = int(raw_event_id)
        except (TypeError, ValueError):
            return jsonify({'error': 'Bitte einen Termin auswählen.'}), 400
        event = CalendarEvent.query.get(event_id)
        if not event:
            return jsonify({'error': 'Termin wurde nicht gefunden.'}), 404
        allowed_event, participation, event_error = _user_can_view_calendar_event(current_user, event)
        if not allowed_event:
            return jsonify({'error': event_error or 'Keine Berechtigung für diesen Termin.'}), 403

        metadata = _build_calendar_message_metadata(
            event,
            participation.status if participation else 'pending',
        )
    if message_type == 'poll':
        metadata = _sanitize_poll_metadata(metadata)

    if not content and not media_url and not _has_structured_message_content(message_type, metadata):
        return jsonify({'error': translate('chat.errors.message_empty')}), 400

    message = persist_outgoing_message(
        chat=chat,
        sender_id=current_user.id,
        content=content,
        message_type=message_type,
        media_url=media_url,
        metadata=metadata,
    )
    
    if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        from app.utils import get_local_time
        return jsonify({
            'id': message.id,
            'sender_id': current_user.id,
            'sender': current_user.full_name,
            'content': message.content,
            'message_type': message.message_type,
            'media_url': message.media_url,
            'metadata': message.get_metadata(),
            'created_at': get_local_time(message.created_at).isoformat()
        })
    
    # Always redirect to /chat/1 for main chat to keep URL consistent
    redirect_chat_id = 1 if chat.is_main_chat else chat_id
    return redirect(url_for('chat.view_chat', chat_id=redirect_chat_id))


@chat_bp.route('/<int:chat_id>/folder-options', methods=['GET'])
@login_required
@check_module_access('module_chat')
def get_chat_folder_options(chat_id):
    """Liefert auswählbare Ordner für den Chat-Attachment-Dialog."""
    if chat_id == 1:
        main_chat = Chat.query.filter_by(is_main_chat=True).first()
        if not main_chat:
            return jsonify({'error': 'Haupt-Chat nicht gefunden'}), 404
        actual_chat_id = main_chat.id
    else:
        actual_chat_id = chat_id

    membership = ChatMember.query.filter_by(chat_id=actual_chat_id, user_id=current_user.id).first()
    if not membership:
        return jsonify({'error': translate('chat.errors.unauthorized')}), 403

    if current_user.is_guest:
        _, folders = get_guest_accessible_items(current_user)
    else:
        all_folders = Folder.query.filter(Folder.deleted_at.is_(None)).order_by(Folder.name.asc()).all()
        folders = [f for f in all_folders if can_view_folder(f, current_user)]

    unique_folders = list({folder.id: folder for folder in folders}.values())
    Folder.prefetch_paths(unique_folders)
    sorted_folders = sorted(unique_folders, key=lambda folder: (folder.path or folder.name).lower())

    return jsonify({
        'success': True,
        'is_guest': bool(current_user.is_guest),
        'folders': [
            {
                'id': folder.id,
                'name': folder.name,
                'path': folder.path,
            }
            for folder in sorted_folders
        ],
    }), 200


@chat_bp.route('/create', methods=['GET', 'POST'])
@login_required
@check_module_access('module_chat')
def create_chat():
    """Create a new group chat or private chat."""
    if request.method == 'POST':
        chat_type = request.form.get('chat_type', 'group')
        is_private = (chat_type == 'private')
        
        if is_private:
            # Private Chat: nur ein Mitglied
            member_id = request.form.get('member')
            if not member_id:
                flash('Bitte wählen Sie eine Person für den privaten Chat aus.', 'danger')
                return redirect(url_for('chat.create_chat'))
            
            member_id = int(member_id)
            if member_id == current_user.id:
                flash(translate('chat.flash.no_self_chat'), 'warning')
                return redirect(url_for('chat.create_chat'))
            
            # Prüfe ob bereits ein privater Chat mit dieser Person existiert
            other_user = User.query.filter(
                User.id == member_id,
                *visible_chat_user_filters(),
            ).first_or_404()
            existing_dm = Chat.query.filter_by(is_direct_message=True).join(ChatMember).filter(
                ChatMember.user_id.in_([current_user.id, member_id])
            ).group_by(Chat.id).having(db.func.count(ChatMember.id) == 2).first()
            
            if existing_dm:
                flash(translate('chat.flash.private_chat_exists', name=other_user.full_name), 'info')
                return redirect(url_for('chat.view_chat', chat_id=existing_dm.id))
            
            # Erstelle privaten Chat - Name wird nur der andere Benutzer sein
            # (wird im Template dynamisch angepasst, damit jeder den Namen der anderen Person sieht)
            chat_name = f"{current_user.full_name}, {other_user.full_name}"
            new_chat = Chat(
                name=chat_name,
                is_main_chat=False,
                is_direct_message=True,
                created_by=current_user.id
            )
            db.session.add(new_chat)
            db.session.flush()
            
            # Füge beide Benutzer als Mitglieder hinzu
            member1 = ChatMember(chat_id=new_chat.id, user_id=current_user.id)
            member2 = ChatMember(chat_id=new_chat.id, user_id=member_id)
            db.session.add_all([member1, member2])
            
            db.session.commit()
            
            flash(translate('chat.flash.private_chat_created', name=other_user.full_name), 'success')
            return redirect(url_for('chat.view_chat', chat_id=new_chat.id))
        
        else:
            # Gruppen-Chat
            name = request.form.get('name', '').strip()
            description = request.form.get('description', '').strip() or None
            member_ids = request.form.getlist('members')
            
            if not name:
                flash(translate('chat.flash.enter_name'), 'danger')
                return redirect(url_for('chat.create_chat', step='group'))
            
            if not member_ids:
                flash(translate('chat.flash.select_member'), 'danger')
                return redirect(url_for('chat.create_chat', step='group'))
            
            # Create new group chat
            new_chat = Chat(
                name=name,
                description=description,
                is_main_chat=False,
                is_direct_message=False,
                created_by=current_user.id
            )
            db.session.add(new_chat)
            db.session.flush()

            # Optional group avatar (same pattern as update_chat)
            if 'avatar' in request.files:
                avatar_file = request.files['avatar']
                if avatar_file and avatar_file.filename and allowed_file(avatar_file.filename):
                    filename = secure_filename(avatar_file.filename)
                    timestamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
                    filename = f"{timestamp}_{filename}"
                    project_root = os.path.dirname(current_app.root_path)
                    avatar_dir = os.path.join(project_root, current_app.config['UPLOAD_FOLDER'], 'chat', 'avatars')
                    os.makedirs(avatar_dir, exist_ok=True)
                    filepath = os.path.join(avatar_dir, filename)
                    avatar_file.save(filepath)
                    new_chat.group_avatar = filename
            
            # Add creator as member
            creator_member = ChatMember(
                chat_id=new_chat.id,
                user_id=current_user.id
            )
            db.session.add(creator_member)
            
            # Add selected members
            candidate_ids = [int(mid) for mid in member_ids if int(mid) != current_user.id]
            valid_user_ids = (
                {
                    u.id
                    for u in User.query.filter(
                        User.id.in_(candidate_ids),
                        *visible_chat_user_filters(),
                    ).all()
                }
                if candidate_ids else set()
            )
            for member_id_int in candidate_ids:
                if member_id_int in valid_user_ids:
                    member = ChatMember(
                        chat_id=new_chat.id,
                        user_id=member_id_int
                    )
                    db.session.add(member)
            
            db.session.commit()
            
            flash(translate('chat.flash.group_chat_created', name=name), 'success')
            return redirect(url_for('chat.view_chat', chat_id=new_chat.id))
    
    # Get all selectable users for chat creation, including guests.
    users = User.query.filter(*selectable_chat_user_filters(include_guests=True)).order_by(User.first_name, User.last_name).all()
    group_step = request.args.get('step') == 'group'
    return render_template(
        'chat/create.html',
        users=users,
        group_step=group_step,
        nav_items=build_chat_nav_items(current_user),
        active_chat_id=None,
    )


@chat_bp.route('/direct/<int:user_id>')
@login_required
@check_module_access('module_chat')
def direct_message(user_id):
    """Start or continue a direct message with a user."""
    other_user = User.query.filter(
        User.id == user_id,
        *visible_chat_user_filters(),
    ).first_or_404()
    
    if user_id == current_user.id:
        flash(translate('chat.flash.no_self_chat'), 'warning')
        return redirect(url_for('chat.index'))
    
    # Check if DM already exists
    existing_dm = Chat.query.filter_by(is_direct_message=True).join(ChatMember).filter(
        ChatMember.user_id.in_([current_user.id, user_id])
    ).group_by(Chat.id).having(db.func.count(ChatMember.id) == 2).first()
    
    if existing_dm:
        return redirect(url_for('chat.view_chat', chat_id=existing_dm.id))
    
    # Create new DM
    dm_chat = Chat(
        name=f"{current_user.full_name}, {other_user.full_name}",
        is_main_chat=False,
        is_direct_message=True,
        created_by=current_user.id
    )
    db.session.add(dm_chat)
    db.session.flush()
    
    # Add both users as members
    member1 = ChatMember(chat_id=dm_chat.id, user_id=current_user.id)
    member2 = ChatMember(chat_id=dm_chat.id, user_id=user_id)
    db.session.add_all([member1, member2])
    db.session.commit()
    
    return redirect(url_for('chat.view_chat', chat_id=dm_chat.id))


def _chat_media_basename(filename):
    """Return a single path segment or None if the name is unsafe."""
    if not filename:
        return None
    name = filename.replace('\\', '/').strip('/')
    if not name or '/' in name or name in ('.', '..'):
        return None
    # Reject absolute / drive paths and traversal leftovers
    if os.path.basename(name) != name:
        return None
    return name


def _user_can_access_chat_media(user, *, is_avatar, basename):
    """True if user is a member of a chat that owns this media/avatar file."""
    if not user or not basename:
        return False
    if is_avatar:
        chat_ids = [
            row[0]
            for row in Chat.query.filter_by(group_avatar=basename).with_entities(Chat.id).all()
        ]
    else:
        chat_ids = [
            row[0]
            for row in (
                ChatMessage.query.filter_by(media_url=basename, is_deleted=False)
                .with_entities(ChatMessage.chat_id)
                .distinct()
                .all()
            )
        ]
    if not chat_ids:
        return False
    return any(user_is_chat_member(user, chat_id) for chat_id in chat_ids)


@chat_bp.route('/media/<path:filename>')
@login_required
@check_module_access('module_chat')
def serve_media(filename):
    """Serve uploaded chat media; only for chats the user is a member of."""
    try:
        raw = (filename or '').replace('\\', '/').lstrip('/')
        is_avatar = raw.startswith('avatars/')
        basename = _chat_media_basename(raw[len('avatars/'):] if is_avatar else raw)
        if not basename:
            return jsonify({'error': 'File not found'}), 404

        if not _user_can_access_chat_media(current_user, is_avatar=is_avatar, basename=basename):
            return jsonify({'error': 'Forbidden'}), 403

        project_root = os.path.dirname(current_app.root_path)
        upload_root = os.path.join(project_root, current_app.config['UPLOAD_FOLDER'], 'chat')
        directory = os.path.join(upload_root, 'avatars') if is_avatar else upload_root
        directory = os.path.realpath(directory)
        full_path = os.path.realpath(os.path.join(directory, basename))
        try:
            if os.path.commonpath([directory, full_path]) != directory:
                return jsonify({'error': 'File not found'}), 404
        except ValueError:
            return jsonify({'error': 'File not found'}), 404

        if not os.path.isfile(full_path):
            return jsonify({'error': 'File not found'}), 404

        return send_from_directory(directory, basename)
    except FileNotFoundError:
        return jsonify({'error': 'File not found'}), 404
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@chat_bp.route('/<int:chat_id>/update', methods=['POST'])
@login_required
@check_module_access('module_chat')
def update_chat(chat_id):
    """Update chat settings (name, description, avatar)."""
    # Special handling: If chat_id is 1, use the actual main chat ID
    if chat_id == 1:
        main_chat = Chat.query.filter_by(is_main_chat=True).first()
        if main_chat:
            actual_chat_id = main_chat.id
        else:
            return jsonify({'error': 'Haupt-Chat nicht gefunden'}), 404
    else:
        actual_chat_id = chat_id
    
    chat = Chat.query.get_or_404(actual_chat_id)
    
    # Check if user is a member
    membership = ChatMember.query.filter_by(
        chat_id=actual_chat_id,
        user_id=current_user.id
    ).first()
    
    if not membership:
        return jsonify({'error': translate('chat.errors.unauthorized')}), 403
    
    # Only allow updating group chats (not main chat, direct messages, or team chats)
    if chat.is_main_chat:
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'error': translate('chat.errors.main_chat_cannot_edit')}), 400
        flash(translate('chat.flash.main_chat_cannot_edit'), 'danger')
        return redirect(url_for('chat.view_chat', chat_id=1))
    if chat.is_direct_message:
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'error': translate('chat.errors.private_chat_cannot_edit')}), 400
        flash(translate('chat.flash.private_chat_cannot_edit'), 'danger')
        return redirect(url_for('chat.view_chat', chat_id=chat_id))
    if chat.team_id:
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'error': 'Team-Chats können hier nicht bearbeitet werden.'}), 400
        flash('Team-Chats können hier nicht bearbeitet werden.', 'danger')
        return redirect(url_for('chat.view_chat', chat_id=chat_id))

    if not _user_can_manage_chat(current_user, chat):
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'error': translate('chat.errors.unauthorized')}), 403
        flash(translate('chat.errors.unauthorized'), 'danger')
        return redirect(url_for('chat.view_chat', chat_id=chat_id))
    
    # Update name
    if 'name' in request.form:
        new_name = request.form.get('name', '').strip()
        if new_name:
            chat.name = new_name
    
    # Update description
    if 'description' in request.form:
        chat.description = request.form.get('description', '').strip()
    
    # Handle avatar upload
    if 'avatar' in request.files:
        avatar_file = request.files['avatar']
        if avatar_file and avatar_file.filename and allowed_file(avatar_file.filename):
            # Delete old avatar if exists
            if chat.group_avatar:
                project_root = os.path.dirname(current_app.root_path)
                old_avatar_path = os.path.join(
                    project_root, 
                    current_app.config['UPLOAD_FOLDER'], 
                    'chat', 
                    'avatars', 
                    chat.group_avatar
                )
                if os.path.exists(old_avatar_path):
                    try:
                        os.remove(old_avatar_path)
                    except:
                        pass
            
            # Save new avatar
            filename = secure_filename(avatar_file.filename)
            timestamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
            filename = f"{timestamp}_{filename}"
            
            project_root = os.path.dirname(current_app.root_path)
            avatar_dir = os.path.join(project_root, current_app.config['UPLOAD_FOLDER'], 'chat', 'avatars')
            os.makedirs(avatar_dir, exist_ok=True)
            filepath = os.path.join(avatar_dir, filename)
            avatar_file.save(filepath)
            chat.group_avatar = filename
    
    # Handle avatar removal
    if 'remove_avatar' in request.form and request.form.get('remove_avatar') == '1':
        if chat.group_avatar:
            project_root = os.path.dirname(current_app.root_path)
            avatar_path = os.path.join(
                project_root, 
                current_app.config['UPLOAD_FOLDER'], 
                'chat', 
                'avatars', 
                chat.group_avatar
            )
            if os.path.exists(avatar_path):
                try:
                    os.remove(avatar_path)
                except:
                    pass
            chat.group_avatar = None
    
    # Update group chat members when submitted from settings form
    if not chat.is_direct_message and not chat.is_main_chat and not chat.team_id and request.method == 'POST':
        selected_member_ids = set()
        for member_id in request.form.getlist('members'):
            try:
                selected_member_ids.add(int(member_id))
            except (TypeError, ValueError):
                continue
        selected_member_ids.add(current_user.id)

        other_member_ids = selected_member_ids - {current_user.id}
        if not other_member_ids:
            flash(translate('chat.flash.select_member'), 'danger')
            redirect_chat_id = 1 if chat.is_main_chat else chat_id
            return redirect(url_for('chat.chat_settings', chat_id=redirect_chat_id))

        existing_member_ids = {
            cm.user_id for cm in ChatMember.query.filter_by(chat_id=actual_chat_id).all()
        }

        removed_ids = [uid for uid in (existing_member_ids - selected_member_ids) if uid != current_user.id]
        if removed_ids:
            ChatMember.query.filter(
                ChatMember.chat_id == actual_chat_id,
                ChatMember.user_id.in_(removed_ids),
            ).delete(synchronize_session=False)

        added_ids = list(selected_member_ids - existing_member_ids)
        if added_ids:
            valid_added = {
                u.id
                for u in User.query.filter(
                    User.id.in_(added_ids),
                    *visible_chat_user_filters(),
                ).all()
            }
            for user_id in added_ids:
                if user_id in valid_added:
                    db.session.add(ChatMember(chat_id=actual_chat_id, user_id=user_id))

    chat.updated_at = datetime.utcnow()
    db.session.commit()
    
    if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({
            'success': True,
            'message': 'Chat erfolgreich aktualisiert',
            'chat': {
                'id': chat.id,
                'name': chat.name,
                'description': chat.description,
                'group_avatar': chat.group_avatar
            }
        })
    
    flash(translate('chat.flash.updated'), 'success')
    # Always redirect to /chat/1 for main chat to keep URL consistent
    redirect_chat_id = 1 if chat.is_main_chat else chat_id
    return redirect(url_for('chat.view_chat', chat_id=redirect_chat_id))


@chat_bp.route('/<int:chat_id>/delete', methods=['POST'])
@login_required
@check_module_access('module_chat')
def delete_chat(chat_id):
    """Delete a chat (main chat cannot be deleted)."""
    # Special handling: If chat_id is 1, use the actual main chat ID
    if chat_id == 1:
        main_chat = Chat.query.filter_by(is_main_chat=True).first()
        if main_chat:
            actual_chat_id = main_chat.id
        else:
            return jsonify({'error': 'Haupt-Chat nicht gefunden'}), 404
    else:
        actual_chat_id = chat_id
    
    chat = Chat.query.get_or_404(actual_chat_id)
    
    # Prevent deletion of main chat, bound team chat, or direct messages
    if chat.is_main_chat:
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'error': translate('chat.errors.main_chat_cannot_delete')}), 400
        flash('Der Haupt-Chat kann nicht gelöscht werden', 'danger')
        return redirect(url_for('chat.view_chat', chat_id=1))
    if chat.team_id:
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'error': translate('chat.errors.team_chat_cannot_delete')}), 400
        flash(translate('chat.flash.team_chat_cannot_delete'), 'danger')
        return redirect(url_for('chat.view_chat', chat_id=chat_id))
    if chat.is_direct_message:
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'error': translate('chat.errors.private_chat_cannot_edit')}), 400
        flash(translate('chat.flash.private_chat_cannot_edit'), 'danger')
        return redirect(url_for('chat.view_chat', chat_id=chat_id))
    
    # Check if user is a member
    membership = ChatMember.query.filter_by(
        chat_id=actual_chat_id,
        user_id=current_user.id
    ).first()
    
    if not membership:
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'error': translate('chat.errors.not_member')}), 403
        flash('Sie sind kein Mitglied dieses Chats', 'danger')
        return redirect(url_for('chat.index'))

    if not _user_can_manage_chat(current_user, chat):
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'error': translate('chat.errors.unauthorized')}), 403
        flash(translate('chat.errors.unauthorized'), 'danger')
        return redirect(url_for('chat.view_chat', chat_id=chat_id))
    
    # Delete chat (cascade will handle messages and members)
    db.session.delete(chat)
    db.session.commit()
    
    if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({'success': True, 'message': 'Chat erfolgreich gelöscht'})
    
    flash(translate('chat.flash.deleted'), 'success')
    return redirect(url_for('chat.index'))


@chat_bp.route('/<int:chat_id>/settings', methods=['GET', 'POST'])
@login_required
@check_module_access('module_chat')
def chat_settings(chat_id):
    """Chat settings page."""
    # Special handling: If chat_id is 1, use the actual main chat ID
    if chat_id == 1:
        main_chat = Chat.query.filter_by(is_main_chat=True).first()
        if main_chat:
            actual_chat_id = main_chat.id
        else:
            flash('Haupt-Chat nicht gefunden.', 'danger')
            return redirect(url_for('chat.index'))
    else:
        actual_chat_id = chat_id
    
    chat = Chat.query.get_or_404(actual_chat_id)
    
    # Check if user is a member
    membership = ChatMember.query.filter_by(
        chat_id=actual_chat_id,
        user_id=current_user.id
    ).first()
    
    if not membership:
        flash('Sie sind kein Mitglied dieses Chats.', 'danger')
        return redirect(url_for('chat.index'))
    
    # Only allow editing group chats (not main chat, direct messages, or team chats)
    if chat.is_main_chat:
        flash(translate('chat.flash.main_chat_cannot_edit'), 'danger')
        return redirect(url_for('chat.view_chat', chat_id=1))
    if chat.is_direct_message:
        flash(translate('chat.flash.private_chat_cannot_edit'), 'danger')
        return redirect(url_for('chat.view_chat', chat_id=chat_id))
    if chat.team_id:
        flash('Team-Chats können hier nicht bearbeitet werden.', 'danger')
        return redirect(url_for('chat.view_chat', chat_id=chat_id))

    if not _user_can_manage_chat(current_user, chat):
        flash(translate('chat.errors.unauthorized'), 'danger')
        return redirect(url_for('chat.view_chat', chat_id=chat_id))
    
    if request.method == 'POST':
        return update_chat(chat_id)
    
    # Get chat members
    chat_memberships = ChatMember.query.filter_by(chat_id=actual_chat_id).all()
    member_ids = [cm.user_id for cm in chat_memberships]
    if member_ids:
        members = User.query.filter(
            User.id.in_(member_ids),
            *visible_chat_user_filters(),
        ).all()
    else:
        members = []

    users = User.query.filter(*selectable_chat_user_filters(include_guests=True)).order_by(User.first_name, User.last_name).all()
    
    return render_template(
        'chat/settings.html',
        chat=chat,
        members=members,
        users=users,
        nav_items=build_chat_nav_items(current_user),
        active_chat_id=1 if chat.is_main_chat else chat.id,
    )



