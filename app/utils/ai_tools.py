"""AI assistant tool registry, permission checks, and signed confirmation engine."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from datetime import datetime, timedelta
from typing import Any, Optional

from flask import current_app, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from werkzeug.utils import secure_filename

from app import db
from app.utils.access_control import has_module_access
from app.utils.ai_booking_tools import (
    BOOKING_TOOL_META,
    exec_booking_read_tool,
    execute_booking_pending_action,
    get_booking_tool_schemas,
    stage_booking_write_tool,
)
from app.utils.ai_email_tools import (
    EMAIL_CONFIRM_READ_TOOLS,
    EMAIL_TOOL_META,
    exec_email_read_tool,
    execute_email_pending_action,
    get_email_tool_schemas,
    stage_email_confirmed_tool,
)
from app.utils.common import is_module_enabled
from app.utils.i18n import translate


_TOKEN_SALT = 'prismateams-ai-pending-action'
_TOKEN_MAX_AGE = 900  # 15 minutes
_CONSUMED_JTI_KEY = 'ai_consumed_action_jtis'


def _action_serializer() -> URLSafeTimedSerializer:
    secret = current_app.config.get('SECRET_KEY') or os.environ.get('SECRET_KEY')
    if not secret:
        if current_app.debug or current_app.testing:
            secret = 'dev-ai-action-secret'
        else:
            raise RuntimeError('SECRET_KEY must be configured in production')
    return URLSafeTimedSerializer(secret, salt=_TOKEN_SALT)


def _load_consumed_jtis() -> dict[str, float]:
    from app.models.settings import SystemSettings

    row = SystemSettings.query.filter_by(key=_CONSUMED_JTI_KEY).first()
    if not row or not row.value:
        return {}
    try:
        data = json.loads(row.value)
        if not isinstance(data, dict):
            return {}
        now = time.time()
        return {str(k): float(v) for k, v in data.items() if isinstance(v, (int, float)) and float(v) > now}
    except Exception:
        return {}


def _is_action_jti_consumed(jti: str) -> bool:
    from app.models.settings import SystemSettings

    if not jti:
        return True
    if SystemSettings.query.filter_by(key=f'ai_jti_{jti}').first() is not None:
        return True
    return jti in _load_consumed_jtis()


def _consume_action_jti(jti: str) -> None:
    from app.models.settings import SystemSettings

    if not jti:
        raise BadSignature('Missing action jti')
    db.session.add(SystemSettings(
        key=f'ai_jti_{jti}',
        value=str(time.time() + _TOKEN_MAX_AGE),
        description='Verbrauchtes KI-Aktions-Token',
    ))
    try:
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        raise BadSignature('Action already executed') from exc


def sign_pending_action(user_id: int, tool_name: str, args: dict[str, Any]) -> str:
    return _action_serializer().dumps({
        'user_id': user_id,
        'tool': tool_name,
        'args': args,
        'jti': secrets.token_urlsafe(16),
    })


def verify_pending_action(token: str, user_id: int) -> dict[str, Any]:
    data = _action_serializer().loads(token, max_age=_TOKEN_MAX_AGE)
    if not isinstance(data, dict) or data.get('user_id') != user_id:
        raise BadSignature('User mismatch')
    jti = data.get('jti')
    if not isinstance(jti, str) or not jti or _is_action_jti_consumed(jti):
        raise BadSignature('Action already executed')
    return data


def sign_assistant_message(user_id: int, content: str) -> str:
    digest = hashlib.sha256((content or '').encode('utf-8')).hexdigest()
    return _action_serializer().dumps({'u': user_id, 'h': digest, 't': 'asst'})


def verify_assistant_message(sig: str, user_id: int, content: str) -> bool:
    if not sig or not isinstance(sig, str):
        return False
    try:
        data = _action_serializer().loads(sig, max_age=86400)
    except (BadSignature, SignatureExpired):
        return False
    if not isinstance(data, dict) or data.get('t') != 'asst' or data.get('u') != user_id:
        return False
    expected = hashlib.sha256((content or '').encode('utf-8')).hexdigest()
    return secrets.compare_digest(str(data.get('h') or ''), expected)


def sign_confirmed_tool_result(user_id: int, tool_name: str, result: dict[str, Any]) -> str:
    return _action_serializer().dumps({
        't': 'followup',
        'user_id': user_id,
        'tool': tool_name,
        'result': result,
        'jti': secrets.token_urlsafe(16),
    })


def verify_confirmed_tool_result(token: str, user_id: int) -> dict[str, Any]:
    data = _action_serializer().loads(token, max_age=300)
    if not isinstance(data, dict) or data.get('t') != 'followup' or data.get('user_id') != user_id:
        raise BadSignature('Invalid followup token')
    jti = data.get('jti')
    if not isinstance(jti, str) or not jti or _is_action_jti_consumed(jti):
        raise BadSignature('Followup already consumed')
    _consume_action_jti(jti)
    return data


# Tool specifications: (scope_key, module_key, is_write)
_TOOL_META: dict[str, tuple[str, Optional[str], bool]] = {
    'kanban_list_boards': ('kanban', 'module_kanban', False),
    'kanban_search_cards': ('kanban', 'module_kanban', False),
    'kanban_create_board': ('kanban', 'module_kanban', True),
    'kanban_create_list': ('kanban', 'module_kanban', True),
    'kanban_create_card': ('kanban', 'module_kanban', True),
    'calendar_list_calendars': ('calendar', 'module_calendar', False),
    'calendar_search_events': ('calendar', 'module_calendar', False),
    'calendar_create_event': ('calendar', 'module_calendar', True),
    'files_list_folders': ('files', 'module_files', False),
    'files_search': ('files', 'module_files', False),
    'files_create_text_file': ('files', 'module_files', True),
    'todo_list': ('todos', 'module_todos', False),
    'todo_create': ('todos', 'module_todos', True),
    'duty_roster_get_shifts': ('duty_roster', 'module_duty_roster', False),
    'events_list': ('events', 'module_events', False),
    'chat_list_chats': ('chat', 'module_chat', False),
    'chat_send_message': ('chat', 'module_chat', True),
    'module_search_items': ('search', None, False),
    'portal_search': ('search', None, False),
    'submit_problem_report': ('feedback', None, True),
    **BOOKING_TOOL_META,
    **EMAIL_TOOL_META,
}


def is_tool_allowed(user, tool_name: str, config: dict[str, Any]) -> bool:
    """Enforce admin access_mode, allowed_scopes, global module toggle, and user module access."""
    meta = _TOOL_META.get(tool_name)
    if not meta:
        return False
    scope_key, module_key, is_write = meta
    access_mode = config.get('access_mode', 'read_write')
    allowed_scopes = config.get('allowed_scopes') or {}

    if not allowed_scopes.get(scope_key, False):
        return False
    if tool_name == 'submit_problem_report':
        return bool((config.get('feedback_email') or '').strip())
    if access_mode == 'feedback_only':
        return False
    if access_mode == 'read_only' and is_write:
        return False
    if module_key:
        if not is_module_enabled(module_key) or not has_module_access(user, module_key):
            return False
    return True


def _tool_schemas() -> list[dict[str, Any]]:
    return [
        {
            'name': 'kanban_list_boards',
            'description': 'List accessible Kanban boards and their list IDs.',
            'parameters': {'type': 'object', 'properties': {}, 'required': []},
        },
        {
            'name': 'kanban_search_cards',
            'description': 'Search Kanban cards by title or description.',
            'parameters': {
                'type': 'object',
                'properties': {'query': {'type': 'string'}},
                'required': ['query'],
            },
        },
        {
            'name': 'kanban_create_board',
            'description': 'Stage creating a new Kanban board, optionally with custom lists and cards (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'title': {'type': 'string'},
                    'description': {'type': 'string'},
                    'lists': {'type': 'array', 'items': {'type': 'string'}},
                    'cards': {
                        'type': 'array',
                        'items': {
                            'type': 'object',
                            'properties': {
                                'list': {'type': 'string'},
                                'title': {'type': 'string'},
                                'description': {'type': 'string'},
                            },
                            'required': ['title'],
                        },
                    },
                },
                'required': ['title'],
            },
        },
        {
            'name': 'kanban_create_list',
            'description': 'Stage creating a new list in a Kanban board (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'board_id': {'type': 'integer'},
                    'title': {'type': 'string'},
                },
                'required': ['board_id', 'title'],
            },
        },
        {
            'name': 'kanban_create_card',
            'description': 'Stage creating a new card in a Kanban list (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'list_id': {'type': 'integer'},
                    'title': {'type': 'string'},
                    'description': {'type': 'string'},
                },
                'required': ['list_id', 'title'],
            },
        },
        {
            'name': 'calendar_list_calendars',
            'description': 'List calendars the user can access.',
            'parameters': {'type': 'object', 'properties': {}, 'required': []},
        },
        {
            'name': 'calendar_search_events',
            'description': 'Search calendar events by title or location.',
            'parameters': {
                'type': 'object',
                'properties': {'query': {'type': 'string'}},
                'required': ['query'],
            },
        },
        {
            'name': 'calendar_create_event',
            'description': 'Stage creating a calendar event (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'calendar_id': {'type': 'integer'},
                    'title': {'type': 'string'},
                    'start_iso': {'type': 'string', 'description': 'ISO datetime YYYY-MM-DDTHH:MM'},
                    'end_iso': {'type': 'string', 'description': 'Optional ISO datetime'},
                    'location': {'type': 'string'},
                    'description': {'type': 'string'},
                },
                'required': ['title', 'start_iso'],
            },
        },
        {
            'name': 'files_list_folders',
            'description': 'List accessible file folders.',
            'parameters': {'type': 'object', 'properties': {}, 'required': []},
        },
        {
            'name': 'files_search',
            'description': 'Search accessible files by name.',
            'parameters': {
                'type': 'object',
                'properties': {'query': {'type': 'string'}},
                'required': ['query'],
            },
        },
        {
            'name': 'files_create_text_file',
            'description': 'Stage creating a text or markdown file (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'filename': {'type': 'string'},
                    'content': {'type': 'string'},
                    'folder_id': {'type': 'integer'},
                },
                'required': ['filename', 'content'],
            },
        },
        {
            'name': 'todo_list',
            'description': 'List open personal To-Do items.',
            'parameters': {'type': 'object', 'properties': {}, 'required': []},
        },
        {
            'name': 'todo_create',
            'description': 'Stage creating a To-Do item (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'title': {'type': 'string'},
                    'due_date': {'type': 'string', 'description': 'Optional YYYY-MM-DD'},
                },
                'required': ['title'],
            },
        },
        {
            'name': 'duty_roster_get_shifts',
            'description': 'Get the current user duty roster shifts for a date range (YYYY-MM-DD).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'date_from': {'type': 'string', 'description': 'Start date YYYY-MM-DD'},
                    'date_to': {'type': 'string', 'description': 'Optional end date YYYY-MM-DD'},
                },
                'required': ['date_from'],
            },
        },
        {
            'name': 'events_list',
            'description': 'List planned/active events (Veranstaltungen), optionally filtered by keyword.',
            'parameters': {
                'type': 'object',
                'properties': {
                    'query': {'type': 'string', 'description': 'Optional search keyword'},
                },
                'required': [],
            },
        },
        {
            'name': 'chat_list_chats',
            'description': 'List accessible chats (including main chat, team chats, and group/direct chats).',
            'parameters': {'type': 'object', 'properties': {}, 'required': []},
        },
        {
            'name': 'chat_send_message',
            'description': 'Stage sending a text message to a chat (requires user confirmation).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'chat_id': {'type': 'integer'},
                    'message': {'type': 'string'},
                },
                'required': ['chat_id', 'message'],
            },
        },
        {
            'name': 'module_search_items',
            'description': 'Search items in a specific module (wiki, contacts, events, inventory, protocols, manuals, shortlinks).',
            'parameters': {
                'type': 'object',
                'properties': {
                    'module': {
                        'type': 'string',
                        'enum': ['wiki', 'contacts', 'events', 'inventory', 'protocols', 'manuals', 'shortlinks'],
                    },
                    'query': {'type': 'string'},
                },
                'required': ['module', 'query'],
            },
        },
        {
            'name': 'portal_search',
            'description': 'Search across allowed portal modules.',
            'parameters': {
                'type': 'object',
                'properties': {'query': {'type': 'string'}},
                'required': ['query'],
            },
        },
        {
            'name': 'submit_problem_report',
            'description': 'Stage sending a problem report email after gathering module, expectation, and actual error from the user.',
            'parameters': {
                'type': 'object',
                'properties': {
                    'title': {'type': 'string'},
                    'module': {'type': 'string'},
                    'description': {'type': 'string'},
                    'steps_to_reproduce': {'type': 'string'},
                },
                'required': ['title', 'description'],
            },
        },
        *get_booking_tool_schemas(),
        *get_email_tool_schemas(),
    ]


def get_allowed_tool_schemas(user, config: dict[str, Any]) -> list[dict[str, Any]]:
    """Return only tool schemas permitted for this user and admin config (saves tokens)."""
    return [t for t in _tool_schemas() if is_tool_allowed(user, t['name'], config)]


def _accessible_calendars_for_user(user):
    from app.models.calendar import Calendar
    from app.utils.multi_calendars import can_view_calendar

    cals = Calendar.query.order_by(Calendar.is_default.desc(), Calendar.name.asc()).all()
    return [c for c in cals if can_view_calendar(user, c)]


def _accessible_folders_for_user(user):
    from app.models.file import Folder
    from app.utils.private_files import (
        can_view_folder,
        get_user_assigned_folders,
        is_user_folder_restricted,
    )

    if getattr(user, 'is_guest', False):
        return []
    if is_user_folder_restricted(user):
        assigned, _ = get_user_assigned_folders(user)
        return assigned[:20]
    candidates = (
        Folder.query.filter(Folder.deleted_at.is_(None))
        .order_by(Folder.name.asc())
        .limit(80)
        .all()
    )
    return [f for f in candidates if can_view_folder(f, user)][:20]


def _exec_read_tool(user, tool_name: str, args: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    if tool_name == 'kanban_list_boards':
        from app.utils.kanban_access import accessible_boards_query

        boards = accessible_boards_query(user).limit(15).all()
        return {
            'boards': [
                {
                    'id': b.id,
                    'title': b.title,
                    'lists': [{'id': lst.id, 'title': lst.title} for lst in (b.lists or [])[:12]],
                }
                for b in boards
            ]
        }

    if tool_name == 'kanban_search_cards':
        from app.models.kanban import KanbanCard, KanbanList
        from app.utils.kanban_access import accessible_boards_query

        q = (args.get('query') or '').strip()
        board_ids = [b.id for b in accessible_boards_query(user).all()]
        if not board_ids or not q:
            return {'cards': []}
        cards = (
            KanbanCard.query.join(KanbanList, KanbanCard.list_id == KanbanList.id)
            .filter(
                KanbanList.board_id.in_(board_ids),
                KanbanCard.archived_at.is_(None),
                or_(KanbanCard.title.ilike(f'%{q}%'), KanbanCard.description.ilike(f'%{q}%')),
            )
            .limit(8)
            .all()
        )
        return {
            'cards': [
                {
                    'id': c.id,
                    'title': c.title,
                    'list': c.kanban_list.title if c.kanban_list else '',
                    'url': url_for('kanban.board', board_id=c.kanban_list.board.public_id or c.kanban_list.board_id)
                    if c.kanban_list and c.kanban_list.board else '',
                }
                for c in cards
            ]
        }

    if tool_name == 'calendar_list_calendars':
        cals = _accessible_calendars_for_user(user)[:15]
        return {
            'calendars': [
                {'id': c.id, 'name': c.name, 'type': c.calendar_type, 'read_only': bool(c.remote_read_only)}
                for c in cals
            ]
        }

    if tool_name == 'calendar_search_events':
        from app.models.calendar import CalendarEvent

        q = (args.get('query') or '').strip()
        cal_ids = [c.id for c in _accessible_calendars_for_user(user)]
        if not cal_ids or not q:
            return {'events': []}
        events = (
            CalendarEvent.query.filter(
                CalendarEvent.calendar_id.in_(cal_ids),
                or_(CalendarEvent.title.ilike(f'%{q}%'), CalendarEvent.location.ilike(f'%{q}%')),
            )
            .order_by(CalendarEvent.start_time.desc())
            .limit(8)
            .all()
        )
        return {
            'events': [
                {
                    'id': ev.id,
                    'title': ev.title,
                    'start': ev.start_time.isoformat(timespec='minutes') if ev.start_time else '',
                    'location': ev.location or '',
                    'url': url_for('calendar.index'),
                }
                for ev in events
            ]
        }

    if tool_name == 'files_list_folders':
        folders = _accessible_folders_for_user(user)
        return {'folders': [{'id': f.id, 'name': f.name, 'space': f.space} for f in folders]}

    if tool_name == 'files_search':
        from app.models.file import File
        from app.utils.private_files import can_view_file

        q = (args.get('query') or '').strip()
        if not q or getattr(user, 'is_guest', False):
            return {'files': []}
        candidates = (
            File.query.filter(
                File.deleted_at.is_(None),
                File.is_current.is_(True),
                File.name.ilike(f'%{q}%'),
            )
            .limit(40)
            .all()
        )
        files = [f for f in candidates if can_view_file(f, user)][:8]
        return {
            'files': [
                {'id': f.id, 'name': f.name, 'url': url_for('files.view_file', file_id=f.id)}
                for f in files
            ]
        }

    if tool_name == 'todo_list':
        from app.models.todo import TodoItem
        from app.utils.user_content_access import user_may_access_private

        if getattr(user, 'is_guest', False) or not user_may_access_private(user):
            return {'todos': []}

        items = (
            TodoItem.query.filter(
                TodoItem.is_completed.is_(False),
                or_(TodoItem.created_by_id == user.id, TodoItem.assignee_id == user.id),
            )
            .order_by(TodoItem.position.asc(), TodoItem.id.desc())
            .limit(10)
            .all()
        )
        return {
            'todos': [
                {
                    'id': t.id,
                    'title': t.title,
                    'due_date': t.due_date.isoformat() if t.due_date else None,
                    'url': url_for('todos.index'),
                }
                for t in items
            ]
        }

    if tool_name == 'duty_roster_get_shifts':
        from datetime import date as _date
        from app.models.duty_roster import (
            DutyRoster,
            DutyRosterColumn,
            DutyRosterDay,
            DutyRosterEntry,
        )
        from app.models.team import TeamMember

        try:
            d_from = _date.fromisoformat((args.get('date_from') or '').strip()[:10])
        except ValueError:
            return {'error': 'Invalid date_from (expected YYYY-MM-DD)'}
        try:
            d_to_raw = (args.get('date_to') or '').strip()[:10]
            d_to = _date.fromisoformat(d_to_raw) if d_to_raw else d_from
        except ValueError:
            d_to = d_from
        if d_to < d_from:
            d_to = d_from

        team_ids = [row.team_id for row in TeamMember.query.filter_by(user_id=user.id).all()]
        if not team_ids and not getattr(user, 'is_admin', False):
            return {'shifts': []}

        q = (
            db.session.query(DutyRosterEntry, DutyRosterDay, DutyRoster)
            .join(DutyRosterColumn, DutyRosterEntry.column_id == DutyRosterColumn.id)
            .join(DutyRosterDay, DutyRosterEntry.day_id == DutyRosterDay.id)
            .join(DutyRoster, DutyRosterDay.roster_id == DutyRoster.id)
            .filter(
                DutyRosterColumn.user_id == user.id,
                DutyRosterDay.date >= d_from,
                DutyRosterDay.date <= d_to,
            )
            .order_by(DutyRosterDay.date.asc())
        )
        if team_ids and not getattr(user, 'is_admin', False):
            q = q.filter(DutyRoster.team_id.in_(team_ids))

        shifts = []
        for entry, day, roster in q.limit(31).all():
            time_str = ''
            if entry.start_time and entry.end_time:
                time_str = f"{entry.start_time.strftime('%H:%M')} - {entry.end_time.strftime('%H:%M')}"
            shifts.append({
                'date': day.date.isoformat(),
                'team': roster.team.name if roster.team else '',
                'entry_type': entry.entry_type,
                'time': time_str,
                'label': entry.label or '',
                'published': bool(roster.is_published),
                'url': url_for('duty_roster.team_view', roster_id=roster.id),
            })
        return {'shifts': shifts}

    if tool_name == 'events_list':
        from app.models.event import Event

        q = (args.get('query') or '').strip()
        query_obj = Event.query.filter(Event.is_archived.is_(False))
        if q:
            query_obj = query_obj.filter(Event.name.ilike(f'%{q}%'))
        rows = query_obj.order_by(Event.start_date.asc(), Event.id.desc()).limit(15).all()
        return {
            'events': [
                {
                    'id': ev.id,
                    'name': ev.name,
                    'start_date': ev.start_date.isoformat() if ev.start_date else None,
                    'end_date': ev.end_date.isoformat() if ev.end_date else None,
                    'location': ev.default_location or '',
                    'url': url_for('events.view_event', event_id=ev.id),
                }
                for ev in rows
            ]
        }

    if tool_name == 'chat_list_chats':
        from app.models.chat import Chat, ChatMember
        from app.models.team import TeamMember

        if getattr(user, 'is_guest', False):
            return {'chats': []}

        member_chat_ids = [r.chat_id for r in ChatMember.query.filter_by(user_id=user.id).all()]
        team_ids = [r.team_id for r in TeamMember.query.filter_by(user_id=user.id).all()]
        chats = (
            Chat.query.filter(
                or_(
                    Chat.is_main_chat.is_(True),
                    Chat.id.in_(member_chat_ids) if member_chat_ids else False,
                    Chat.team_id.in_(team_ids) if team_ids else False,
                )
            )
            .order_by(Chat.is_main_chat.desc(), Chat.name.asc())
            .limit(20)
            .all()
        )
        return {
            'chats': [
                {
                    'id': c.id,
                    'name': c.name,
                    'is_main_chat': bool(c.is_main_chat),
                    'is_team_chat': bool(c.is_team_chat),
                }
                for c in chats
            ]
        }

    if tool_name == 'module_search_items':
        mod = (args.get('module') or '').strip().lower()
        q = (args.get('query') or '').strip()
        mod_key = f'module_{mod}'
        if not q or not (config.get('allowed_scopes') or {}).get(mod, False):
            return {'items': []}
        if not is_module_enabled(mod_key) or not has_module_access(user, mod_key):
            return {'error': 'Module not accessible'}
        from app.utils.module_visibility import accessible_query

        items: list[dict[str, Any]] = []
        if mod == 'wiki':
            from app.models.wiki import WikiPage
            rows = accessible_query(user, WikiPage, 'wiki').filter(WikiPage.title.ilike(f'%{q}%')).limit(6).all()
            items = [{'id': r.id, 'title': r.title, 'url': url_for('wiki.index')} for r in rows]
        elif mod == 'contacts':
            from app.models.contact import Contact
            rows = accessible_query(user, Contact, 'contacts').filter(
                or_(Contact.name.ilike(f'%{q}%'), Contact.email.ilike(f'%{q}%'))
            ).limit(6).all()
            items = [{'id': r.id, 'name': r.name, 'url': url_for('contacts.index')} for r in rows]
        elif mod == 'events':
            from app.models.event import Event
            rows = Event.query.filter(Event.is_archived.is_(False), Event.name.ilike(f'%{q}%')).limit(6).all()
            items = [{'id': r.id, 'title': r.name, 'url': url_for('events.index')} for r in rows]
        elif mod == 'inventory':
            from app.models.inventory import Product
            rows = Product.query.filter(Product.name.ilike(f'%{q}%')).limit(6).all()
            items = [{'id': r.id, 'name': r.name, 'url': url_for('inventory.index')} for r in rows]
        elif mod == 'protocols':
            from app.models.protocol import Protocol
            rows = accessible_query(user, Protocol, 'protocols').filter(Protocol.title.ilike(f'%{q}%')).limit(6).all()
            items = [{'id': r.id, 'title': r.title, 'url': url_for('protocols.index')} for r in rows]
        elif mod == 'manuals':
            from app.models.manual import Manual
            rows = accessible_query(user, Manual, 'manuals').filter(Manual.title.ilike(f'%{q}%')).limit(6).all()
            items = [{'id': r.id, 'title': r.title, 'url': url_for('manuals.index')} for r in rows]
        elif mod == 'shortlinks':
            from app.models.shortlink import ShortLink
            rows = accessible_query(user, ShortLink, 'shortlinks').filter(
                or_(ShortLink.slug.ilike(f'%{q}%'), ShortLink.target_url.ilike(f'%{q}%'))
            ).limit(6).all()
            items = [{'id': r.id, 'slug': r.slug, 'url': url_for('shortlinks.index')} for r in rows]
        return {'module': mod, 'items': items}

    if tool_name == 'portal_search':
        q = (args.get('query') or '').strip()
        results: dict[str, Any] = {}
        if is_tool_allowed(user, 'kanban_search_cards', config):
            results['kanban'] = _exec_read_tool(user, 'kanban_search_cards', {'query': q}, config).get('cards', [])[:4]
        if is_tool_allowed(user, 'calendar_search_events', config):
            results['calendar'] = _exec_read_tool(user, 'calendar_search_events', {'query': q}, config).get('events', [])[:4]
        if is_tool_allowed(user, 'files_search', config):
            results['files'] = _exec_read_tool(user, 'files_search', {'query': q}, config).get('files', [])[:4]
        for mod in ('wiki', 'contacts', 'events', 'inventory', 'protocols', 'manuals', 'shortlinks'):
            if (config.get('allowed_scopes') or {}).get(mod, False) and is_module_enabled(f'module_{mod}') and has_module_access(user, f'module_{mod}'):
                found = _exec_read_tool(user, 'module_search_items', {'module': mod, 'query': q}, config).get('items', [])
                if found:
                    results[mod] = found[:4]
        return results

    if tool_name in BOOKING_TOOL_META:
        return exec_booking_read_tool(tool_name, args)

    if tool_name in EMAIL_TOOL_META:
        return exec_email_read_tool(user, tool_name, args)

    return {'error': 'Unknown read tool'}


def _stage_write_tool(
    user,
    tool_name: str,
    args: dict[str, Any],
    config: dict[str, Any],
    page_url: str = '',
    browser_log: str = '',
) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
    """Validate and stage a mutating tool as a signed PendingAction (never writes to DB)."""
    if tool_name == 'kanban_create_board':
        from app.utils.kanban_access import visibility_allowed

        if not visibility_allowed('private', user):
            return {'error': 'Private boards are not permitted for this user'}, None
        title = (args.get('title') or '').strip()[:200]
        if not title:
            return {'error': 'Title is required'}, None
        raw_lists = [str(x).strip()[:200] for x in (args.get('lists') or []) if str(x).strip()][:15]
        raw_cards = []
        for c in (args.get('cards') or [])[:30]:
            if isinstance(c, dict) and str(c.get('title') or '').strip():
                raw_cards.append({
                    'list': str(c.get('list') or '').strip()[:200],
                    'title': str(c.get('title')).strip()[:200],
                    'description': str(c.get('description') or '').strip()[:2000],
                })
        clean_args = {
            'title': title,
            'description': (args.get('description') or '').strip()[:1000],
            'lists': raw_lists,
            'cards': raw_cards,
        }
        detail = f"„{title}“"
        if raw_lists or raw_cards:
            detail += f" (+{len(raw_lists)} Listen, +{len(raw_cards)} Karten)"
        pending = {
            'token': sign_pending_action(user.id, tool_name, clean_args),
            'module': translate('ai_assistant.modules.kanban'),
            'action_chain': f"{translate('ai_assistant.modules.kanban')} → {translate('ai_assistant.actions.create_board')} → {detail}",
            'risk_level': 'normal',
            'risk_text': '',
        }
        return {'status': 'pending_confirmation', 'action_chain': pending['action_chain']}, pending

    if tool_name == 'kanban_create_list':
        from app.models.kanban import KanbanBoard
        from app.utils.kanban_access import can_edit_board

        board_id = args.get('board_id')
        title = (args.get('title') or '').strip()[:200]
        board = db.session.get(KanbanBoard, int(board_id)) if board_id else None
        if not board or not can_edit_board(user, board):
            return {'error': 'Board not found or no edit permission'}, None
        if not title:
            return {'error': 'Title is required'}, None
        clean_args = {'board_id': board.id, 'title': title}
        pending = {
            'token': sign_pending_action(user.id, tool_name, clean_args),
            'module': translate('ai_assistant.modules.kanban'),
            'action_chain': f"{translate('ai_assistant.modules.kanban')} → {translate('ai_assistant.actions.create_list')} → „{title}“ ({board.title})",
            'risk_level': 'normal',
            'risk_text': '',
        }
        return {'status': 'pending_confirmation', 'action_chain': pending['action_chain']}, pending

    if tool_name == 'kanban_create_card':
        from app.models.kanban import KanbanList
        from app.utils.kanban_access import can_edit_board

        list_id = args.get('list_id')
        title = (args.get('title') or '').strip()[:200]
        lst = db.session.get(KanbanList, int(list_id)) if list_id else None
        if not lst or not lst.board or not can_edit_board(user, lst.board):
            return {'error': 'List not found or no edit permission'}, None
        if not title:
            return {'error': 'Title is required'}, None
        clean_args = {
            'list_id': lst.id,
            'title': title,
            'description': (args.get('description') or '').strip()[:2000],
        }
        pending = {
            'token': sign_pending_action(user.id, tool_name, clean_args),
            'module': translate('ai_assistant.modules.kanban'),
            'action_chain': f"{translate('ai_assistant.modules.kanban')} → {translate('ai_assistant.actions.create_card')} → „{title}“ ({lst.title})",
            'risk_level': 'normal',
            'risk_text': '',
        }
        return {'status': 'pending_confirmation', 'action_chain': pending['action_chain']}, pending

    if tool_name == 'calendar_create_event':
        title = (args.get('title') or '').strip()[:200]
        start_iso = (args.get('start_iso') or '').strip()
        if not title or not start_iso:
            return {'error': 'title and start_iso are required'}, None
        try:
            start_dt = datetime.fromisoformat(start_iso)
        except ValueError:
            return {'error': 'Invalid start_iso format (expected YYYY-MM-DDTHH:MM)'}, None

        from app.utils.multi_calendars import list_writable_calendars

        cals = list_writable_calendars(user)
        cal_id = args.get('calendar_id')
        if cal_id is not None:
            try:
                cal_id_int = int(cal_id)
            except (TypeError, ValueError):
                return {'error': 'Invalid calendar_id'}, None
            target_cal = next((c for c in cals if c.id == cal_id_int), None)
            if not target_cal:
                return {'error': 'Calendar not found or not writable'}, None
        else:
            target_cal = cals[0] if cals else None
        if not target_cal:
            return {'error': 'No writable calendar available'}, None

        clean_args = {
            'calendar_id': target_cal.id,
            'title': title,
            'start_iso': start_dt.isoformat(timespec='minutes'),
            'end_iso': (args.get('end_iso') or '').strip(),
            'location': (args.get('location') or '').strip()[:255],
            'description': (args.get('description') or '').strip()[:2000],
        }
        pending = {
            'token': sign_pending_action(user.id, tool_name, clean_args),
            'module': translate('ai_assistant.modules.calendar'),
            'action_chain': f"{translate('ai_assistant.modules.calendar')} → {translate('ai_assistant.actions.create_event')} → „{title}“ ({clean_args['start_iso']})",
            'risk_level': 'normal',
            'risk_text': '',
        }
        return {'status': 'pending_confirmation', 'action_chain': pending['action_chain']}, pending

    if tool_name == 'files_create_text_file':
        from app.models.file import File, Folder
        from app.utils.private_files import (
            can_edit_folder,
            is_private_folders_enabled,
            is_user_folder_restricted,
        )
        from app.utils.user_content_access import user_may_access_private

        if getattr(user, 'is_guest', False):
            return {'error': 'Guests cannot create files'}, None

        raw_name = (args.get('filename') or '').strip()
        safe_name = secure_filename(raw_name) or 'note.txt'
        if '.' not in safe_name:
            safe_name += '.txt'
        folder_id = args.get('folder_id')
        if folder_id is not None:
            try:
                folder_id_int = int(folder_id)
            except (TypeError, ValueError):
                return {'error': 'Invalid folder_id'}, None
            folder_obj = db.session.get(Folder, folder_id_int)
            if not folder_obj or not can_edit_folder(folder_obj, user):
                return {'error': 'Folder not found or no write permission'}, None
            target_folder_id = folder_obj.id
        else:
            if is_user_folder_restricted(user) or not is_private_folders_enabled() or not user_may_access_private(user):
                return {'error': 'Folder is required or private files are not permitted'}, None
            target_folder_id = None

        exists = File.query.filter_by(
            name=safe_name,
            folder_id=target_folder_id,
            deleted_at=None,
            is_current=True,
        ).first()
        risk_level = 'warning' if exists else 'normal'
        risk_text = translate('ai_assistant.risk.file_exists') if exists else ''
        clean_args = {
            'filename': safe_name,
            'content': str(args.get('content') or '')[:50000],
            'folder_id': target_folder_id,
        }
        pending = {
            'token': sign_pending_action(user.id, tool_name, clean_args),
            'module': translate('ai_assistant.modules.files'),
            'action_chain': f"{translate('ai_assistant.modules.files')} → {translate('ai_assistant.actions.create_file')} → „{safe_name}“",
            'risk_level': risk_level,
            'risk_text': risk_text,
        }
        return {'status': 'pending_confirmation', 'action_chain': pending['action_chain']}, pending

    if tool_name == 'todo_create':
        from app.utils.user_content_access import user_may_access_private

        if getattr(user, 'is_guest', False) or not user_may_access_private(user):
            return {'error': 'Private To-Dos are not permitted for this user'}, None
        title = (args.get('title') or '').strip()[:500]
        if not title:
            return {'error': 'Title is required'}, None
        clean_args = {'title': title, 'due_date': (args.get('due_date') or '').strip()}
        pending = {
            'token': sign_pending_action(user.id, tool_name, clean_args),
            'module': translate('ai_assistant.modules.todos'),
            'action_chain': f"{translate('ai_assistant.modules.todos')} → {translate('ai_assistant.actions.create_todo')} → „{title}“",
            'risk_level': 'normal',
            'risk_text': '',
        }
        return {'status': 'pending_confirmation', 'action_chain': pending['action_chain']}, pending

    if tool_name == 'chat_send_message':
        from app.models.chat import Chat, ChatMember
        from app.models.team import TeamMember

        if getattr(user, 'is_guest', False):
            return {'error': 'Guests cannot send chat messages'}, None

        chat_id = args.get('chat_id')
        msg_text = (args.get('message') or '').strip()[:4000]
        chat = db.session.get(Chat, int(chat_id)) if chat_id else None
        if not chat:
            return {'error': 'Chat not found'}, None
        is_member = bool(ChatMember.query.filter_by(chat_id=chat.id, user_id=user.id).first())
        is_team = bool(chat.team_id and TeamMember.query.filter_by(team_id=chat.team_id, user_id=user.id).first())
        if not (chat.is_main_chat or is_member or is_team):
            return {'error': 'No access to this chat'}, None
        if not msg_text:
            return {'error': 'Message is required'}, None

        clean_args = {'chat_id': chat.id, 'message': msg_text}
        preview = msg_text[:60] + ('…' if len(msg_text) > 60 else '')
        pending = {
            'token': sign_pending_action(user.id, tool_name, clean_args),
            'module': translate('settings.admin.admin_modules.module_chat'),
            'action_chain': f"{translate('settings.admin.admin_modules.module_chat')} → {translate('ai_assistant.actions.send_chat')} → „{preview}“ ({chat.name})",
            'risk_level': 'warning' if chat.is_main_chat else 'normal',
            'risk_text': translate('ai_assistant.risk.main_chat_send', chat=chat.name) if chat.is_main_chat else '',
        }
        return {'status': 'pending_confirmation', 'action_chain': pending['action_chain']}, pending

    if tool_name == 'submit_problem_report':
        recipient = (config.get('feedback_email') or '').strip()
        if not recipient:
            return {'error': 'No feedback email configured'}, None
        title = (args.get('title') or '').strip()[:200]
        description = (args.get('description') or '').strip()[:4000]
        if not title or not description:
            return {'error': 'title and description are required'}, None
        clean_args = {
            'title': title,
            'module': (args.get('module') or '').strip()[:100],
            'description': description,
            'steps_to_reproduce': (args.get('steps_to_reproduce') or '').strip()[:2000],
            'page_url': (page_url or '')[:300],
            'browser_log': (browser_log or '')[:3000],
        }
        pending = {
            'token': sign_pending_action(user.id, tool_name, clean_args),
            'module': translate('ai_assistant.modules.feedback'),
            'action_chain': f"{translate('ai_assistant.modules.feedback')} → {translate('ai_assistant.actions.send_report')} → „{title}“",
            'risk_level': 'warning',
            'risk_text': translate('ai_assistant.risk.send_email', email=recipient),
        }
        return {'status': 'pending_confirmation', 'action_chain': pending['action_chain']}, pending

    if tool_name in BOOKING_TOOL_META:
        return stage_booking_write_tool(user, tool_name, args)

    if tool_name in EMAIL_TOOL_META:
        return stage_email_confirmed_tool(user, tool_name, args)

    return {'error': 'Unknown write tool'}, None


def dispatch_tool_call(
    user,
    tool_name: str,
    args: dict[str, Any],
    config: dict[str, Any],
    page_url: str = '',
    browser_log: str = '',
) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
    """Execute read tools immediately or stage write/confirmed-read tools for confirmation."""
    if not is_tool_allowed(user, tool_name, config):
        return {'error': 'Action not permitted by admin settings or user permissions'}, None
    _, _, is_write = _TOOL_META[tool_name]
    if is_write or tool_name in EMAIL_CONFIRM_READ_TOOLS:
        return _stage_write_tool(user, tool_name, args, config, page_url=page_url, browser_log=browser_log)
    return _exec_read_tool(user, tool_name, args, config), None


def execute_pending_action(token: str, user, config: dict[str, Any]) -> dict[str, Any]:
    """Verify signed token and permissions, then execute the confirmed action."""
    try:
        payload = verify_pending_action(token, user.id)
    except SignatureExpired:
        return {'ok': False, 'error': translate('ai_assistant.errors.action_expired')}
    except BadSignature:
        return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}

    tool_name = payload.get('tool', '')
    args = payload.get('args') or {}
    if not is_tool_allowed(user, tool_name, config):
        return {'ok': False, 'error': translate('ai_assistant.errors.action_forbidden')}

    jti = payload.get('jti', '')

    try:
        return _dispatch_confirmed_action(tool_name, args, user, config, jti)
    except BadSignature:
        return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}


def _dispatch_confirmed_action(
    tool_name: str,
    args: dict[str, Any],
    user,
    config: dict[str, Any],
    jti: str,
) -> dict[str, Any]:
    if tool_name in BOOKING_TOOL_META:
        return execute_booking_pending_action(tool_name, args, user, jti)

    if tool_name in EMAIL_TOOL_META:
        return execute_email_pending_action(tool_name, args, user, jti)

    if tool_name == 'kanban_create_board':
        from app.models.kanban import (
            KanbanBoard,
            KanbanBoardMember,
            KanbanCard,
            KanbanLabel,
            KanbanList,
            _generate_board_public_id,
        )
        from app.utils.kanban_access import visibility_allowed

        if not visibility_allowed('private', user):
            return {'ok': False, 'error': translate('ai_assistant.errors.action_forbidden')}

        _consume_action_jti(jti)

        board = KanbanBoard(
            title=args['title'],
            description=args.get('description') or None,
            visibility='private',
            background='teal',
            public_id=_generate_board_public_id(),
            created_by=user.id,
        )
        db.session.add(board)
        db.session.flush()
        db.session.add(KanbanBoardMember(board_id=board.id, user_id=user.id, role='owner'))
        for idx, (label_name, label_color) in enumerate([
            ('Wichtig', '#ef4444'),
            ('In Arbeit', '#3b82f6'),
            ('Fertig', '#22c55e'),
        ]):
            db.session.add(KanbanLabel(board_id=board.id, name=label_name, color=label_color, position=idx))
        list_titles = args.get('lists') or ['To Do', 'In Arbeit', 'Erledigt']
        list_map: dict[str, KanbanList] = {}
        for idx, list_title in enumerate(list_titles):
            lst_obj = KanbanList(board_id=board.id, title=list_title, position=idx)
            db.session.add(lst_obj)
            db.session.flush()
            list_map[list_title.lower()] = lst_obj
        first_list = next(iter(list_map.values()), None)
        for c_idx, card_data in enumerate(args.get('cards') or []):
            target_key = (card_data.get('list') or '').lower()
            target_list = list_map.get(target_key) or first_list
            if target_list:
                db.session.add(KanbanCard(
                    list_id=target_list.id,
                    title=card_data['title'],
                    description=card_data.get('description') or None,
                    created_by=user.id,
                    position=c_idx,
                ))
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.board_created', title=board.title),
            'url': url_for('kanban.board', board_id=board.public_id or board.id),
        }

    if tool_name == 'kanban_create_list':
        from app.models.kanban import KanbanBoard, KanbanList
        from app.utils.kanban_access import can_edit_board

        board = db.session.get(KanbanBoard, args.get('board_id'))
        if not board or not can_edit_board(user, board):
            return {'ok': False, 'error': translate('ai_assistant.errors.action_forbidden')}
        _consume_action_jti(jti)
        max_pos = max((l.position for l in board.lists), default=-1)
        lst = KanbanList(board_id=board.id, title=args['title'], position=max_pos + 1)
        db.session.add(lst)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.list_created', title=lst.title),
            'url': url_for('kanban.board', board_id=board.public_id or board.id),
        }

    if tool_name == 'kanban_create_card':
        from app.models.kanban import KanbanCard, KanbanList
        from app.utils.kanban_access import can_edit_board

        lst = db.session.get(KanbanList, args.get('list_id'))
        if not lst or not lst.board or not can_edit_board(user, lst.board):
            return {'ok': False, 'error': translate('ai_assistant.errors.action_forbidden')}
        _consume_action_jti(jti)
        max_pos = max((c.position for c in lst.cards), default=-1)
        card = KanbanCard(
            list_id=lst.id,
            title=args['title'],
            description=args.get('description') or None,
            created_by=user.id,
            position=max_pos + 1,
        )
        db.session.add(card)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.card_created', title=card.title),
            'url': url_for('kanban.board', board_id=lst.board.public_id or lst.board_id),
        }

    if tool_name == 'calendar_create_event':
        from app.models.calendar import Calendar, CalendarEvent
        from app.utils.multi_calendars import can_create_in_calendar

        cal = db.session.get(Calendar, args.get('calendar_id'))
        if not cal or not can_create_in_calendar(user, cal):
            return {'ok': False, 'error': translate('ai_assistant.errors.action_forbidden')}
        _consume_action_jti(jti)
        start_dt = datetime.fromisoformat(args['start_iso'])
        end_raw = (args.get('end_iso') or '').strip()
        end_dt = datetime.fromisoformat(end_raw) if end_raw else (start_dt + timedelta(hours=1))
        event = CalendarEvent(
            title=args['title'],
            description=args.get('description') or None,
            start_time=start_dt,
            end_time=end_dt,
            location=args.get('location') or None,
            event_color=cal.color or '#0d6efd',
            created_by=user.id,
            calendar_id=cal.id,
        )
        db.session.add(event)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.event_created', title=event.title),
            'url': url_for('calendar.index'),
        }

    if tool_name == 'files_create_text_file':
        from app.models.file import File, Folder
        from app.utils.private_files import (
            can_edit_folder,
            is_private_folders_enabled,
            is_user_folder_restricted,
        )
        from app.utils.user_content_access import user_may_access_private

        if getattr(user, 'is_guest', False):
            return {'ok': False, 'error': translate('ai_assistant.errors.action_forbidden')}

        folder_id = args.get('folder_id')
        space = 'private'
        team_id = None
        if folder_id:
            folder_obj = db.session.get(Folder, folder_id)
            if not folder_obj or not can_edit_folder(folder_obj, user):
                return {'ok': False, 'error': translate('ai_assistant.errors.action_forbidden')}
            space = folder_obj.space
            team_id = folder_obj.team_id
        else:
            if is_user_folder_restricted(user) or not is_private_folders_enabled() or not user_may_access_private(user):
                return {'ok': False, 'error': translate('ai_assistant.errors.action_forbidden')}

        _consume_action_jti(jti)
        upload_root = current_app.config.get('UPLOAD_FOLDER') or os.path.join(current_app.instance_path, 'uploads')
        os.makedirs(upload_root, exist_ok=True)
        disk_name = f"{secrets.token_hex(8)}_{args['filename']}"
        disk_path = os.path.join(upload_root, disk_name)
        content_bytes = (args.get('content') or '').encode('utf-8')
        with open(disk_path, 'wb') as fh:
            fh.write(content_bytes)

        file_obj = File(
            name=args['filename'],
            original_name=args['filename'],
            folder_id=folder_id,
            uploaded_by=user.id,
            file_path=disk_path,
            file_size=len(content_bytes),
            mime_type='text/markdown' if args['filename'].endswith('.md') else 'text/plain',
            space=space,
            team_id=team_id,
        )
        db.session.add(file_obj)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.file_created', name=file_obj.name),
            'url': url_for('files.view_file', file_id=file_obj.id),
        }

    if tool_name == 'todo_create':
        from app.models.todo import TodoItem
        from app.utils.user_content_access import user_may_access_private

        if getattr(user, 'is_guest', False) or not user_may_access_private(user):
            return {'ok': False, 'error': translate('ai_assistant.errors.action_forbidden')}

        _consume_action_jti(jti)

        due_raw = (args.get('due_date') or '').strip()
        due_val = None
        if due_raw:
            try:
                due_val = datetime.strptime(due_raw[:10], '%Y-%m-%d').date()
            except ValueError:
                due_val = None
        item = TodoItem(
            title=args['title'],
            visibility='private',
            created_by_id=user.id,
            assignee_id=user.id,
            due_date=due_val,
        )
        db.session.add(item)
        db.session.commit()
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.todo_created', title=item.title),
            'url': url_for('todos.index'),
        }

    if tool_name == 'chat_send_message':
        from app.models.chat import Chat, ChatMember
        from app.models.team import TeamMember
        from app.utils.chat_service import persist_outgoing_message

        if getattr(user, 'is_guest', False):
            return {'ok': False, 'error': translate('ai_assistant.errors.action_forbidden')}

        chat = db.session.get(Chat, args.get('chat_id'))
        if not chat:
            return {'ok': False, 'error': translate('ai_assistant.errors.action_forbidden')}
        is_member = bool(ChatMember.query.filter_by(chat_id=chat.id, user_id=user.id).first())
        is_team = bool(chat.team_id and TeamMember.query.filter_by(team_id=chat.team_id, user_id=user.id).first())
        if not (chat.is_main_chat or is_member or is_team):
            return {'ok': False, 'error': translate('ai_assistant.errors.action_forbidden')}
        _consume_action_jti(jti)
        persist_outgoing_message(
            chat=chat,
            sender_id=user.id,
            content=args['message'],
            message_type='text',
            media_url=None,
            metadata=None,
        )
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.chat_sent', chat=chat.name),
            'url': url_for('chat.view_chat', chat_id=chat.id),
        }

    if tool_name == 'submit_problem_report':
        from app.utils.email_sender import render_and_send_portal_email

        recipient = (config.get('feedback_email') or '').strip()
        if not recipient:
            return {'ok': False, 'error': translate('ai_assistant.errors.no_feedback_email')}
        _consume_action_jti(jti)
        db.session.commit()
        reporter = f"{getattr(user, 'full_name', '') or getattr(user, 'email', '')} ({getattr(user, 'email', '')})"
        body_lines = [
            f"Problem-Report von: {reporter}",
            f"Modul: {args.get('module') or '-'}",
            f"Seite: {args.get('page_url') or '-'}",
            "",
            f"Beschreibung:\n{args.get('description', '')}",
        ]
        if args.get('steps_to_reproduce'):
            body_lines.append(f"\nSchritte zur Reproduktion:\n{args['steps_to_reproduce']}")
        if args.get('browser_log'):
            body_lines.append(f"\nBrowser-Log:\n{args['browser_log']}")
        body_text = '\n'.join(body_lines)
        ok = render_and_send_portal_email(
            subject=f"[Problem-Report] {args.get('title', 'Fehler')}",
            recipients=[recipient],
            template_name='emails/ai_problem_report.html',
            body_text=body_text,
            report_title=args.get('title', 'Fehler'),
            reporter=reporter,
            module=args.get('module') or '-',
            page_url=args.get('page_url') or '-',
            description=args.get('description', ''),
            steps_to_reproduce=args.get('steps_to_reproduce') or '',
            browser_log=args.get('browser_log') or '',
        )
        if not ok:
            return {'ok': False, 'error': translate('ai_assistant.errors.report_send_failed')}
        return {
            'ok': True,
            'message': translate('ai_assistant.executed.report_sent', email=recipient),
            'url': '',
        }

    return {'ok': False, 'error': translate('ai_assistant.errors.action_invalid')}
