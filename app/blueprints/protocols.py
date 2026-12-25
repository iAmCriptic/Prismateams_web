"""Protokollführung module blueprint."""

from __future__ import annotations

from datetime import datetime, time as dt_time, timedelta
import re
import secrets

from flask import (
    Blueprint,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import cast, or_, String

from app import db, limiter
from app.models.protocol import (
    PROTOCOL_STATUS_DRAFT,
    PROTOCOL_STATUS_FINALIZED,
    PROTOCOL_STATUS_UPCOMING,
    Protocol,
    ProtocolAgendaItem,
    ProtocolFolder,
    ProtocolTemplate,
    ProtocolTemplateAgendaItem,
)
from app.utils.access_control import check_module_access
from app.utils.common import is_module_enabled, portal_now_naive
from app.utils.i18n import translate
from app.utils.list_pagination import paginate_list
from app.utils.module_visibility import (
    accessible_query,
    apply_section_filter,
    apply_visibility_from_form,
    can_edit_item,
    can_view_item,
    parse_section_args,
    visibility_form_context,
    visibility_nav_context,
)

protocols_bp = Blueprint('protocols', __name__, url_prefix='/protocols')


_SAFE_DATA_IMAGE_RE = re.compile(
    r'^data:image/(png|jpeg|jpg|gif|webp);base64,[A-Za-z0-9+/=\s]+$',
    re.IGNORECASE,
)


def _protocol_img_attr_filter(tag: str, name: str, value: str) -> bool:
    if name in ('alt', 'title', 'loading', 'class', 'id'):
        return True
    if name in ('width', 'height'):
        return bool(re.fullmatch(r'\d+(?:px|%)?', (value or '').strip()))
    if name == 'src':
        val = (value or '').strip()
        if val.startswith(('http://', 'https://', '/')):
            return True
        return bool(_SAFE_DATA_IMAGE_RE.match(val))
    return False


def _protocol_a_attr_filter(tag: str, name: str, value: str) -> bool:
    if name in ('title', 'target', 'rel', 'class', 'id'):
        return True
    if name == 'href':
        val = (value or '').strip().lower()
        return val.startswith(('http://', 'https://', 'mailto:', '/', '#'))
    return False


def sanitize_protocol_html(html: str) -> str:
    """Sanitize Protocol-Editor-HTML (Stored-XSS-Schutz inkl. sicherer Inline-Bilder)."""
    if not html:
        return ''
    try:
        import bleach

        allowed_tags = {
            'a', 'abbr', 'acronym', 'b', 'blockquote', 'br', 'code', 'dd', 'del', 'div',
            'dl', 'dt', 'em', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'i', 'img', 'kbd',
            'li', 'mark', 'ol', 'p', 'pre', 's', 'span', 'strong', 'sub', 'sup', 'table',
            'tbody', 'td', 'th', 'thead', 'tr', 'u', 'ul', 'col', 'colgroup',
        }
        allowed_attributes = {
            '*': ['class', 'id'],
            'a': _protocol_a_attr_filter,
            'img': _protocol_img_attr_filter,
            'table': ['width'],
            'col': ['width', 'span'],
            'colgroup': ['span'],
            'th': ['colspan', 'rowspan', 'width', 'align'],
            'td': ['colspan', 'rowspan', 'width', 'align'],
        }
        return bleach.clean(
            html,
            tags=allowed_tags,
            attributes=allowed_attributes,
            protocols=['http', 'https', 'mailto', 'data'],
            strip=True,
        )
    except Exception:
        from markupsafe import escape
        return str(escape(html))


def _safe_referrer_or(fallback_url: str) -> str:
    from app.factory._util import is_same_origin

    ref = request.referrer or ''
    if ref and is_same_origin(ref, request.host):
        return ref
    return fallback_url


def _denied():
    flash(translate('visibility.flash.access_denied'), 'danger')
    return redirect(url_for('protocols.index'))


def _form_kwargs(protocol=None):
    section, filter_team_id = parse_section_args('protocols', current_user)
    pre_section = section if section in ('public', 'team') else None
    ctx = visibility_form_context(
        'protocols',
        current_user,
        item=protocol,
        preselect_section=pre_section,
        preselect_team_id=filter_team_id,
    )
    ctx.update(visibility_nav_context('protocols', current_user, section, filter_team_id))
    return ctx


def _sidebar_context():
    section, filter_team_id = parse_section_args('protocols', current_user)
    ctx = visibility_nav_context('protocols', current_user, section, filter_team_id)
    folders = (
        accessible_query(current_user, ProtocolFolder, 'protocols')
        .order_by(ProtocolFolder.position.asc(), ProtocolFolder.name.asc())
        .all()
    )
    folders_by_team = {}
    public_folders = []
    for f in folders:
        if f.visibility == 'public':
            public_folders.append(f)
        elif f.team_id:
            folders_by_team.setdefault(f.team_id, []).append(f)
    ctx['protocol_folders'] = folders
    ctx['folders_by_team'] = folders_by_team
    ctx['folders_by_scope'] = {'public': public_folders, 'teams': folders_by_team}
    return ctx


def _sync_protocol_calendar_event(protocol: Protocol):
    """Create or update a CalendarEvent in the events calendar for this protocol."""
    try:
        from app.models.calendar import CalendarEvent
        from app.utils.multi_calendars import target_calendar_id_for_module_events

        if not protocol.meeting_date:
            return
        start_dt = datetime.combine(protocol.meeting_date, protocol.start_time or dt_time(9, 0))
        end_dt = (
            datetime.combine(protocol.meeting_date, protocol.end_time)
            if protocol.end_time
            else start_dt + timedelta(hours=1)
        )
        if end_dt <= start_dt:
            end_dt = start_dt + timedelta(hours=1)

        title = f'Meeting: {protocol.title}'[:200]
        cal_event = db.session.get(CalendarEvent, protocol.calendar_event_id) if protocol.calendar_event_id else None
        if cal_event is None:
            cal_id = target_calendar_id_for_module_events()
            cal_event = CalendarEvent(
                title=title,
                start_time=start_dt,
                end_time=end_dt,
                created_by=protocol.created_by,
                calendar_id=cal_id,
            )
            db.session.add(cal_event)
            db.session.flush()
            protocol.calendar_event_id = cal_event.id
        else:
            cal_event.title = title
            cal_event.start_time = start_dt
            cal_event.end_time = end_dt
    except Exception:
        # Never block protocol workflows if calendar sync is unavailable
        pass


def _get_protocol(protocol_id: int, require_edit: bool = False, allow_finalized_edit: bool = False):
    protocol = Protocol.query.get_or_404(protocol_id)
    if require_edit:
        if not can_edit_item(current_user, protocol, 'protocols'):
            return None, _denied()
        if protocol.is_finalized and not allow_finalized_edit:
            flash(translate('protocols.flash.finalized_readonly'), 'warning')
            return None, redirect(url_for('protocols.view', protocol_id=protocol.id))
    elif not can_view_item(current_user, protocol, 'protocols'):
        return None, _denied()
    return protocol, None


def _parse_date(raw: str):
    raw = (raw or '').strip()
    if not raw:
        return None
    for fmt in ('%Y-%m-%d', '%d.%m.%Y'):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def _parse_time(raw: str):
    raw = (raw or '').strip()
    if not raw:
        return None
    for fmt in ('%H:%M', '%H:%M:%S'):
        try:
            return datetime.strptime(raw, fmt).time()
        except ValueError:
            continue
    return None


def _now_defaults():
    now = portal_now_naive()
    return now.date(), now.time().replace(second=0, microsecond=0)


def _parse_search_date(raw: str):
    """Parse user search input into a date or (year, month) / year for partial match."""
    q = (raw or '').strip()
    if not q:
        return None
    for fmt in ('%d.%m.%Y', '%d.%m.%y', '%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y'):
        try:
            return ('exact', datetime.strptime(q, fmt).date())
        except ValueError:
            continue
    # DD.MM.YYYY with optional leading zeros already covered; try month.year
    m = re.fullmatch(r'(\d{1,2})\.(\d{4})', q)
    if m:
        month, year = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12:
            return ('month', year, month)
    m = re.fullmatch(r'(\d{4})-(\d{1,2})', q)
    if m:
        year, month = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12:
            return ('month', year, month)
    m = re.fullmatch(r'(\d{4})', q)
    if m:
        return ('year', int(m.group(1)))
    # DD.MM. (current/any year) — match month-day via string patterns later
    m = re.fullmatch(r'(\d{1,2})\.(\d{1,2})\.?', q)
    if m:
        day, month = int(m.group(1)), int(m.group(2))
        if 1 <= day <= 31 and 1 <= month <= 12:
            return ('day_month', day, month)
    return None


def _protocol_search_clause(search_query: str):
    from sqlalchemy import extract, func

    like = f'%{search_query}%'
    clauses = [
        Protocol.title.ilike(like),
        Protocol.participants_text.ilike(like),
        Protocol.excused_text.ilike(like),
        Protocol.absent_text.ilike(like),
        # ISO date string (e.g. 2026-09-05 / 2026-09)
        cast(Protocol.meeting_date, String).ilike(like),
    ]
    parsed = _parse_search_date(search_query)
    if parsed:
        kind = parsed[0]
        if kind == 'exact':
            clauses.append(Protocol.meeting_date == parsed[1])
        elif kind == 'month':
            year, month = parsed[1], parsed[2]
            clauses.append(
                (extract('year', Protocol.meeting_date) == year)
                & (extract('month', Protocol.meeting_date) == month)
            )
        elif kind == 'year':
            clauses.append(extract('year', Protocol.meeting_date) == parsed[1])
        elif kind == 'day_month':
            day, month = parsed[1], parsed[2]
            clauses.append(
                (extract('day', Protocol.meeting_date) == day)
                & (extract('month', Protocol.meeting_date) == month)
            )

    if re.search(r'\d', search_query) and '.' in search_query:
        dialect_name = ''
        try:
            dialect_name = db.session.get_bind().dialect.name
        except Exception:
            pass
        if dialect_name == 'sqlite':
            clauses.append(func.strftime('%d.%m.%Y', Protocol.meeting_date).ilike(like))
            clauses.append(func.strftime('%d.%m.%y', Protocol.meeting_date).ilike(like))
        elif dialect_name == 'mysql':
            clauses.append(func.date_format(Protocol.meeting_date, '%d.%m.%Y').ilike(like))

    return or_(*clauses)


def _visibility_label(protocol: Protocol) -> str:
    if protocol.visibility == 'team' and protocol.team:
        return protocol.team.name
    if protocol.visibility == 'public':
        return translate('visibility.form.public')
    if protocol.visibility == 'team':
        return translate('visibility.nav.team')
    return protocol.visibility or '—'


def _apply_meta_from_form(protocol: Protocol):
    title = (request.form.get('title') or '').strip()
    if title:
        protocol.title = title[:255]
    meeting_date = _parse_date(request.form.get('meeting_date'))
    if meeting_date:
        protocol.meeting_date = meeting_date
    start_time = _parse_time(request.form.get('start_time'))
    if start_time:
        protocol.start_time = start_time
    protocol.participants_text = (request.form.get('participants_text') or '').strip() or None
    protocol.excused_text = (request.form.get('excused_text') or '').strip() or None
    protocol.absent_text = (request.form.get('absent_text') or '').strip() or None
    apply_visibility_from_form(protocol, 'protocols', current_user)


def _sync_agenda_items(parent_id: int, existing_items, item_cls, fk_field: str):
    """Replace agenda items on a Protocol or ProtocolTemplate from form lists titles[] / item_ids[]."""
    titles = request.form.getlist('titles')
    item_ids = request.form.getlist('item_ids')
    existing = {item.id: item for item in existing_items}
    seen = set()
    position = 0
    for idx, title in enumerate(titles):
        title = (title or '').strip()
        if not title:
            continue
        raw_id = item_ids[idx] if idx < len(item_ids) else ''
        try:
            item_id = int(raw_id) if raw_id else 0
        except (TypeError, ValueError):
            item_id = 0
        item = existing.get(item_id) if item_id else None
        if not item:
            item = item_cls(**{fk_field: parent_id})
            db.session.add(item)
        item.title = title[:500]
        item.position = position
        db.session.flush()
        seen.add(item.id)
        position += 1

    for item_id, item in existing.items():
        if item_id not in seen:
            db.session.delete(item)


def _sync_agenda_from_form(protocol: Protocol):
    """Replace agenda items from form lists titles[] / item_ids[]."""
    _sync_agenda_items(protocol.id, protocol.agenda_items, ProtocolAgendaItem, 'protocol_id')


def _sync_template_agenda_from_form(template: ProtocolTemplate):
    """Replace template agenda items from form lists titles[] / item_ids[]."""
    _sync_agenda_items(template.id, template.agenda_items, ProtocolTemplateAgendaItem, 'template_id')


def _combine_member_names(*texts: str | None) -> str:
    """Merge comma/newline-separated member strings into a deduplicated comma-separated string."""
    seen = set()
    names = []
    for raw in texts:
        for part in re.split(r'[\n,;]+', raw or ''):
            name = part.strip()
            if not name:
                continue
            key = name.lower()
            if key not in seen:
                seen.add(key)
                names.append(name)
    return ', '.join(names)


def _get_template(template_id: int, require_edit: bool = False):
    template = ProtocolTemplate.query.get_or_404(template_id)
    if require_edit:
        if not can_edit_item(current_user, template, 'protocols'):
            return None, _denied()
    elif not can_view_item(current_user, template, 'protocols'):
        return None, _denied()
    return template, None


# --- Routes ---

@protocols_bp.route('/')
@login_required
@check_module_access('module_protocols')
def index():
    if not is_module_enabled('module_protocols'):
        flash(translate('protocols.flash.module_disabled'), 'warning')
        return redirect(url_for('dashboard.index'))

    search_query = (request.args.get('q') or '').strip()
    status_filter = (request.args.get('status') or '').strip().lower()
    if status_filter not in ('', 'upcoming', 'draft', 'finalized'):
        status_filter = ''

    raw_sort = (request.args.get('sort') or 'date_desc').strip().lower()
    raw_dir = (request.args.get('dir') or '').strip().lower()
    combined_sort_map = {
        'date_desc': ('date', 'desc'),
        'date_asc': ('date', 'asc'),
        'title_asc': ('title', 'asc'),
        'title_desc': ('title', 'desc'),
        'updated_desc': ('updated', 'desc'),
        'created_desc': ('created', 'desc'),
    }
    if raw_sort in combined_sort_map:
        sort_by, sort_dir = combined_sort_map[raw_sort]
        sort_key = raw_sort
    else:
        sort_by = raw_sort if raw_sort in ('date', 'title', 'updated', 'created') else 'date'
        sort_dir = raw_dir if raw_dir in ('asc', 'desc') else 'desc'
        sort_key = f'{sort_by}_{sort_dir}'

    section, filter_team_id = parse_section_args('protocols', current_user)
    ctx = _sidebar_context()

    active_folder = None
    active_folder_id = None
    raw_folder = (request.args.get('folder_id') or '').strip()
    if raw_folder.isdigit():
        fid = int(raw_folder)
        active_folder = next((f for f in ctx['protocol_folders'] if f.id == fid), None)
        if active_folder:
            active_folder_id = active_folder.id

    from sqlalchemy.orm import selectinload
    query = accessible_query(current_user, Protocol, 'protocols').options(
        selectinload(Protocol.agenda_items)
    )
    if active_folder:
        query = query.filter(Protocol.folder_id == active_folder.id)
    elif section in ('team', 'public'):
        query = apply_section_filter(query, Protocol, section, filter_team_id)

    if status_filter:
        query = query.filter(Protocol.status == status_filter)

    if search_query:
        query = query.filter(_protocol_search_clause(search_query))

    sort_map = {
        'date': Protocol.meeting_date,
        'title': Protocol.title,
        'updated': Protocol.updated_at,
        'created': Protocol.created_at,
    }
    sort_col = sort_map[sort_by]
    order_expr = sort_col.asc() if sort_dir == 'asc' else sort_col.desc()
    if sort_by == 'date':
        query = query.order_by(order_expr, Protocol.start_time.desc() if sort_dir == 'desc' else Protocol.start_time.asc())
    else:
        query = query.order_by(order_expr, Protocol.meeting_date.desc())

    protocols, pagination = paginate_list(query)
    can_edit_map = {p.id: can_edit_item(current_user, p, 'protocols') for p in protocols}
    return render_template(
        'protocols/index.html',
        protocols=protocols,
        can_edit_map=can_edit_map,
        search_query=search_query,
        status_filter=status_filter,
        sort_by=sort_by,
        sort_dir=sort_dir,
        sort_key=sort_key,
        active_folder_id=active_folder_id,
        active_folder=active_folder,
        has_active_filter=bool(status_filter or sort_key != 'date_desc'),
        visibility_label=_visibility_label,
        list_page=pagination.page,
        list_has_more=pagination.has_next,
        **ctx,
    )


@protocols_bp.route('/folders/create', methods=['POST'])
@login_required
@check_module_access('module_protocols')
def create_folder():
    name = (request.form.get('name') or '').strip()[:120]
    scope = (request.form.get('scope') or '').strip()
    raw_team_id = (request.form.get('team_id') or '').strip()
    color = (request.form.get('color') or '#6c757d').strip()[:16]
    if not re.fullmatch(r'#[0-9a-fA-F]{3,8}', color):
        color = '#6c757d'
    if not name:
        flash(translate('protocols.folders.invalid'), 'danger')
        return redirect(_safe_referrer_or(url_for('protocols.index')))

    ctx = _sidebar_context()
    allowed_vis = set(ctx.get('allowed_visibilities') or [])
    allowed_team_ids = {t.id for t in (ctx.get('visibility_teams') or [])}

    if scope == 'public':
        if 'public' not in allowed_vis:
            return _denied()
        vis = 'public'
        team_id = None
        max_pos = db.session.query(db.func.max(ProtocolFolder.position)).filter_by(visibility='public').scalar()
    else:
        if scope.startswith('team:') and scope[5:].isdigit():
            raw_team_id = scope[5:]
        if not raw_team_id.isdigit():
            flash(translate('protocols.folders.invalid'), 'danger')
            return redirect(_safe_referrer_or(url_for('protocols.index')))
        team_id = int(raw_team_id)
        if 'team' not in allowed_vis or team_id not in allowed_team_ids:
            return _denied()
        vis = 'team'
        max_pos = db.session.query(db.func.max(ProtocolFolder.position)).filter_by(team_id=team_id).scalar()

    folder = ProtocolFolder(
        name=name,
        color=color,
        position=(max_pos + 1) if max_pos is not None else 0,
        visibility=vis,
        team_id=team_id,
        created_by=current_user.id,
    )
    db.session.add(folder)
    db.session.commit()
    flash(translate('protocols.folders.created'), 'success')
    if vis == 'public':
        return redirect(url_for('protocols.index', view='public', folder_id=folder.id))
    return redirect(url_for('protocols.index', view='team', team_id=team_id, folder_id=folder.id))


@protocols_bp.route('/folders/<int:folder_id>/update', methods=['POST'])
@login_required
@check_module_access('module_protocols')
def update_folder(folder_id):
    folder = ProtocolFolder.query.get_or_404(folder_id)
    if not can_edit_item(current_user, folder, 'protocols'):
        return _denied()
    name = (request.form.get('name') or '').strip()[:120]
    if name:
        folder.name = name
    color = (request.form.get('color') or '').strip()[:16]
    if re.fullmatch(r'#[0-9a-fA-F]{3,8}', color):
        folder.color = color
    db.session.commit()
    flash(translate('protocols.folders.updated'), 'success')
    return redirect(_safe_referrer_or(url_for('protocols.index', view='team', team_id=folder.team_id, folder_id=folder.id)))


@protocols_bp.route('/folders/<int:folder_id>/delete', methods=['POST'])
@login_required
@check_module_access('module_protocols')
def delete_folder(folder_id):
    folder = ProtocolFolder.query.get_or_404(folder_id)
    if not can_edit_item(current_user, folder, 'protocols'):
        return _denied()
    team_id = folder.team_id
    Protocol.query.filter_by(folder_id=folder.id).update({'folder_id': None})
    db.session.delete(folder)
    db.session.commit()
    flash(translate('protocols.folders.deleted'), 'success')
    return redirect(url_for('protocols.index', view='team', team_id=team_id) if team_id else url_for('protocols.index'))


@protocols_bp.route('/<int:protocol_id>/move-folder', methods=['POST'])
@login_required
@check_module_access('module_protocols')
def move_folder(protocol_id):
    protocol, denied = _get_protocol(protocol_id, require_edit=True, allow_finalized_edit=True)
    is_ajax = request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    if denied:
        return (jsonify({'ok': False, 'error': 'denied'}), 403) if is_ajax else denied

    data = request.get_json(silent=True) if request.is_json else request.form
    target = str((data or {}).get('target') or '').strip()
    raw_fid = str((data or {}).get('folder_id') or '').strip()
    scope = str((data or {}).get('scope') or '').strip()
    if target.startswith('folder:') and target[7:].isdigit():
        raw_fid = target[7:]
    elif target.startswith('scope:'):
        scope = target[6:]
        raw_fid = ''

    if raw_fid.isdigit():
        folder = ProtocolFolder.query.get_or_404(int(raw_fid))
        if not can_view_item(current_user, folder, 'protocols'):
            return (jsonify({'ok': False, 'error': 'denied'}), 403) if is_ajax else _denied()
        if folder.visibility == 'public':
            protocol.visibility = 'public'
            protocol.team_id = None
        elif folder.team_id:
            protocol.visibility = 'team'
            protocol.team_id = folder.team_id
        protocol.folder_id = folder.id
    else:
        protocol.folder_id = None
        if scope == 'public':
            protocol.visibility = 'public'
            protocol.team_id = None
        elif scope.startswith('team:') and scope[5:].isdigit():
            team_id = int(scope[5:])
            ctx = _sidebar_context()
            if team_id in {t.id for t in (ctx.get('visibility_teams') or [])}:
                protocol.visibility = 'team'
                protocol.team_id = team_id

    db.session.commit()
    if is_ajax:
        return jsonify({'ok': True})
    flash(translate('protocols.folders.moved'), 'success')
    return redirect(_safe_referrer_or(url_for('protocols.index')))


@protocols_bp.route('/create', methods=['GET', 'POST'])
@login_required
@check_module_access('module_protocols')
def create():
    form_kwargs = _form_kwargs()
    from sqlalchemy.orm import selectinload
    templates = (
        accessible_query(current_user, ProtocolTemplate, 'protocols')
        .options(selectinload(ProtocolTemplate.agenda_items))
        .order_by(ProtocolTemplate.title.asc())
        .all()
    )
    default_date, default_time = _now_defaults()
    form_data = {
        'title': '',
        'meeting_date': default_date.isoformat(),
        'start_time': default_time.strftime('%H:%M'),
        'participants_text': '',
        'excused_text': '',
        'absent_text': '',
    }

    if request.method == 'POST':
        form_data.update({
            'title': request.form.get('title', ''),
            'meeting_date': request.form.get('meeting_date', form_data['meeting_date']),
            'start_time': request.form.get('start_time', form_data['start_time']),
            'participants_text': request.form.get('participants_text', ''),
            'excused_text': request.form.get('excused_text', ''),
            'absent_text': request.form.get('absent_text', ''),
        })
        title = (form_data['title'] or '').strip()
        meeting_date = _parse_date(form_data['meeting_date']) or default_date
        start_time = _parse_time(form_data['start_time']) or default_time
        if not title:
            flash(translate('protocols.create.title_required'), 'danger')
            return render_template('protocols/create.html', form=form_data, templates=templates, **form_kwargs)

        submit_mode = (request.form.get('submit_mode') or 'draft').strip().lower()
        initial_status = PROTOCOL_STATUS_UPCOMING if submit_mode == 'upcoming' else PROTOCOL_STATUS_DRAFT

        protocol = Protocol(
            title=title[:255],
            meeting_date=meeting_date,
            start_time=start_time,
            participants_text=(form_data['participants_text'] or '').strip() or None,
            excused_text=(form_data['excused_text'] or '').strip() or None,
            absent_text=(form_data['absent_text'] or '').strip() or None,
            status=initial_status,
            created_by=current_user.id,
        )
        apply_visibility_from_form(protocol, 'protocols', current_user)
        raw_fid = (request.form.get('folder_id') or request.args.get('folder_id') or '').strip()
        if raw_fid.isdigit() and protocol.visibility == 'team' and protocol.team_id:
            folder = ProtocolFolder.query.filter_by(id=int(raw_fid), team_id=protocol.team_id).first()
            if folder:
                protocol.folder_id = folder.id
        db.session.add(protocol)
        db.session.flush()
        _sync_protocol_calendar_event(protocol)
        db.session.commit()
        flash(translate('protocols.flash.created'), 'success')
        return redirect(url_for('protocols.edit_agenda', protocol_id=protocol.id))

    return render_template('protocols/create.html', form=form_data, templates=templates, **form_kwargs)


@protocols_bp.route('/<int:protocol_id>/meta', methods=['GET', 'POST'])
@login_required
@check_module_access('module_protocols')
def edit_meta(protocol_id):
    protocol, denied = _get_protocol(protocol_id, require_edit=True)
    if denied:
        return denied

    form_kwargs = _form_kwargs(protocol)
    if request.method == 'POST':
        title = (request.form.get('title') or '').strip()
        if not title:
            flash(translate('protocols.create.title_required'), 'danger')
        else:
            _apply_meta_from_form(protocol)
            _sync_protocol_calendar_event(protocol)
            db.session.commit()
            flash(translate('protocols.flash.saved'), 'success')
            return redirect(url_for('protocols.edit_agenda', protocol_id=protocol.id))

    form_data = {
        'title': protocol.title,
        'meeting_date': protocol.meeting_date.isoformat() if protocol.meeting_date else '',
        'start_time': protocol.start_time.strftime('%H:%M') if protocol.start_time else '',
        'participants_text': protocol.participants_text or '',
        'excused_text': protocol.excused_text or '',
        'absent_text': protocol.absent_text or '',
    }
    return render_template(
        'protocols/create.html',
        form=form_data,
        protocol=protocol,
        editing=True,
        **form_kwargs,
    )


@protocols_bp.route('/<int:protocol_id>/agenda', methods=['GET', 'POST'])
@login_required
@check_module_access('module_protocols')
def edit_agenda(protocol_id):
    protocol, denied = _get_protocol(protocol_id, require_edit=True)
    if denied:
        return denied

    if request.method == 'POST':
        _sync_agenda_from_form(protocol)
        action = (request.form.get('action') or 'save').strip()
        if action in ('continue', 'start_meeting'):
            items = (
                ProtocolAgendaItem.query
                .filter_by(protocol_id=protocol.id)
                .order_by(ProtocolAgendaItem.position)
                .all()
            )
            if not items:
                db.session.commit()
                flash(translate('protocols.agenda.min_one'), 'warning')
                return redirect(url_for('protocols.edit_agenda', protocol_id=protocol.id))
            db.session.commit()
            if action == 'start_meeting' and protocol.is_upcoming:
                return redirect(url_for('protocols.start_meeting', protocol_id=protocol.id))
            flash(translate('protocols.flash.saved'), 'success')
            return redirect(url_for('protocols.edit_item', protocol_id=protocol.id, item_id=items[0].id))
        db.session.commit()
        if action == 'save_close':
            flash(translate('protocols.flash.saved'), 'success')
            return redirect(url_for('protocols.index'))
        flash(translate('protocols.flash.saved'), 'success')
        return redirect(url_for('protocols.edit_agenda', protocol_id=protocol.id))

    public_url = (
        url_for('protocols.public_agenda', token=protocol.public_agenda_token, _external=True)
        if protocol.public_agenda_token
        else ''
    )
    return render_template(
        'protocols/agenda.html',
        protocol=protocol,
        public_url=public_url,
        **_sidebar_context(),
    )


@protocols_bp.route('/<int:protocol_id>/item/<int:item_id>', methods=['GET', 'POST'])
@login_required
@check_module_access('module_protocols')
def edit_item(protocol_id, item_id):
    protocol, denied = _get_protocol(protocol_id, require_edit=True)
    if denied:
        return denied

    item = ProtocolAgendaItem.query.filter_by(id=item_id, protocol_id=protocol.id).first_or_404()
    items = list(protocol.agenda_items)
    idx = next((i for i, it in enumerate(items) if it.id == item.id), 0)
    prev_item = items[idx - 1] if idx > 0 else None
    next_item = items[idx + 1] if idx + 1 < len(items) else None

    if request.method == 'POST':
        title = (request.form.get('title') or '').strip()
        if title:
            item.title = title[:500]
        item.content_html = sanitize_protocol_html(request.form.get('content_html') or '')
        db.session.commit()
        action = (request.form.get('action') or 'save').strip()
        if action == 'finalize':
            if not protocol.agenda_items:
                flash(translate('protocols.agenda.min_one'), 'warning')
                return redirect(url_for('protocols.edit_agenda', protocol_id=protocol.id))
            now = portal_now_naive()
            protocol.status = PROTOCOL_STATUS_FINALIZED
            protocol.end_time = now.time().replace(second=0, microsecond=0)
            protocol.finalized_at = now
            db.session.commit()
            flash(translate('protocols.flash.finalized'), 'success')
            return redirect(url_for('protocols.view', protocol_id=protocol.id))
        if action == 'next' and next_item:
            return redirect(url_for('protocols.edit_item', protocol_id=protocol.id, item_id=next_item.id))
        if action == 'prev' and prev_item:
            return redirect(url_for('protocols.edit_item', protocol_id=protocol.id, item_id=prev_item.id))
        flash(translate('protocols.flash.saved'), 'success')
        return redirect(url_for('protocols.edit_item', protocol_id=protocol.id, item_id=item.id))

    return render_template(
        'protocols/edit_item.html',
        protocol=protocol,
        item=item,
        items=items,
        item_index=idx,
        prev_item=prev_item,
        next_item=next_item,
        **_sidebar_context(),
    )


@protocols_bp.route('/<int:protocol_id>/item/<int:item_id>/autosave', methods=['POST'])
@login_required
@check_module_access('module_protocols')
def autosave_item(protocol_id, item_id):
    protocol, denied = _get_protocol(protocol_id, require_edit=True)
    if denied:
        return jsonify({'ok': False, 'error': 'denied'}), 403

    item = ProtocolAgendaItem.query.filter_by(id=item_id, protocol_id=protocol.id).first()
    if not item:
        return jsonify({'ok': False, 'error': 'not_found'}), 404

    data = request.get_json(silent=True) or {}
    title = (data.get('title') or '').strip()
    if title:
        item.title = title[:500]
    if 'content_html' in data:
        item.content_html = sanitize_protocol_html(data.get('content_html') or '')
    db.session.commit()
    return jsonify({'ok': True})


@protocols_bp.route('/<int:protocol_id>/view')
@login_required
@check_module_access('module_protocols')
def view(protocol_id):
    protocol, denied = _get_protocol(protocol_id)
    if denied:
        return denied
    can_edit = can_edit_item(current_user, protocol, 'protocols') and not protocol.is_finalized
    can_add_top = protocol.is_upcoming and can_view_item(current_user, protocol, 'protocols')
    return render_template(
        'protocols/view.html',
        protocol=protocol,
        can_edit=can_edit,
        can_add_top=can_add_top,
        visibility_label=_visibility_label(protocol),
        sanitize_protocol_html=sanitize_protocol_html,
        **_sidebar_context(),
    )


def _append_agenda_item(protocol: Protocol, title: str, added_by_name: str | None = None) -> ProtocolAgendaItem:
    """Append a new agenda item at the end of a protocol's agenda."""
    next_pos = (max(it.position for it in protocol.agenda_items) + 1) if protocol.agenda_items else 0
    item = ProtocolAgendaItem(
        protocol_id=protocol.id,
        position=next_pos,
        title=title.strip()[:500],
        added_by_name=(added_by_name or '').strip()[:120] or None,
    )
    db.session.add(item)
    db.session.commit()
    return item


@protocols_bp.route('/<int:protocol_id>/item/insert', methods=['POST'])
@login_required
@check_module_access('module_protocols')
def insert_agenda_item(protocol_id):
    protocol, denied = _get_protocol(protocol_id, require_edit=True)
    if denied:
        return jsonify({'ok': False, 'error': 'denied'}), 403

    data = request.get_json(silent=True) if request.is_json else request.form
    title = ((data or {}).get('title') or '').strip()
    if not title:
        return jsonify({'ok': False, 'error': 'title_required'}), 400

    raw_after = (data or {}).get('after_item_id')
    after_item = None
    if raw_after not in (None, '', 0, '0'):
        try:
            after_id = int(raw_after)
            after_item = ProtocolAgendaItem.query.filter_by(id=after_id, protocol_id=protocol.id).first()
        except (TypeError, ValueError):
            after_item = None

    items = list(protocol.agenda_items)
    if after_item is not None:
        insert_pos = after_item.position + 1
        for existing in items:
            if existing.position >= insert_pos:
                existing.position += 1
    else:
        insert_pos = (max(it.position for it in items) + 1) if items else 0

    new_item = ProtocolAgendaItem(
        protocol_id=protocol.id,
        position=insert_pos,
        title=title[:500],
    )
    db.session.add(new_item)
    db.session.commit()
    db.session.refresh(protocol)

    return jsonify({
        'ok': True,
        'item': new_item.to_dict(),
        'edit_url': url_for('protocols.edit_item', protocol_id=protocol.id, item_id=new_item.id),
        'items': [
            {
                'id': it.id,
                'title': it.title,
                'position': it.position,
                'edit_url': url_for('protocols.edit_item', protocol_id=protocol.id, item_id=it.id),
            }
            for it in protocol.agenda_items
        ],
    })


def _protocol_attendance_rows(protocol: Protocol) -> list[dict]:
    """Return deduplicated attendance rows with preselected status from protocol texts."""
    seen = set()
    rows = []
    sources = (
        (protocol.participants_text, 'present'),
        (protocol.excused_text, 'excused'),
        (protocol.absent_text, 'absent'),
    )
    for raw_text, status in sources:
        for part in re.split(r'[\n,;]+', raw_text or ''):
            name = part.strip()
            if not name:
                continue
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            rows.append({'name': name, 'status': status})
    return rows


@protocols_bp.route('/<int:protocol_id>/start', methods=['GET', 'POST'])
@login_required
@check_module_access('module_protocols')
def start_meeting(protocol_id):
    protocol, denied = _get_protocol(protocol_id, require_edit=True)
    if denied:
        return denied

    if request.method == 'GET':
        if not protocol.is_upcoming:
            if protocol.agenda_items:
                return redirect(url_for('protocols.edit_item', protocol_id=protocol.id, item_id=protocol.agenda_items[0].id))
            return redirect(url_for('protocols.edit_agenda', protocol_id=protocol.id))
        return render_template(
            'protocols/start_upcoming.html',
            protocol=protocol,
            attendance_members=_protocol_attendance_rows(protocol),
            **_sidebar_context(),
        )

    if protocol.is_upcoming:
        if 'member_count' in request.form:
            present_names, excused_names, absent_names = [], [], []
            try:
                member_count = int(request.form.get('member_count', 0))
            except (TypeError, ValueError):
                member_count = 0
            for idx in range(member_count):
                name = (request.form.get(f'member_name_{idx}') or '').strip()
                if not name:
                    continue
                st = (request.form.get(f'member_status_{idx}') or 'absent').strip().lower()
                if st == 'present':
                    present_names.append(name)
                elif st == 'excused':
                    excused_names.append(name)
                else:
                    absent_names.append(name)
            extra_participants = request.form.get('extra_participants_text', '')
            protocol.participants_text = _combine_member_names(', '.join(present_names), extra_participants) or None
            protocol.excused_text = _combine_member_names(', '.join(excused_names)) or None
            protocol.absent_text = _combine_member_names(', '.join(absent_names)) or None
        else:
            if 'participants_text' in request.form:
                protocol.participants_text = (request.form.get('participants_text') or '').strip() or None
            if 'excused_text' in request.form:
                protocol.excused_text = (request.form.get('excused_text') or '').strip() or None
            if 'absent_text' in request.form:
                protocol.absent_text = (request.form.get('absent_text') or '').strip() or None
        now = portal_now_naive()
        protocol.meeting_date = now.date()
        protocol.start_time = now.time().replace(second=0, microsecond=0)
        protocol.status = PROTOCOL_STATUS_DRAFT
        protocol.public_agenda_enabled = False
        _sync_protocol_calendar_event(protocol)
        db.session.commit()
        flash(translate('protocols.flash.meeting_started'), 'success')
    if protocol.agenda_items:
        return redirect(url_for('protocols.edit_item', protocol_id=protocol.id, item_id=protocol.agenda_items[0].id))
    return redirect(url_for('protocols.edit_agenda', protocol_id=protocol.id))


@protocols_bp.route('/<int:protocol_id>/agenda/quick-add', methods=['POST'])
@login_required
@check_module_access('module_protocols')
def quick_add_agenda_item(protocol_id):
    protocol, denied = _get_protocol(protocol_id, require_edit=False)
    if denied:
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'ok': False, 'error': 'denied'}), 403
        return denied

    is_ajax = request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    if not protocol.is_upcoming:
        if is_ajax:
            return jsonify({'ok': False, 'error': 'not_upcoming'}), 400
        flash(translate('protocols.upcoming.not_upcoming'), 'warning')
        return redirect(url_for('protocols.index'))

    data = request.get_json(silent=True) if request.is_json else request.form
    title = ((data or {}).get('title') or '').strip()
    if not title:
        if is_ajax:
            return jsonify({'ok': False, 'error': 'title_required'}), 400
        flash(translate('protocols.upcoming.title_required'), 'danger')
        return redirect(_safe_referrer_or(url_for('protocols.index')))

    full_name = (
        getattr(current_user, 'full_name', None)
        or f"{getattr(current_user, 'first_name', '') or ''} {getattr(current_user, 'last_name', '') or ''}".strip()
        or getattr(current_user, 'email', '')
    )
    item = _append_agenda_item(protocol, title, full_name)
    if is_ajax:
        return jsonify({'ok': True, 'item': item.to_dict(), 'count': len(protocol.agenda_items)})
    flash(translate('protocols.upcoming.top_added'), 'success')
    return redirect(_safe_referrer_or(url_for('protocols.index')))


@protocols_bp.route('/<int:protocol_id>/public-agenda', methods=['POST'])
@login_required
@check_module_access('module_protocols')
def toggle_public_agenda(protocol_id):
    protocol, denied = _get_protocol(protocol_id, require_edit=True)
    is_ajax = request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    if denied:
        return (jsonify({'ok': False, 'error': 'denied'}), 403) if is_ajax else denied
    if not protocol.is_upcoming:
        if is_ajax:
            return jsonify({'ok': False, 'error': 'not_upcoming'}), 400
        flash(translate('protocols.upcoming.not_upcoming'), 'warning')
        return redirect(url_for('protocols.index'))

    if not protocol.public_agenda_token:
        protocol.public_agenda_token = secrets.token_urlsafe(24)
    data = request.get_json(silent=True) if request.is_json else None
    if data and 'enabled' in data:
        protocol.public_agenda_enabled = bool(data['enabled'])
    else:
        protocol.public_agenda_enabled = not bool(protocol.public_agenda_enabled)
    db.session.commit()

    public_url = url_for('protocols.public_agenda', token=protocol.public_agenda_token, _external=True)
    if is_ajax:
        return jsonify({'ok': True, 'enabled': protocol.public_agenda_enabled, 'url': public_url})
    flash(translate('protocols.flash.saved'), 'success')
    return redirect(_safe_referrer_or(url_for('protocols.edit_agenda', protocol_id=protocol.id)))


@protocols_bp.route('/public/<token>', methods=['GET', 'POST'])
@limiter.limit('15 per 15 minutes', methods=['POST'])
def public_agenda(token):
    protocol = Protocol.query.filter_by(public_agenda_token=token).first_or_404()
    is_open = protocol.is_upcoming and bool(protocol.public_agenda_enabled)

    if request.method == 'POST':
        if not is_open:
            flash(translate('protocols.public.closed'), 'warning')
            return redirect(url_for('protocols.public_agenda', token=token))
        title = (request.form.get('title') or '').strip()[:300]
        submitter_name = (request.form.get('submitter_name') or '').strip()[:120]
        if not title:
            flash(translate('protocols.public.title_required'), 'danger')
            return redirect(url_for('protocols.public_agenda', token=token))
        _append_agenda_item(protocol, title, submitter_name or None)
        flash(translate('protocols.public.added'), 'success')
        return redirect(url_for('protocols.public_agenda', token=token))

    return render_template(
        'protocols/public_agenda.html',
        protocol=protocol,
        is_open=is_open,
        agenda_items=protocol.agenda_items,
    )


@protocols_bp.route('/<int:protocol_id>/finalize', methods=['POST', 'GET'])
@login_required
@check_module_access('module_protocols')
def finalize(protocol_id):
    protocol, denied = _get_protocol(protocol_id, require_edit=True)
    if denied:
        return denied

    if request.method == 'GET':
        # Safety: prefer POST from forms; GET redirects to view with hint
        return redirect(url_for('protocols.view', protocol_id=protocol.id))

    if not protocol.agenda_items:
        flash(translate('protocols.agenda.min_one'), 'warning')
        return redirect(url_for('protocols.edit_agenda', protocol_id=protocol.id))

    now = portal_now_naive()
    protocol.status = PROTOCOL_STATUS_FINALIZED
    protocol.end_time = now.time().replace(second=0, microsecond=0)
    protocol.finalized_at = now
    db.session.commit()
    flash(translate('protocols.flash.finalized'), 'success')
    return redirect(url_for('protocols.view', protocol_id=protocol.id))


@protocols_bp.route('/<int:protocol_id>/pdf')
@login_required
@check_module_access('module_protocols')
def pdf(protocol_id):
    protocol, denied = _get_protocol(protocol_id)
    if denied:
        return denied
    if not protocol.is_finalized:
        flash(translate('protocols.flash.pdf_only_finalized'), 'warning')
        return redirect(url_for('protocols.view', protocol_id=protocol.id))

    from app.utils.protocol_pdf import generate_protocol_pdf

    buf = generate_protocol_pdf(protocol)
    filename = f"Protokoll_{protocol.meeting_date.strftime('%Y-%m-%d')}_{protocol.id}.pdf"
    return send_file(
        buf,
        mimetype='application/pdf',
        as_attachment=True,
        download_name=filename,
    )


@protocols_bp.route('/<int:protocol_id>/delete', methods=['POST'])
@login_required
@check_module_access('module_protocols')
def delete(protocol_id):
    protocol, denied = _get_protocol(protocol_id, require_edit=True, allow_finalized_edit=True)
    if denied:
        return denied
    if protocol.calendar_event_id:
        try:
            from app.models.calendar import CalendarEvent
            cal_event = db.session.get(CalendarEvent, protocol.calendar_event_id)
            if cal_event is not None:
                db.session.delete(cal_event)
        except Exception:
            pass
    db.session.delete(protocol)
    db.session.commit()
    flash(translate('protocols.flash.deleted'), 'success')
    return redirect(url_for('protocols.index'))


@protocols_bp.route('/<int:protocol_id>/save-as-template', methods=['POST'])
@login_required
@check_module_access('module_protocols')
def save_as_template(protocol_id):
    protocol, denied = _get_protocol(protocol_id)
    if denied:
        return denied

    members_text = _combine_member_names(
        protocol.participants_text,
        protocol.excused_text,
        protocol.absent_text,
    )
    tpl = ProtocolTemplate(
        title=protocol.title[:255],
        members_text=members_text or None,
        visibility=protocol.visibility or 'public',
        team_id=protocol.team_id,
        created_by=current_user.id,
    )
    db.session.add(tpl)
    db.session.flush()
    for pos, item in enumerate(protocol.agenda_items):
        db.session.add(ProtocolTemplateAgendaItem(
            template_id=tpl.id,
            position=pos,
            title=item.title[:500],
        ))
    db.session.commit()
    flash(translate('protocols.templates.flash.saved_from_protocol'), 'success')
    return redirect(url_for('protocols.template_edit', template_id=tpl.id))


# --- Protocol Template Routes ---

@protocols_bp.route('/templates')
@login_required
@check_module_access('module_protocols')
def templates_index():
    if not is_module_enabled('module_protocols'):
        flash(translate('protocols.flash.module_disabled'), 'warning')
        return redirect(url_for('dashboard.index'))

    search_query = (request.args.get('q') or '').strip()
    section, filter_team_id = parse_section_args('protocols', current_user)
    from sqlalchemy.orm import selectinload
    query = accessible_query(current_user, ProtocolTemplate, 'protocols').options(
        selectinload(ProtocolTemplate.agenda_items)
    )
    if section in ('team', 'public'):
        query = apply_section_filter(query, ProtocolTemplate, section, filter_team_id)

    if search_query:
        like = f'%{search_query}%'
        query = query.filter(
            or_(
                ProtocolTemplate.title.ilike(like),
                ProtocolTemplate.members_text.ilike(like),
            )
        )

    query = query.order_by(ProtocolTemplate.updated_at.desc(), ProtocolTemplate.title.asc())
    templates, pagination = paginate_list(query)
    ctx = _sidebar_context()
    ctx['active_nav'] = 'templates'
    return render_template(
        'protocols/templates.html',
        templates=templates,
        search_query=search_query,
        visibility_label=_visibility_label,
        can_edit_template=lambda tpl: can_edit_item(current_user, tpl, 'protocols'),
        list_page=pagination.page,
        list_has_more=pagination.has_next,
        **ctx,
    )


@protocols_bp.route('/templates/create', methods=['GET', 'POST'])
@login_required
@check_module_access('module_protocols')
def template_create():
    form_kwargs = _form_kwargs()
    form_data = {
        'title': '',
        'members_text': '',
    }

    if request.method == 'POST':
        form_data.update({
            'title': request.form.get('title', ''),
            'members_text': request.form.get('members_text', ''),
        })
        title = (form_data['title'] or '').strip()
        if not title:
            flash(translate('protocols.templates.title_required'), 'danger')
            return render_template(
                'protocols/template_form.html',
                form=form_data,
                agenda_titles=request.form.getlist('titles'),
                editing=False,
                **form_kwargs,
            )

        tpl = ProtocolTemplate(
            title=title[:255],
            members_text=_combine_member_names(form_data['members_text']) or None,
            created_by=current_user.id,
        )
        apply_visibility_from_form(tpl, 'protocols', current_user)
        db.session.add(tpl)
        db.session.flush()
        _sync_template_agenda_from_form(tpl)
        db.session.commit()
        flash(translate('protocols.templates.flash.created'), 'success')
        return redirect(url_for('protocols.templates_index'))

    return render_template(
        'protocols/template_form.html',
        form=form_data,
        agenda_titles=[],
        editing=False,
        **form_kwargs,
    )


@protocols_bp.route('/templates/<int:template_id>/edit', methods=['GET', 'POST'])
@login_required
@check_module_access('module_protocols')
def template_edit(template_id):
    tpl, denied = _get_template(template_id, require_edit=True)
    if denied:
        return denied

    form_kwargs = _form_kwargs(tpl)
    if request.method == 'POST':
        title = (request.form.get('title') or '').strip()
        members_text = request.form.get('members_text', '')
        if not title:
            flash(translate('protocols.templates.title_required'), 'danger')
            return render_template(
                'protocols/template_form.html',
                form={'title': title, 'members_text': members_text},
                template=tpl,
                agenda_titles=request.form.getlist('titles'),
                editing=True,
                **form_kwargs,
            )

        tpl.title = title[:255]
        tpl.members_text = _combine_member_names(members_text) or None
        apply_visibility_from_form(tpl, 'protocols', current_user)
        _sync_template_agenda_from_form(tpl)
        db.session.commit()
        flash(translate('protocols.flash.saved'), 'success')
        return redirect(url_for('protocols.templates_index'))

    form_data = {
        'title': tpl.title,
        'members_text': tpl.members_text or '',
    }
    return render_template(
        'protocols/template_form.html',
        form=form_data,
        template=tpl,
        agenda_titles=[it.title for it in tpl.agenda_items],
        editing=True,
        **form_kwargs,
    )


@protocols_bp.route('/templates/<int:template_id>/delete', methods=['POST'])
@login_required
@check_module_access('module_protocols')
def template_delete(template_id):
    tpl, denied = _get_template(template_id, require_edit=True)
    if denied:
        return denied
    db.session.delete(tpl)
    db.session.commit()
    flash(translate('protocols.templates.flash.deleted'), 'success')
    return redirect(url_for('protocols.templates_index'))


@protocols_bp.route('/templates/<int:template_id>/start', methods=['GET', 'POST'])
@login_required
@check_module_access('module_protocols')
def start_from_template(template_id):
    tpl, denied = _get_template(template_id)
    if denied:
        return denied

    form_kwargs = _form_kwargs(tpl)
    default_date, default_time = _now_defaults()
    members = tpl.members_list()

    if request.method == 'POST':
        title = (request.form.get('title') or '').strip()
        meeting_date = _parse_date(request.form.get('meeting_date')) or default_date
        start_time = _parse_time(request.form.get('start_time')) or default_time
        extra_participants = request.form.get('extra_participants_text', '')

        if not title:
            flash(translate('protocols.create.title_required'), 'danger')
            return render_template(
                'protocols/start_from_template.html',
                template=tpl,
                members=members,
                agenda_titles=request.form.getlist('titles'),
                form={
                    'title': title,
                    'meeting_date': request.form.get('meeting_date', default_date.isoformat()),
                    'start_time': request.form.get('start_time', default_time.strftime('%H:%M')),
                    'extra_participants_text': extra_participants,
                },
                **form_kwargs,
            )

        present_names = []
        excused_names = []
        absent_names = []
        try:
            member_count = int(request.form.get('member_count', 0))
        except (TypeError, ValueError):
            member_count = 0

        for idx in range(member_count):
            name = (request.form.get(f'member_name_{idx}') or '').strip()
            if not name:
                continue
            status = (request.form.get(f'member_status_{idx}') or 'absent').strip().lower()
            if status == 'present':
                present_names.append(name)
            elif status == 'excused':
                excused_names.append(name)
            else:
                absent_names.append(name)

        participants_text = _combine_member_names(', '.join(present_names), extra_participants)
        excused_text = _combine_member_names(', '.join(excused_names))
        absent_text = _combine_member_names(', '.join(absent_names))

        action = (request.form.get('action') or 'start').strip()
        initial_status = PROTOCOL_STATUS_UPCOMING if action == 'upcoming' else PROTOCOL_STATUS_DRAFT

        protocol = Protocol(
            title=title[:255],
            meeting_date=meeting_date,
            start_time=start_time,
            participants_text=participants_text or None,
            excused_text=excused_text or None,
            absent_text=absent_text or None,
            status=initial_status,
            created_by=current_user.id,
        )
        apply_visibility_from_form(protocol, 'protocols', current_user)
        raw_fid = (request.form.get('folder_id') or request.args.get('folder_id') or '').strip()
        if raw_fid.isdigit() and protocol.visibility == 'team' and protocol.team_id:
            folder = ProtocolFolder.query.filter_by(id=int(raw_fid), team_id=protocol.team_id).first()
            if folder:
                protocol.folder_id = folder.id
        db.session.add(protocol)
        db.session.flush()

        pos = 0
        for raw_title in request.form.getlist('titles'):
            item_title = (raw_title or '').strip()
            if not item_title:
                continue
            db.session.add(ProtocolAgendaItem(
                protocol_id=protocol.id,
                position=pos,
                title=item_title[:500],
            ))
            pos += 1

        _sync_protocol_calendar_event(protocol)
        db.session.commit()
        flash(translate('protocols.flash.created'), 'success')
        return redirect(url_for('protocols.edit_meta', protocol_id=protocol.id))

    form_data = {
        'title': tpl.title,
        'meeting_date': default_date.isoformat(),
        'start_time': default_time.strftime('%H:%M'),
        'extra_participants_text': '',
    }
    return render_template(
        'protocols/start_from_template.html',
        template=tpl,
        members=members,
        agenda_titles=[it.title for it in tpl.agenda_items],
        form=form_data,
        **form_kwargs,
    )
