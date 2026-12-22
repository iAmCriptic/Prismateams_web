"""Resolve portal-internal URLs into module metadata, titles, and icons."""
from __future__ import annotations

import os
import re
from urllib.parse import parse_qs, unquote, urlparse

from flask import current_app, has_request_context, request


_MODULE_PREFIXES: dict[str, tuple[str, str, str]] = {
    'kanban': ('kanban', 'Boards', 'bi-kanban'),
    'files': ('files', 'Dateien', 'bi-folder'),
    'wiki': ('wiki', 'Wiki', 'bi-journal-text'),
    'calendar': ('calendar', 'Kalender', 'bi-calendar-event'),
    'events': ('events', 'Veranstaltungen', 'bi-calendar2-week'),
    'chat': ('chats', 'Chats', 'bi-chat-dots'),
    'email': ('email', 'E-Mails', 'bi-envelope'),
    'contacts': ('contacts', 'Kontakte', 'bi-person-lines-fill'),
    'credentials': ('credentials', 'Zugangsdaten', 'bi-key'),
    'manuals': ('manuals', 'Handbücher', 'bi-book'),
    'inventory': ('inventory', 'Inventar', 'bi-box-seam'),
    'booking': ('booking', 'Raumbuchung', 'bi-calendar-check'),
    'booking-personal': ('booking_personal', 'Booking', 'bi-calendar-check'),
    'protocols': ('protocols', 'Protokollführung', 'bi-file-text'),
    'surveys': ('surveys', 'Umfragen', 'bi-clipboard-data'),
    'meetings': ('meetings', 'Meetings', 'bi-camera-video'),
    'todos': ('todos', 'ToDos', 'bi-check2-square'),
    'shortlinks': ('shortlinks', 'Kurzlinks', 'bi-link-45deg'),
    'canvas': ('canvas', 'Canvas', 'bi-easel'),
    'excalidraw': ('excalidraw', 'Excalidraw', 'bi-vector-pen'),
    'assessment': ('assessment', 'Bewertung', 'bi-speedometer2'),
    'duty-roster': ('duty_roster', 'Dienstplan', 'bi-calendar3'),
    'helpers': ('helpers', 'Helferverwaltung', 'bi-people'),
    'keys': ('keys', 'Schlüssel', 'bi-key'),
    'settings': ('settings', 'Einstellungen', 'bi-gear'),
    'dashboard': ('dashboard', 'Dashboard', 'bi-house'),
}


def _known_portal_hosts() -> tuple[set[str], set[str]]:
    """Return (netlocs, hostnames) belonging to this portal instance."""
    netlocs: set[str] = set()
    hostnames: set[str] = set()

    def _add_host(raw: str | None) -> None:
        val = (raw or '').strip().lower()
        if not val:
            return
        netlocs.add(val)
        hostnames.add(val.split(':', 1)[0])

    if has_request_context():
        _add_host(request.host)

    try:
        public_base = (current_app.config.get('PUBLIC_BASE_URL') or '').strip()
        if public_base:
            parsed_pub = urlparse(public_base)
            _add_host(parsed_pub.netloc)
            if parsed_pub.hostname:
                hostnames.add(parsed_pub.hostname.lower())
        server_name = (current_app.config.get('SERVER_NAME') or '').strip()
        if server_name:
            _add_host(server_name)
    except RuntimeError:
        pass

    return netlocs, hostnames


def is_portal_url(raw_url: str | None) -> bool:
    """Return True if *raw_url* points to this portal instance."""
    raw = (raw_url or '').strip()
    if not raw:
        return False
    if raw.startswith('/') and not raw.startswith('//'):
        return True
    try:
        parsed = urlparse(raw)
    except Exception:
        return False
    if parsed.scheme.lower() not in ('http', 'https') or not parsed.netloc:
        return False
    netlocs, hostnames = _known_portal_hosts()
    netloc = parsed.netloc.lower()
    hostname = (parsed.hostname or '').lower()
    return netloc in netlocs or (bool(hostname) and hostname in hostnames)


def _mod_label(nav_key: str, fallback: str) -> str:
    try:
        from app.utils.i18n import translate
        full_key = f'layout.nav.{nav_key}'
        val = translate(full_key)
        if val and val != full_key:
            return val
    except Exception:
        pass
    return fallback


def _type_label(key: str, fallback: str) -> str:
    try:
        from app.utils.i18n import translate
        full_key = f'portal_links.{key}'
        val = translate(full_key)
        if val and val != full_key:
            return val
    except Exception:
        pass
    return fallback


def _result(
    *,
    access: bool,
    module: str,
    module_label: str,
    icon: str,
    title: str = '',
    subtitle: str = '',
    description: str = '',
    url: str = '',
    error: str | None = None,
) -> dict:
    return {
        'is_portal_link': True,
        'access': access,
        'error': error,
        'module': module,
        'module_label': module_label,
        'title': title,
        'subtitle': subtitle or module_label,
        'description': description,
        'icon': icon,
        'url': url,
    }


def _resolve_kanban(path: str, query: dict, internal_url: str, user) -> dict | None:
    label = _mod_label('kanban', 'Boards')
    m_board = re.match(r'^/kanban/board/([^/]+)(?:/|$)', path)
    if m_board:
        board_ref = unquote(m_board.group(1))
        if not user or not getattr(user, 'is_authenticated', False):
            return _result(access=False, module='kanban', module_label=label, icon='bi-kanban', url=internal_url, error='forbidden')
        from app import db
        from app.models.kanban import KanbanBoard, KanbanCard, KanbanList
        from app.utils.access_control import has_module_access
        from app.utils.kanban_access import can_manage_board, can_view_board, is_kanban_module_enabled

        if not is_kanban_module_enabled() or not has_module_access(user, 'module_kanban'):
            return _result(access=False, module='kanban', module_label=label, icon='bi-kanban', url=internal_url, error='forbidden')

        board = KanbanBoard.query.filter_by(public_id=board_ref).first()
        if not board and board_ref.isdigit():
            board = db.session.get(KanbanBoard, int(board_ref))
        if not board:
            return _result(access=False, module='kanban', module_label=label, icon='bi-kanban', url=internal_url, error='not_found')

        if board.closed_at:
            allowed = can_manage_board(user, board)
        else:
            allowed = can_view_board(user, board)
        if not allowed:
            return _result(access=False, module='kanban', module_label=label, icon='bi-kanban', url=internal_url, error='forbidden')

        card_id_str = (query.get('card') or [''])[0].strip()
        if card_id_str.isdigit():
            card = (
                KanbanCard.query
                .join(KanbanList, KanbanCard.list_id == KanbanList.id)
                .filter(
                    KanbanCard.id == int(card_id_str),
                    KanbanList.board_id == board.id,
                    KanbanCard.archived_at.is_(None),
                )
                .first()
            )
            if card:
                card_type = _type_label('kanban_card', 'Kanban-Karte')
                return _result(
                    access=True,
                    module='kanban',
                    module_label=label,
                    icon='bi-kanban',
                    title=card.title,
                    subtitle=f'{card_type} · {board.title}',
                    description=board.title,
                    url=internal_url,
                )

        board_type = _type_label('kanban_board', 'Kanban-Board')
        return _result(
            access=True,
            module='kanban',
            module_label=label,
            icon='bi-kanban',
            title=board.title,
            subtitle=board_type,
            description=board_type,
            url=internal_url,
        )

    m_share = re.match(r'^/kanban/share/([^/]+)(?:/|$)', path)
    if m_share:
        token = unquote(m_share.group(1))
        from app import db
        from app.models.kanban import KanbanBoard
        from app.utils.public_share import get_share_by_token, share_is_expired

        share = get_share_by_token(token)
        if not share or share.resource_type != 'kanban_board' or share_is_expired(share):
            return _result(access=False, module='kanban', module_label=label, icon='bi-kanban', url=internal_url, error='not_found')
        if share.password_hash:
            return _result(access=False, module='kanban', module_label=label, icon='bi-kanban', url=internal_url, error='forbidden')
        board = db.session.get(KanbanBoard, int(share.resource_id)) if str(share.resource_id).isdigit() else None
        if not board or board.closed_at:
            return _result(access=False, module='kanban', module_label=label, icon='bi-kanban', url=internal_url, error='not_found')
        board_type = _type_label('kanban_board', 'Kanban-Board')
        return _result(
            access=True,
            module='kanban',
            module_label=label,
            icon='bi-kanban',
            title=board.title,
            subtitle=board_type,
            description=board_type,
            url=internal_url,
        )

    return None


def _resolve_file(path: str, internal_url: str, user) -> dict | None:
    m = re.match(r'^/files/(?:view|edit-onlyoffice|edit|download)/(\d+)(?:/|$)', path)
    if not m:
        return None
    label = _mod_label('files', 'Dateien')
    if not user or not getattr(user, 'is_authenticated', False):
        return _result(access=False, module='files', module_label=label, icon='bi-file-earmark-text', url=internal_url, error='forbidden')

    from app import db
    from app.models.file import File
    from app.utils.access_control import has_module_access
    from app.utils.private_files import can_view_file

    if not has_module_access(user, 'module_files'):
        return _result(access=False, module='files', module_label=label, icon='bi-file-earmark-text', url=internal_url, error='forbidden')

    file_obj = db.session.get(File, int(m.group(1)))
    if not file_obj or file_obj.deleted_at:
        return _result(access=False, module='files', module_label=label, icon='bi-file-earmark-text', url=internal_url, error='not_found')
    if not (getattr(user, 'is_admin', False) or can_view_file(file_obj, user)):
        return _result(access=False, module='files', module_label=label, icon='bi-file-earmark-text', url=internal_url, error='forbidden')

    display = file_obj.original_name or file_obj.name
    ext = (os.path.splitext(display)[1] or '').lower().lstrip('.')
    mime = (file_obj.mime_type or '').lower()
    if mime.startswith('image/') or ext in ('png', 'jpg', 'jpeg', 'gif', 'webp', 'svg'):
        icon = 'bi-image'
    elif mime == 'application/pdf' or ext == 'pdf':
        icon = 'bi-file-earmark-pdf'
    else:
        icon = 'bi-file-earmark-text'
    folder_name = file_obj.folder.name if file_obj.folder else ''
    subtitle = f'{label} · {folder_name}' if folder_name else label
    return _result(
        access=True,
        module='files',
        module_label=label,
        icon=icon,
        title=display,
        subtitle=subtitle,
        description=(ext.upper() if ext else label),
        url=internal_url,
    )


def _resolve_wiki(path: str, internal_url: str, user) -> dict | None:
    m = re.match(r'^/wiki/(?:view|edit|history)/([^/]+)(?:/|$)', path)
    if not m:
        return None
    label = _mod_label('wiki', 'Wiki')
    if not user or not getattr(user, 'is_authenticated', False):
        return _result(access=False, module='wiki', module_label=label, icon='bi-journal-text', url=internal_url, error='forbidden')

    from app.models.wiki import WikiPage
    from app.utils.access_control import has_module_access, is_module_enabled
    from app.utils.module_visibility import can_view_item

    if not is_module_enabled('module_wiki') or not has_module_access(user, 'module_wiki'):
        return _result(access=False, module='wiki', module_label=label, icon='bi-journal-text', url=internal_url, error='forbidden')

    page = WikiPage.query.filter_by(slug=unquote(m.group(1))).first()
    if not page:
        return _result(access=False, module='wiki', module_label=label, icon='bi-journal-text', url=internal_url, error='not_found')
    if not can_view_item(user, page, 'wiki'):
        return _result(access=False, module='wiki', module_label=label, icon='bi-journal-text', url=internal_url, error='forbidden')

    wiki_type = _type_label('wiki_page', 'Wiki-Seite')
    return _result(
        access=True,
        module='wiki',
        module_label=label,
        icon='bi-journal-text',
        title=page.title,
        subtitle=wiki_type,
        description=wiki_type,
        url=internal_url,
    )


def _resolve_other_modules(path: str, internal_url: str, user) -> dict | None:
    # Events: /events/<id>
    m_event = re.match(r'^/events/(\d+)(?:/|$)', path)
    if m_event:
        label = _mod_label('events', 'Veranstaltungen')
        if not user or not getattr(user, 'is_authenticated', False):
            return _result(access=False, module='events', module_label=label, icon='bi-calendar2-week', url=internal_url, error='forbidden')
        from app import db
        from app.models.event import Event
        from app.utils.access_control import has_module_access, is_module_enabled

        if not is_module_enabled('module_events') or not has_module_access(user, 'module_events'):
            return _result(access=False, module='events', module_label=label, icon='bi-calendar2-week', url=internal_url, error='forbidden')
        event_obj = db.session.get(Event, int(m_event.group(1)))
        if not event_obj:
            return _result(access=False, module='events', module_label=label, icon='bi-calendar2-week', url=internal_url, error='not_found')
        return _result(access=True, module='events', module_label=label, icon='bi-calendar2-week', title=event_obj.title, subtitle=label, url=internal_url)

    # Protocols: /protocols/<id>/...
    m_proto = re.match(r'^/protocols/(\d+)(?:/|$)', path)
    if m_proto:
        label = _mod_label('protocols', 'Protokollführung')
        if not user or not getattr(user, 'is_authenticated', False):
            return _result(access=False, module='protocols', module_label=label, icon='bi-file-text', url=internal_url, error='forbidden')
        from app import db
        from app.models.protocol import Protocol
        from app.utils.access_control import has_module_access, is_module_enabled
        from app.utils.module_visibility import can_view_item

        if not is_module_enabled('module_protocols') or not has_module_access(user, 'module_protocols'):
            return _result(access=False, module='protocols', module_label=label, icon='bi-file-text', url=internal_url, error='forbidden')
        proto = db.session.get(Protocol, int(m_proto.group(1)))
        if not proto:
            return _result(access=False, module='protocols', module_label=label, icon='bi-file-text', url=internal_url, error='not_found')
        if not can_view_item(user, proto, 'protocols'):
            return _result(access=False, module='protocols', module_label=label, icon='bi-file-text', url=internal_url, error='forbidden')
        return _result(access=True, module='protocols', module_label=label, icon='bi-file-text', title=proto.title, subtitle=label, url=internal_url)

    # Surveys: /surveys/<id>/...
    m_survey = re.match(r'^/surveys/(\d+)(?:/|$)', path)
    if m_survey:
        label = _mod_label('surveys', 'Umfragen')
        if not user or not getattr(user, 'is_authenticated', False):
            return _result(access=False, module='surveys', module_label=label, icon='bi-clipboard-data', url=internal_url, error='forbidden')
        from app import db
        from app.models.survey import Survey
        from app.utils.access_control import has_module_access, is_module_enabled
        from app.utils.module_visibility import can_view_item

        if not is_module_enabled('module_surveys') or not has_module_access(user, 'module_surveys'):
            return _result(access=False, module='surveys', module_label=label, icon='bi-clipboard-data', url=internal_url, error='forbidden')
        survey = db.session.get(Survey, int(m_survey.group(1)))
        if not survey:
            return _result(access=False, module='surveys', module_label=label, icon='bi-clipboard-data', url=internal_url, error='not_found')
        if not can_view_item(user, survey, 'surveys'):
            return _result(access=False, module='surveys', module_label=label, icon='bi-clipboard-data', url=internal_url, error='forbidden')
        return _result(access=True, module='surveys', module_label=label, icon='bi-clipboard-data', title=survey.title, subtitle=label, url=internal_url)

    # Canvas: /canvas/<id>/...
    m_canvas = re.match(r'^/canvas/(\d+)(?:/|$)', path)
    if m_canvas:
        label = _mod_label('canvas', 'Canvas')
        if not user or not getattr(user, 'is_authenticated', False):
            return _result(access=False, module='canvas', module_label=label, icon='bi-easel', url=internal_url, error='forbidden')
        from app import db
        from app.models.canvas import CanvasDocument
        from app.utils.access_control import has_module_access, is_module_enabled
        from app.utils.module_visibility import can_view_item

        if not is_module_enabled('module_canvas') or not has_module_access(user, 'module_canvas'):
            return _result(access=False, module='canvas', module_label=label, icon='bi-easel', url=internal_url, error='forbidden')
        doc = db.session.get(CanvasDocument, int(m_canvas.group(1)))
        if not doc:
            return _result(access=False, module='canvas', module_label=label, icon='bi-easel', url=internal_url, error='not_found')
        if not can_view_item(user, doc, 'canvas'):
            return _result(access=False, module='canvas', module_label=label, icon='bi-easel', url=internal_url, error='forbidden')
        return _result(access=True, module='canvas', module_label=label, icon='bi-easel', title=doc.title, subtitle=label, url=internal_url)

    # Excalidraw: /excalidraw/edit/<id>
    m_excalidraw = re.match(r'^/excalidraw/edit/(\d+)(?:/|$)', path)
    if m_excalidraw:
        label = _mod_label('excalidraw', 'Excalidraw')
        if not user or not getattr(user, 'is_authenticated', False):
            return _result(access=False, module='excalidraw', module_label=label, icon='bi-vector-pen', url=internal_url, error='forbidden')
        from app import db
        from app.models.excalidraw import ExcalidrawDrawing
        from app.utils.access_control import has_module_access, is_module_enabled
        from app.utils.module_visibility import can_view_item

        if not is_module_enabled('module_excalidraw') or not has_module_access(user, 'module_excalidraw'):
            return _result(access=False, module='excalidraw', module_label=label, icon='bi-vector-pen', url=internal_url, error='forbidden')
        drawing = db.session.get(ExcalidrawDrawing, int(m_excalidraw.group(1)))
        if not drawing:
            return _result(access=False, module='excalidraw', module_label=label, icon='bi-vector-pen', url=internal_url, error='not_found')
        if not can_view_item(user, drawing, 'excalidraw'):
            return _result(access=False, module='excalidraw', module_label=label, icon='bi-vector-pen', url=internal_url, error='forbidden')
        return _result(access=True, module='excalidraw', module_label=label, icon='bi-vector-pen', title=drawing.title, subtitle=label, url=internal_url)

    return None


def resolve_portal_link(raw_url: str | None, user=None) -> dict | None:
    """Resolve a portal-internal URL to module & resource info, or return None if external."""
    raw = (raw_url or '').strip()
    if not is_portal_url(raw):
        return None

    parsed = urlparse(raw)
    path = parsed.path or '/'
    internal_url = path + (f'?{parsed.query}' if parsed.query else '') + (f'#{parsed.fragment}' if parsed.fragment else '')
    query = parse_qs(parsed.query)

    for resolver in (
        lambda: _resolve_kanban(path, query, internal_url, user),
        lambda: _resolve_file(path, internal_url, user),
        lambda: _resolve_wiki(path, internal_url, user),
        lambda: _resolve_other_modules(path, internal_url, user),
    ):
        try:
            res = resolver()
            if res is not None:
                return res
        except Exception:
            pass

    first_seg = (path.strip('/').split('/')[0] if path.strip('/') else 'dashboard').lower()
    nav_key, fallback_label, icon = _MODULE_PREFIXES.get(first_seg, ('dashboard', 'Portal', 'bi-link-45deg'))
    label = _mod_label(nav_key, fallback_label)
    if not user or not getattr(user, 'is_authenticated', False):
        return _result(access=False, module=first_seg, module_label=label, icon=icon, url=internal_url, error='forbidden')
    return _result(access=True, module=first_seg, module_label=label, icon=icon, title=label, subtitle=label, url=internal_url)
