"""Dienstplan module: Public / Team / Private surfaces."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import math
import re
from urllib.parse import urlsplit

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
from sqlalchemy.orm import joinedload, selectinload

from app import db
from app.models.duty_roster import (
    ENTRY_TYPE_HOLIDAY,
    ENTRY_TYPE_OVERTIME_REDUCTION,
    ENTRY_TYPE_SHIFT,
    ENTRY_TYPE_VACATION,
    MONTH_NAMES_DE,
    TIME_ENTRY_HOLIDAY,
    TIME_ENTRY_OTHER,
    TIME_ENTRY_SICK,
    TIME_ENTRY_VACATION,
    TIME_ENTRY_WORK,
    WEEKDAY_NAMES_DE,
    DutyExternalPerson,
    DutyPersonConfig,
    DutyPersonOvertimeYear,
    DutyPersonVacationYear,
    DutyPrivatePreference,
    DutyRoster,
    DutyRosterColumn,
    DutyRosterDay,
    DutyRosterEntry,
    DutyRosterPlanner,
    DutyTimeEntry,
)
from app.models.team import Team, TeamMember
from app.models.user import User
from app.utils.access_control import check_module_access
from app.utils.common import is_module_enabled
from app.utils.duty_roster import (
    adjust_vacation_days_for_entry_change,
    bootstrap_columns_from_team,
    bootstrap_roster_days,
    can_plan_team,
    can_view_published_roster,
    can_view_team_roster,
    column_active_on,
    create_monthly_roster,
    daily_soll_hours,
    ensure_duty_schema,
    ensure_person_config,
    ensure_person_overtime_year,
    ensure_person_vacation_year,
    ensure_team_vacation_year,
    entry_map_for_roster,
    filter_days_by_view,
    get_or_create_person_configs,
    get_person_overtime_summary,
    get_person_vacation_summary,
    get_private_visible_teams,
    get_team_carryover_deadline,
    get_team_vacation_years,
    get_user_teams,
    get_weekly_soll_for_date,
    parse_cell_value,
    parse_time,
    build_team_month_slots,
    partition_rosters_by_current_month,
    person_stats_for_team,
    planned_hours_by_column_week,
    planned_hours_for_column,
    private_overview_summary,
    pull_boundary_days_from_owners,
    push_day_to_peer_rosters,
    release_vacation_days_for_deleted_entries,
    record_weekly_soll_change,
    resolve_pager_target,
    shift_year_month,
    signed_hours_minutes_parts,
    user_team_ids,
    visible_columns,
    week_boundary_rows,
    weekly_overtime_breakdown,
)
from app.utils.duty_roster_pdf import generate_duty_roster_pdf
from app.utils.i18n import translate
from app.utils.module_visibility_settings import (
    is_global_private_enabled,
    is_global_public_enabled,
    is_global_team_enabled,
)
from app.utils.user_content_access import user_may_access_private, user_may_access_public

duty_roster_bp = Blueprint('duty_roster', __name__, url_prefix='/duty-roster')

MODULE_KEY = 'module_duty_roster'


def _module_on():
    return is_module_enabled(MODULE_KEY)


def _denied(redirect_endpoint='duty_roster.index'):
    flash(translate('duty_roster.flash.access_denied'), 'danger')
    return redirect(url_for(redirect_endpoint))


def _send_pdf_no_cache(buf, filename: str):
    """Send dynamically generated PDF without browser/proxy caching."""
    resp = send_file(
        buf,
        mimetype='application/pdf',
        as_attachment=True,
        download_name=filename,
        max_age=0,
    )
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp


def _team_surface_guard(*, as_json=False):
    """Modul + globale Team-Sektion — gleiche Guards für Index, View und Mutationen."""
    if not _module_on():
        if as_json:
            return jsonify({
                'ok': False,
                'error': 'module_disabled',
                'message': translate('duty_roster.flash.module_disabled'),
            }), 403
        flash(translate('duty_roster.flash.module_disabled'), 'warning')
        return redirect(url_for('dashboard.index'))
    if not is_global_team_enabled():
        if as_json:
            return jsonify({
                'ok': False,
                'error': 'no_section',
                'message': translate('duty_roster.flash.no_section'),
            }), 403
        flash(translate('duty_roster.flash.no_section'), 'warning')
        return redirect(url_for('duty_roster.index'))
    return None


def _schema_guard(fallback_endpoint='duty_roster.index', **fallback_values):
    """Ensure duty schema; on failure flash and redirect. Returns response or None."""
    if ensure_duty_schema():
        return None
    flash(translate('duty_roster.flash.schema_error'), 'danger')
    return redirect(url_for(fallback_endpoint, **fallback_values))


def _allowed_sections(user):
    from app.utils.user_content_access import user_may_access_team
    sections = []
    if is_global_private_enabled() and user_may_access_private(user):
        sections.append('private')
    if is_global_team_enabled() and (not user or user_may_access_team(user)):
        sections.append('team')
    if is_global_public_enabled() and user_may_access_public(user):
        sections.append('public')
    return sections


def _visible_team_list(user):
    """Teams the user is a member of, permitted to view/plan, and not hidden by private team preferences."""
    _all_teams, teams, _is_filtered = get_private_visible_teams(user)
    return [
        t for t in teams
        if can_view_team_roster(user, t.id) or can_plan_team(user, t.id)
    ]


def _nav_context(section: str = 'team', team_id: int | None = None):
    plan_teams = _visible_team_list(current_user)
    return {
        'allowed_sections': _allowed_sections(current_user),
        'nav_teams': plan_teams,
        'active_section': section,
        'active_team_id': team_id,
        'module_title': translate('duty_roster.nav.title'),
    }


def _parse_int(raw, default=None):
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _parse_float(raw, default=None):
    raw = (raw or '').strip().replace(',', '.')
    if not raw:
        return default
    try:
        val = float(raw)
    except ValueError:
        return default
    return val if math.isfinite(val) else default


_HEX_COLOR_RE = re.compile(r'^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$')


def _cell_diff_for_day(entry: DutyRosterEntry | None, ist_hours: float | None) -> dict | None:
    """Tagesdifferenz (Ist-Arbeitszeit vs. Dienstplan-Schicht) oder ÜA-Abzug."""
    if entry and entry.entry_type == ENTRY_TYPE_OVERTIME_REDUCTION and entry.overtime_reduction_hours() > 0:
        return signed_hours_minutes_parts(-entry.overtime_reduction_hours())
    if ist_hours is None:
        return None
    planned = entry.duration_hours() if (entry and entry.entry_type == ENTRY_TYPE_SHIFT) else 0.0
    return signed_hours_minutes_parts(ist_hours - planned)


def _format_cell_diff_details(
    day: DutyRosterDay,
    col: DutyRosterColumn,
    entry: DutyRosterEntry | None,
    time_entries: list[DutyTimeEntry],
    diff: dict | None,
) -> dict | None:
    """Detaildaten für das Klick-Popup auf der +/- Pill im Dienstplan."""
    if diff is None:
        return None
    return {
        'date_label': day.date.strftime('%d.%m.%Y'),
        'weekday': day.weekday_label,
        'person': col.display_name,
        'planned': entry.display_text() if entry else '',
        'planned_hours': round(entry.duration_hours(), 2) if (entry and entry.entry_type == ENTRY_TYPE_SHIFT) else None,
        'actual': [
            {
                'text': te.display_text(),
                'net_hours': round(te.duration_hours(), 2),
                'break_minutes': te.break_minutes(),
                'note': te.note or '',
            }
            for te in time_entries
        ],
        'ist_hours': round(sum(te.duration_hours() for te in time_entries), 2) if time_entries else 0.0,
        'diff': diff,
    }


def _get_roster_or_404(roster_id: int) -> DutyRoster:
    return DutyRoster.query.get_or_404(roster_id)


def _table_context(
    roster: DutyRoster,
    view: str = 'month',
    focus: date | None = None,
    editable: bool = False,
    show_person_stats: bool = False,
    show_time_diffs: bool = True,
):
    days = filter_days_by_view(list(roster.days), view, focus)
    cols = visible_columns(roster)
    entries = entry_map_for_roster(roster)
    rows = week_boundary_rows(days, roster=roster)
    hours_by_week = planned_hours_by_column_week(roster)
    # Monatsstunden-Pill: nur Tage im Plan-Monat (Nachbarwochen-Tage zählen nur in der KW-Zeile)
    entries_all = entries
    column_week_totals = {}
    for col in cols:
        total = 0.0
        for day in roster.days:
            if day.date.year != roster.year or day.date.month != roster.month:
                continue
            e = entries_all.get((day.id, col.id))
            if e:
                total += e.duration_hours()
        column_week_totals[col.id] = round(total, 2)
    visible_weeks = sorted({r['week'] for r in rows if 'week' in r})
    week_column_hours = {}
    for w in visible_weeks:
        week_column_hours[w] = {
            col.id: hours_by_week.get(col.id, {}).get(w, 0.0) for col in cols
        }

    person_stats = {}
    if show_person_stats:
        today = date.today()
        if (roster.year, roster.month) < (today.year, today.month) or roster.year > today.year:
            stats_ref = roster.month_end
        else:
            stats_ref = today
        for col in cols:
            if col.user_id:
                person_stats[col.id] = person_stats_for_team(
                    roster.team_id,
                    col.user_id,
                    stats_ref,
                    vacation_year=roster.year,
                    vacation_as_of=today,
                )
            elif (
                col.external_person_id
                and col.external_person
                and col.external_person.weekly_hours_soll is not None
            ):
                person_stats[col.id] = {
                    'weekly_hours_soll': col.external_person.weekly_hours_soll,
                    'overtime_ytd': None,
                    'vacation_days_remaining': None,
                }

    person_configs = {
        c.user_id: c
        for c in DutyPersonConfig.query.filter_by(team_id=roster.team_id).all()
    }
    col_user_ids = [col.user_id for col in cols if col.user_id]
    ist_by_user_date: dict[tuple[int, date], float] = {}
    entries_by_user_date: dict[tuple[int, date], list[DutyTimeEntry]] = {}
    if show_time_diffs and days and col_user_ids:
        min_d = min(d.date for d in days)
        max_d = max(d.date for d in days)
        time_entries = (
            DutyTimeEntry.query.filter(
                DutyTimeEntry.user_id.in_(col_user_ids),
                DutyTimeEntry.team_id == roster.team_id,
                DutyTimeEntry.date >= min_d,
                DutyTimeEntry.date <= max_d,
                DutyTimeEntry.entry_type == TIME_ENTRY_WORK,
            )
            .order_by(DutyTimeEntry.start_time.asc(), DutyTimeEntry.id.asc())
            .all()
        )
        for te in time_entries:
            key = (te.user_id, te.date)
            ist_by_user_date[key] = ist_by_user_date.get(key, 0.0) + te.duration_hours()
            entries_by_user_date.setdefault(key, []).append(te)

    # (day_id, column_id) -> aktiv an dem Tag / Tagesdifferenz (Ist vs. Dienstplan)
    cell_active = {}
    cell_diffs = {}
    cell_diff_details = {}
    for day in days:
        for col in cols:
            cell_active[(day.id, col.id)] = column_active_on(col, day.date, person_configs)
            if not show_time_diffs or not col.user_id:
                continue
            entry = entries.get((day.id, col.id))
            ist_hours = ist_by_user_date.get((col.user_id, day.date))
            diff = _cell_diff_for_day(entry, ist_hours)
            if diff is not None:
                cell_diffs[(day.id, col.id)] = diff
                cell_diff_details[(day.id, col.id)] = _format_cell_diff_details(
                    day,
                    col,
                    entry,
                    entries_by_user_date.get((col.user_id, day.date), []),
                    diff,
                )

    return {
        'roster': roster,
        'columns': cols,
        'rows': rows,
        'entries': entries,
        'view_mode': view,
        'focus_date': focus,
        'editable': editable,
        'column_week_totals': column_week_totals,
        'week_column_hours': week_column_hours,
        'person_stats': person_stats,
        'cell_active': cell_active,
        'cell_diffs': cell_diffs,
        'cell_diff_details': cell_diff_details,
        'can_plan': can_plan_team(current_user, roster.team_id),
    }


def _pager_urls(roster, view, focus, *, mode=None, published_only=False, endpoint='duty_roster.team_view'):
    """Prev/Next-URLs für Tag/Woche/Monat (None = Button deaktiviert)."""
    result = {'nav_prev_url': None, 'nav_next_url': None}
    for key, delta in (('nav_prev_url', -1), ('nav_next_url', 1)):
        target = resolve_pager_target(
            roster, view, focus, delta, published_only=published_only
        )
        if not target:
            continue
        kwargs = {
            'roster_id': target['roster_id'],
            'view': view,
            'focus': target['focus'].isoformat(),
        }
        if mode is not None:
            kwargs['mode'] = mode
        result[key] = url_for(endpoint, **kwargs)
    return result


# ---------------------------------------------------------------------------
# Index / section router
# ---------------------------------------------------------------------------

@duty_roster_bp.route('/')
@login_required
@check_module_access(MODULE_KEY)
def index():
    if not _module_on():
        flash(translate('duty_roster.flash.module_disabled'), 'warning')
        return redirect(url_for('dashboard.index'))

    sections = _allowed_sections(current_user)
    view = (request.args.get('view') or '').strip()
    if view == 'public' and 'public' in sections:
        return redirect(url_for('duty_roster.public_index'))
    if view == 'private' and 'private' in sections:
        return redirect(url_for('duty_roster.private_index'))
    if view == 'team' or 'team' in sections:
        team_id = _parse_int(request.args.get('team_id'))
        return redirect(url_for('duty_roster.team_index', team_id=team_id) if team_id else url_for('duty_roster.team_index'))
    if 'public' in sections:
        return redirect(url_for('duty_roster.public_index'))
    if 'private' in sections:
        return redirect(url_for('duty_roster.private_index'))
    flash(translate('duty_roster.flash.no_section'), 'warning')
    return redirect(url_for('dashboard.index'))


# ---------------------------------------------------------------------------
# Team surface
# ---------------------------------------------------------------------------

@duty_roster_bp.route('/team')
@login_required
@check_module_access(MODULE_KEY)
def team_index():
    blocked = _team_surface_guard()
    if blocked:
        return blocked
    blocked = _schema_guard()
    if blocked:
        return blocked

    teams = _visible_team_list(current_user)
    if not teams:
        flash(translate('duty_roster.flash.no_team'), 'info')
        return render_template(
            'duty_roster/team_index.html',
            rosters=[],
            roster_groups={'current': [], 'future': [], 'past': []},
            month_slots=None,
            teams=[],
            selected_team=None,
            can_plan=False,
            **_nav_context('team'),
        )

    team_id = _parse_int(request.args.get('team_id'), teams[0].id)
    if not any(t.id == team_id for t in teams):
        team_id = teams[0].id
    if not can_view_team_roster(current_user, team_id) and not can_plan_team(current_user, team_id):
        return _denied()

    selected = next(t for t in teams if t.id == team_id)
    can_plan = can_plan_team(current_user, team_id)
    rosters = DutyRoster.query.filter_by(team_id=team_id).all()
    roster_groups = partition_rosters_by_current_month(rosters)
    month_slots = build_team_month_slots(rosters) if can_plan else None
    return render_template(
        'duty_roster/team_index.html',
        rosters=rosters,
        roster_groups=roster_groups,
        month_slots=month_slots,
        teams=teams,
        selected_team=selected,
        can_plan=can_plan,
        **_nav_context('team', team_id),
    )


@duty_roster_bp.route('/team/create', methods=['POST'])
@login_required
@check_module_access(MODULE_KEY)
def team_create():
    blocked = _team_surface_guard()
    if blocked:
        return blocked
    team_id = _parse_int(request.form.get('team_id'))
    year = _parse_int(request.form.get('year'), date.today().year)
    month = _parse_int(request.form.get('month'), date.today().month)

    if not team_id or not can_plan_team(current_user, team_id):
        return _denied()
    blocked = _schema_guard('duty_roster.team_index', team_id=team_id)
    if blocked:
        return blocked
    if not (1 <= month <= 12) or year < 2000 or year > 2100:
        flash(translate('duty_roster.flash.invalid_month'), 'danger')
        return redirect(url_for('duty_roster.team_index', team_id=team_id))

    existing = DutyRoster.query.filter_by(team_id=team_id, year=year, month=month).first()
    if existing:
        flash(translate('duty_roster.flash.roster_exists'), 'warning')
        return redirect(url_for('duty_roster.team_view', roster_id=existing.id))

    get_or_create_person_configs(team_id)
    roster = create_monthly_roster(team_id, year, month, current_user.id)
    db.session.commit()
    flash(translate('duty_roster.flash.roster_created'), 'success')
    return redirect(url_for('duty_roster.team_view', roster_id=roster.id))


@duty_roster_bp.route('/team/<int:roster_id>')
@login_required
@check_module_access(MODULE_KEY)
def team_view(roster_id):
    blocked = _team_surface_guard()
    if blocked:
        return blocked
    blocked = _schema_guard()
    if blocked:
        return blocked
    roster = _get_roster_or_404(roster_id)
    if not can_view_team_roster(current_user, roster.team_id) and not can_plan_team(current_user, roster.team_id):
        return _denied()

    can_plan = can_plan_team(current_user, roster.team_id)
    if can_plan:
        bootstrap_roster_days(roster)
        bootstrap_columns_from_team(roster)
    if pull_boundary_days_from_owners(roster) or can_plan:
        db.session.commit()

    view = (request.args.get('view') or 'month').strip()
    if view not in ('day', 'week', 'month'):
        view = 'month'
    mode = (request.args.get('mode') or '').strip()
    if mode not in ('view', 'edit'):
        mode = 'edit' if can_plan else 'view'
    if not can_plan:
        mode = 'view'

    focus_raw = (request.args.get('focus') or '').strip()
    focus = None
    if focus_raw:
        try:
            focus = datetime.strptime(focus_raw, '%Y-%m-%d').date()
        except ValueError:
            focus = None
    if focus is None:
        today = date.today()
        if roster.year == today.year and roster.month == today.month:
            focus = today
        else:
            focus = roster.month_start

    editable = can_plan and mode == 'edit'
    ctx = _table_context(
        roster, view=view, focus=focus, editable=editable, show_person_stats=True
    )
    ctx['editor_mode'] = mode
    ctx.update(_pager_urls(roster, view, focus, mode=mode))
    ctx.update(_nav_context('team', roster.team_id))
    return render_template('duty_roster/team_view.html', **ctx)


@duty_roster_bp.route('/team/<int:roster_id>/publish', methods=['POST'])
@login_required
@check_module_access(MODULE_KEY)
def team_publish(roster_id):
    blocked = _team_surface_guard()
    if blocked:
        return blocked
    roster = _get_roster_or_404(roster_id)
    if not can_plan_team(current_user, roster.team_id):
        return _denied()
    action = (request.form.get('action') or 'publish').strip()
    roster.is_published = action != 'unpublish'
    roster.updated_at = datetime.utcnow()
    db.session.commit()
    if roster.is_published:
        flash(translate('duty_roster.flash.published'), 'success')
    else:
        flash(translate('duty_roster.flash.unpublished'), 'info')
    return redirect(url_for('duty_roster.team_view', roster_id=roster.id))


@duty_roster_bp.route('/team/<int:roster_id>/delete', methods=['POST'])
@login_required
@check_module_access(MODULE_KEY)
def team_delete(roster_id):
    blocked = _team_surface_guard()
    if blocked:
        return blocked
    roster = _get_roster_or_404(roster_id)
    if not can_plan_team(current_user, roster.team_id):
        return _denied()
    team_id = roster.team_id
    release_vacation_days_for_deleted_entries(roster)
    db.session.delete(roster)
    db.session.commit()
    flash(translate('duty_roster.flash.roster_deleted'), 'success')
    return redirect(url_for('duty_roster.team_index', team_id=team_id))


@duty_roster_bp.route('/team/<int:roster_id>/day/<int:day_id>', methods=['POST'])
@login_required
@check_module_access(MODULE_KEY)
def team_update_day(roster_id, day_id):
    blocked = _team_surface_guard(as_json=True)
    if blocked:
        return blocked
    roster = _get_roster_or_404(roster_id)
    if not can_plan_team(current_user, roster.team_id):
        return jsonify({
            'ok': False,
            'error': 'denied',
            'message': translate('duty_roster.flash.cell_denied'),
        }), 403
    day = DutyRosterDay.query.filter_by(id=day_id, roster_id=roster.id).first_or_404()
    if 'whats_happening' in request.form:
        day.whats_happening = (request.form.get('whats_happening') or '').strip()[:500] or None
    if 'row_color' in request.form:
        color = (request.form.get('row_color') or '').strip()
        if color and not _HEX_COLOR_RE.match(color):
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.best == 'application/json':
                return jsonify({
                    'ok': False,
                    'error': 'invalid_color',
                    'message': translate('duty_roster.flash.access_denied'),
                }), 400
            flash(translate('duty_roster.flash.access_denied'), 'danger')
            return redirect(url_for('duty_roster.team_view', roster_id=roster.id))
        day.row_color = color or None
    roster.updated_at = datetime.utcnow()
    db.session.flush()
    push_day_to_peer_rosters(roster, day.date)
    db.session.commit()
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.best == 'application/json':
        return jsonify({'ok': True})
    return redirect(url_for('duty_roster.team_view', roster_id=roster.id))


@duty_roster_bp.route('/team/<int:roster_id>/cell', methods=['POST'])
@login_required
@check_module_access(MODULE_KEY)
def team_update_cell(roster_id):
    blocked = _team_surface_guard(as_json=True)
    if blocked:
        return blocked
    roster = _get_roster_or_404(roster_id)
    if not can_plan_team(current_user, roster.team_id):
        return jsonify({
            'ok': False,
            'error': 'denied',
            'message': translate('duty_roster.flash.cell_denied'),
        }), 403

    day_id = _parse_int(request.form.get('day_id'))
    column_id = _parse_int(request.form.get('column_id'))
    raw = request.form.get('value', '')

    day = DutyRosterDay.query.filter_by(id=day_id, roster_id=roster.id).first()
    col = DutyRosterColumn.query.filter_by(id=column_id, roster_id=roster.id).first()
    if not day or not col:
        return jsonify({
            'ok': False,
            'error': 'not_found',
            'message': translate('duty_roster.flash.cell_not_found'),
        }), 404
    if not column_active_on(col, day.date):
        return jsonify({
            'ok': False,
            'error': 'inactive',
            'message': translate('duty_roster.flash.cell_inactive'),
        }), 400

    parsed = parse_cell_value(raw, day_date=day.date)
    entry = DutyRosterEntry.query.filter_by(day_id=day.id, column_id=col.id).first()
    old_vac_days = entry.vacation_days_value() if entry else 0.0

    if parsed.get('clear'):
        new_vac_days = 0.0
        if entry:
            db.session.delete(entry)
            entry = None
        display = ''
        hours = 0.0
    else:
        if not entry:
            entry = DutyRosterEntry(day_id=day.id, column_id=col.id)
            db.session.add(entry)
        entry.entry_type = parsed['entry_type']
        entry.label = parsed.get('label')
        entry.hours_value = parsed.get('hours_value')
        entry.start_time = parsed.get('start_time')
        entry.end_time = parsed.get('end_time')
        entry.ends_next_day = bool(parsed.get('ends_next_day'))
        display = entry.display_text()
        hours = entry.duration_hours()
        new_vac_days = entry.vacation_days_value()

    today = date.today()
    vacation_remaining = adjust_vacation_days_for_entry_change(
        roster.team_id,
        col.user_id,
        old_days=old_vac_days,
        new_days=new_vac_days,
        year=day.date.year,
        as_of=today,
    )

    roster.updated_at = datetime.utcnow()
    db.session.flush()
    push_day_to_peer_rosters(roster, day.date)
    db.session.commit()

    week_hours = planned_hours_for_column(roster, col.id, week=day.iso_week)
    overtime_ytd = None
    cell_diff = None
    cell_diff_details = None
    if col.user_id:
        stats_ref = (
            roster.month_end
            if ((roster.year, roster.month) < (today.year, today.month) or roster.year > today.year)
            else today
        )
        col_stats = person_stats_for_team(
            roster.team_id,
            col.user_id,
            stats_ref,
            vacation_year=roster.year,
            vacation_as_of=today,
        )
        overtime_ytd = col_stats.get('overtime_ytd')
        vacation_remaining = col_stats.get('vacation_days_remaining')
        time_entries = (
            DutyTimeEntry.query.filter_by(
                user_id=col.user_id,
                team_id=roster.team_id,
                date=day.date,
                entry_type=TIME_ENTRY_WORK,
            )
            .order_by(DutyTimeEntry.start_time.asc(), DutyTimeEntry.id.asc())
            .all()
        )
        ist_hours = sum(te.duration_hours() for te in time_entries) if time_entries else None
        cell_diff = _cell_diff_for_day(entry, ist_hours)
        cell_diff_details = _format_cell_diff_details(day, col, entry, time_entries, cell_diff)
    return jsonify({
        'ok': True,
        'display': display,
        'week_hours': week_hours,
        'column_id': col.id,
        'week': day.iso_week,
        'vacation_remaining': vacation_remaining,
        'overtime_ytd': overtime_ytd,
        'cell_diff': cell_diff,
        'cell_diff_details': cell_diff_details,
    })


def _column_redirect(roster: DutyRoster):
    """Nach Spalten-Aktionen zurück zu Einstellungen (mit Plan) oder Plan-Ansicht."""
    if (request.form.get('return_to') or '').strip() == 'settings':
        return redirect(url_for(
            'duty_roster.team_settings',
            team_id=roster.team_id,
            roster_id=roster.id,
        ))
    return redirect(url_for('duty_roster.team_view', roster_id=roster.id))


@duty_roster_bp.route('/team/<int:roster_id>/columns', methods=['POST'])
@login_required
@check_module_access(MODULE_KEY)
def team_add_column(roster_id):
    blocked = _team_surface_guard()
    if blocked:
        return blocked
    roster = _get_roster_or_404(roster_id)
    if not can_plan_team(current_user, roster.team_id):
        return _denied()

    user_id = _parse_int(request.form.get('user_id'))
    external_name = (request.form.get('external_name') or '').strip()[:120]

    max_order = max((c.sort_order for c in roster.columns), default=-1)
    if user_id:
        if DutyRosterColumn.query.filter_by(roster_id=roster.id, user_id=user_id).first():
            flash(translate('duty_roster.flash.column_exists'), 'warning')
            return _column_redirect(roster)
        if not TeamMember.query.filter_by(team_id=roster.team_id, user_id=user_id).first():
            flash(translate('duty_roster.flash.not_member'), 'danger')
            return _column_redirect(roster)
        col = DutyRosterColumn(
            roster_id=roster.id,
            user_id=user_id,
            sort_order=max_order + 1,
            show_in_plan=True,
        )
    elif external_name:
        col = DutyRosterColumn(
            roster_id=roster.id,
            external_name=external_name,
            sort_order=max_order + 1,
            show_in_plan=True,
        )
    else:
        flash(translate('duty_roster.flash.column_required'), 'danger')
        return _column_redirect(roster)

    db.session.add(col)
    db.session.commit()
    flash(translate('duty_roster.flash.column_added'), 'success')
    return _column_redirect(roster)


@duty_roster_bp.route('/team/<int:roster_id>/columns/<int:column_id>/toggle', methods=['POST'])
@login_required
@check_module_access(MODULE_KEY)
def team_toggle_column(roster_id, column_id):
    blocked = _team_surface_guard()
    if blocked:
        return blocked
    roster = _get_roster_or_404(roster_id)
    if not can_plan_team(current_user, roster.team_id):
        return _denied()
    col = DutyRosterColumn.query.filter_by(id=column_id, roster_id=roster.id).first_or_404()
    col.show_in_plan = not col.show_in_plan
    db.session.commit()
    return _column_redirect(roster)


@duty_roster_bp.route('/team/<int:roster_id>/columns/<int:column_id>/delete', methods=['POST'])
@login_required
@check_module_access(MODULE_KEY)
def team_delete_column(roster_id, column_id):
    blocked = _team_surface_guard()
    if blocked:
        return blocked
    roster = _get_roster_or_404(roster_id)
    if not can_plan_team(current_user, roster.team_id):
        return _denied()
    col = DutyRosterColumn.query.filter_by(id=column_id, roster_id=roster.id).first_or_404()
    release_vacation_days_for_deleted_entries(roster, column_id=col.id)
    db.session.delete(col)
    db.session.commit()
    flash(translate('duty_roster.flash.column_deleted'), 'success')
    return _column_redirect(roster)

@duty_roster_bp.route('/team/<int:roster_id>/pdf')
@login_required
@check_module_access(MODULE_KEY)
def team_pdf(roster_id):
    blocked = _team_surface_guard()
    if blocked:
        return blocked
    roster = _get_roster_or_404(roster_id)
    if not can_view_team_roster(current_user, roster.team_id) and not can_plan_team(current_user, roster.team_id):
        return _denied()
    buf = generate_duty_roster_pdf(roster)
    filename = f'dienstplan_{roster.year}-{roster.month:02d}.pdf'
    return _send_pdf_no_cache(buf, filename)


# ---------------------------------------------------------------------------
# Team settings (Stammdaten + Planner)
# ---------------------------------------------------------------------------

def _parse_date_field(raw):
    raw = (raw or '').strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, '%Y-%m-%d').date()
    except ValueError:
        return None


@duty_roster_bp.route('/team/<int:team_id>/settings', methods=['GET', 'POST'])
@login_required
@check_module_access(MODULE_KEY)
def team_settings(team_id):
    blocked = _team_surface_guard()
    if blocked:
        return blocked
    blocked = _schema_guard('duty_roster.team_index', team_id=team_id)
    if blocked:
        return blocked
    if not can_plan_team(current_user, team_id):
        return _denied()
    team = Team.query.get_or_404(team_id)
    members = (
        TeamMember.query.options(joinedload(TeamMember.user))
        .filter_by(team_id=team_id)
        .join(User, User.id == TeamMember.user_id)
        .order_by(User.first_name, User.last_name)
        .all()
    )
    get_or_create_person_configs(team_id)
    db.session.commit()

    today_date = date.today()
    today_year = today_date.year
    raw_year = request.form.get('year') if request.method == 'POST' else request.args.get('year')
    selected_year = _parse_int(raw_year, today_year)
    if not selected_year or selected_year < 2000 or selected_year > 2100:
        selected_year = today_year
    raw_month = request.form.get('month') if request.method == 'POST' else request.args.get('month')
    selected_month = _parse_int(raw_month, today_date.month)
    if not selected_month or selected_month < 1 or selected_month > 12:
        selected_month = today_date.month
    effective_month_date = date(selected_year, selected_month, 1)
    prev_year = selected_year - 1

    raw_roster_id = request.form.get('roster_id') if request.method == 'POST' else request.args.get('roster_id')
    back_roster_id = _parse_int(raw_roster_id)
    if back_roster_id and not DutyRoster.query.filter_by(id=back_roster_id, team_id=team_id).first():
        back_roster_id = None
    raw_next = ((request.form.get('next') if request.method == 'POST' else request.args.get('next')) or '').strip()
    parsed_next = urlsplit(raw_next) if raw_next else None
    next_url = (
        raw_next
        if (
            raw_next.startswith('/')
            and not raw_next.startswith(('//', '/\\'))
            and '\\' not in raw_next
            and parsed_next is not None
            and not parsed_next.scheme
            and not parsed_next.netloc
        )
        else None
    )
    back_url = (
        next_url
        or (url_for('duty_roster.team_view', roster_id=back_roster_id) if back_roster_id else url_for('duty_roster.team_index', team_id=team_id))
    )

    if request.method == 'POST':
        action = (request.form.get('action') or 'save_configs').strip()
        is_ajax = (
            request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            or request.accept_mimetypes.best == 'application/json'
        )
        redirect_hash = ''
        any_ext_deleted = False
        if action == 'save_configs':
            for m in members:
                cfg = ensure_person_config(team_id, m.user_id)
                prefix = f'user_{m.user_id}_'
                soll = _parse_float(request.form.get(prefix + 'soll'))
                overtime_adj = _parse_float(request.form.get(prefix + 'overtime_adj'), 0.0)
                available = request.form.get(prefix + 'available') == 'on'
                old_soll = get_weekly_soll_for_date(team_id, m.user_id, effective_month_date, cfg=cfg)
                record_weekly_soll_change(
                    team_id,
                    m.user_id,
                    soll,
                    effective_date=effective_month_date,
                    previous_soll=old_soll,
                )
                if effective_month_date <= today_date.replace(day=1):
                    cfg.weekly_hours_soll = soll
                overtime_adj_val = round(overtime_adj if overtime_adj is not None else 0.0, 2)
                if (prefix + 'overtime_adj') in request.form:
                    ot_row = ensure_person_overtime_year(
                        team_id,
                        m.user_id,
                        selected_year,
                        seed_from_legacy=False,
                    )
                    ot_row.overtime_adjustment = overtime_adj_val
                    if selected_year == today_year:
                        cfg.overtime_adjustment = overtime_adj_val
                cfg.available_for_roster = available
                cfg.valid_from = _parse_date_field(request.form.get(prefix + 'from'))
                cfg.valid_until = _parse_date_field(request.form.get(prefix + 'until'))

                # Abwärtskompatibel: falls Urlaubsfelder im selben Formular mitgesendet wurden
                if (
                    (prefix + 'vac_total') in request.form
                    or (prefix + 'vac_used') in request.form
                    or (prefix + 'vac_carryover') in request.form
                ):
                    vac_total = _parse_float(request.form.get(prefix + 'vac_total'))
                    if vac_total is not None:
                        vac_total = max(0.0, vac_total)
                    vac_carryover = max(0.0, _parse_float(request.form.get(prefix + 'vac_carryover'), 0.0) or 0.0)
                    vac_used = max(0.0, _parse_float(request.form.get(prefix + 'vac_used'), 0.0) or 0.0)
                    vac_row = ensure_person_vacation_year(
                        team_id, m.user_id, selected_year, seed_from_legacy=False
                    )
                    vac_row.vacation_days_total = vac_total
                    vac_row.vacation_days_carryover = round(vac_carryover, 2)
                    vac_row.vacation_days_used = round(vac_used, 2)
                    if selected_year == today_year:
                        cfg.vacation_days_total = vac_total
                        cfg.vacation_days_used = vac_row.vacation_days_used
            for ext in DutyExternalPerson.query.filter_by(team_id=team_id).all():
                prefix = f'ext_{ext.id}_'
                if request.form.get(prefix + 'delete') == 'on':
                    db.session.delete(ext)
                    any_ext_deleted = True
                    continue
                name = (request.form.get(prefix + 'name') or '').strip()[:120]
                if name:
                    ext.name = name
                ext.weekly_hours_soll = _parse_float(request.form.get(prefix + 'soll'))
                ext.valid_from = _parse_date_field(request.form.get(prefix + 'from'))
                ext.valid_until = _parse_date_field(request.form.get(prefix + 'until'))
                ext.is_active = request.form.get(prefix + 'active') == 'on'
            db.session.commit()
            if is_ajax:
                return jsonify({'ok': True, 'full_reload': any_ext_deleted})
            flash(translate('duty_roster.flash.settings_saved'), 'success')
        elif action == 'save_vacation':
            team_vac_year = ensure_team_vacation_year(team_id, selected_year)
            team_vac_year.carryover_deadline = _parse_date_field(
                request.form.get('carryover_deadline')
            )
            for m in members:
                prefix = f'user_{m.user_id}_'
                vac_total = _parse_float(request.form.get(prefix + 'vac_total'))
                if vac_total is not None:
                    vac_total = max(0.0, vac_total)
                vac_carryover = max(0.0, _parse_float(request.form.get(prefix + 'vac_carryover'), 0.0) or 0.0)
                vac_used = max(0.0, _parse_float(request.form.get(prefix + 'vac_used'), 0.0) or 0.0)
                vac_deadline_override = _parse_date_field(
                    request.form.get(prefix + 'vac_carryover_deadline')
                )
                vac_row = ensure_person_vacation_year(
                    team_id, m.user_id, selected_year, seed_from_legacy=False
                )
                vac_row.vacation_days_total = vac_total
                vac_row.vacation_days_carryover = round(vac_carryover, 2)
                vac_row.carryover_deadline_override = vac_deadline_override
                vac_row.vacation_days_used = round(vac_used, 2)
                if selected_year == today_year:
                    cfg = ensure_person_config(team_id, m.user_id)
                    cfg.vacation_days_total = vac_total
                    cfg.vacation_days_used = vac_row.vacation_days_used
            db.session.commit()
            if is_ajax:
                return jsonify({'ok': True})
            flash(translate('duty_roster.flash.vacation_saved', year=selected_year), 'success')
            redirect_hash = '#dutyVacationPanel'
        elif action == 'carryover_from_prev_year':
            existing_cfgs = {
                c.user_id: c
                for c in DutyPersonConfig.query.filter_by(team_id=team_id).all()
            }
            carried_count = 0
            for m in members:
                prev_sum = get_person_vacation_summary(
                    team_id,
                    m.user_id,
                    prev_year,
                    cfg=existing_cfgs.get(m.user_id),
                    allow_legacy_fallback=(prev_year == today_year),
                )
                if prev_sum['remaining'] is None:
                    continue
                vac_row = ensure_person_vacation_year(
                    team_id,
                    m.user_id,
                    selected_year,
                    seed_from_legacy=False,
                )
                if vac_row.vacation_days_total is None and prev_sum.get('total') is not None:
                    vac_row.vacation_days_total = float(prev_sum['total'])
                vac_row.vacation_days_carryover = round(max(0.0, float(prev_sum['remaining'])), 2)
                carried_count += 1
            db.session.commit()
            if carried_count > 0:
                flash(
                    translate(
                        'duty_roster.flash.carryover_applied',
                        prev_year=prev_year,
                        year=selected_year,
                    ),
                    'success',
                )
            else:
                flash(
                    translate('duty_roster.flash.carryover_none', prev_year=prev_year),
                    'info',
                )
            redirect_hash = '#dutyVacationPanel'
        elif action == 'save_overtime':
            for m in members:
                prefix = f'user_{m.user_id}_'
                ot_carryover = _parse_float(request.form.get(prefix + 'ot_carryover'), 0.0)
                ot_adj = _parse_float(request.form.get(prefix + 'ot_adj'), 0.0)
                ot_row = ensure_person_overtime_year(
                    team_id, m.user_id, selected_year, seed_from_legacy=False
                )
                ot_row.overtime_hours_carryover = round(ot_carryover if ot_carryover is not None else 0.0, 2)
                ot_row.overtime_adjustment = round(ot_adj if ot_adj is not None else 0.0, 2)
                if selected_year == today_year:
                    cfg = ensure_person_config(team_id, m.user_id)
                    cfg.overtime_adjustment = ot_row.overtime_adjustment
            db.session.commit()
            if is_ajax:
                return jsonify({'ok': True})
            flash(translate('duty_roster.flash.overtime_saved', year=selected_year), 'success')
            redirect_hash = '#dutyOvertimePanel'
        elif action == 'carryover_overtime_from_prev_year':
            existing_cfgs = {
                c.user_id: c
                for c in DutyPersonConfig.query.filter_by(team_id=team_id).all()
            }
            carried_count = 0
            for m in members:
                prev_ot = get_person_overtime_summary(
                    team_id,
                    m.user_id,
                    prev_year,
                    cfg=existing_cfgs.get(m.user_id),
                    allow_legacy_fallback=(prev_year == today_year),
                    as_of=(today_date if prev_year == today_year else date(prev_year, 12, 31)),
                )
                if prev_ot['total'] is None:
                    continue
                ot_row = ensure_person_overtime_year(
                    team_id,
                    m.user_id,
                    selected_year,
                    seed_from_legacy=False,
                )
                ot_row.overtime_hours_carryover = round(float(prev_ot['total']), 2)
                carried_count += 1
            db.session.commit()
            if carried_count > 0:
                flash(
                    translate(
                        'duty_roster.flash.overtime_carryover_applied',
                        prev_year=prev_year,
                        year=selected_year,
                    ),
                    'success',
                )
            else:
                flash(
                    translate('duty_roster.flash.overtime_carryover_none', prev_year=prev_year),
                    'info',
                )
            redirect_hash = '#dutyOvertimePanel'
        elif action == 'reset_overtime_carryover':
            member_user_ids = [m.user_id for m in members]
            if member_user_ids:
                DutyPersonOvertimeYear.query.filter(
                    DutyPersonOvertimeYear.team_id == team_id,
                    DutyPersonOvertimeYear.user_id.in_(member_user_ids),
                    DutyPersonOvertimeYear.year == selected_year,
                ).update({DutyPersonOvertimeYear.overtime_hours_carryover: 0.0}, synchronize_session=False)
            db.session.commit()
            flash(translate('duty_roster.flash.overtime_carryover_reset', year=selected_year), 'info')
            redirect_hash = '#dutyOvertimePanel'
        elif action == 'add_external':
            name = (request.form.get('external_name') or '').strip()[:120]
            if name:
                max_order = max(
                    (e.sort_order for e in DutyExternalPerson.query.filter_by(team_id=team_id).all()),
                    default=-1,
                )
                db.session.add(DutyExternalPerson(
                    team_id=team_id,
                    name=name,
                    weekly_hours_soll=_parse_float(request.form.get('external_soll')),
                    valid_from=_parse_date_field(request.form.get('external_from')),
                    valid_until=_parse_date_field(request.form.get('external_until')),
                    sort_order=max_order + 1,
                    is_active=True,
                ))
                db.session.commit()
                flash(translate('duty_roster.flash.column_added'), 'success')
            else:
                flash(translate('duty_roster.flash.column_required'), 'danger')
        elif action == 'add_planner':
            uid = _parse_int(request.form.get('planner_user_id'))
            if uid and TeamMember.query.filter_by(team_id=team_id, user_id=uid).first():
                if not DutyRosterPlanner.query.filter_by(team_id=team_id, user_id=uid).first():
                    db.session.add(DutyRosterPlanner(team_id=team_id, user_id=uid))
                    db.session.commit()
                    flash(translate('duty_roster.flash.planner_added'), 'success')
        elif action == 'remove_planner':
            uid = _parse_int(request.form.get('planner_user_id'))
            row = DutyRosterPlanner.query.filter_by(team_id=team_id, user_id=uid).first()
            if row:
                db.session.delete(row)
                db.session.commit()
                flash(translate('duty_roster.flash.planner_removed'), 'info')
        return redirect(
            url_for(
                'duty_roster.team_settings',
                team_id=team_id,
                year=selected_year,
                month=selected_month,
                roster_id=back_roster_id,
                next=next_url,
            )
            + redirect_hash
        )

    configs = {
        c.user_id: c
        for c in DutyPersonConfig.query.filter_by(team_id=team_id).all()
    }
    effective_solls = {
        m.user_id: get_weekly_soll_for_date(
            team_id, m.user_id, effective_month_date, cfg=configs.get(m.user_id)
        )
        for m in members
    }
    externals = (
        DutyExternalPerson.query.filter_by(team_id=team_id)
        .order_by(DutyExternalPerson.sort_order, DutyExternalPerson.name)
        .all()
    )
    planners = (
        DutyRosterPlanner.query.options(joinedload(DutyRosterPlanner.user))
        .filter_by(team_id=team_id)
        .all()
    )
    planner_ids = {p.user_id for p in planners}
    today = date.today()
    selected_stats_ref = today if selected_year == today_year else date(selected_year, 12, 31)
    prev_stats_ref = today if prev_year == today_year else date(prev_year, 12, 31)
    stats = {
        m.user_id: person_stats_for_team(
            team_id,
            m.user_id,
            selected_stats_ref,
            vacation_year=selected_year,
            vacation_as_of=today,
        )
        for m in members
    }
    vacation_years = get_team_vacation_years(team_id, selected_year)
    team_carryover_deadline = get_team_carryover_deadline(team_id, selected_year)
    prev_team_carryover_deadline = get_team_carryover_deadline(team_id, prev_year)
    vacation_summaries = {
        m.user_id: get_person_vacation_summary(
            team_id,
            m.user_id,
            selected_year,
            cfg=configs.get(m.user_id),
            allow_legacy_fallback=(selected_year == today_year),
            as_of=today,
            team_deadline=team_carryover_deadline,
        )
        for m in members
    }
    prev_vacation_summaries = {
        m.user_id: get_person_vacation_summary(
            team_id,
            m.user_id,
            prev_year,
            cfg=configs.get(m.user_id),
            allow_legacy_fallback=(prev_year == today_year),
            as_of=today,
            team_deadline=prev_team_carryover_deadline,
        )
        for m in members
    }
    has_prev_year_carryover_data = any(
        v['remaining'] is not None for v in prev_vacation_summaries.values()
    )
    overtime_summaries = {
        m.user_id: get_person_overtime_summary(
            team_id,
            m.user_id,
            selected_year,
            cfg=configs.get(m.user_id),
            allow_legacy_fallback=(selected_year == today_year),
            as_of=selected_stats_ref,
        )
        for m in members
    }
    prev_overtime_summaries = {
        m.user_id: get_person_overtime_summary(
            team_id,
            m.user_id,
            prev_year,
            cfg=configs.get(m.user_id),
            allow_legacy_fallback=(prev_year == today_year),
            as_of=prev_stats_ref,
        )
        for m in members
    }
    has_prev_year_overtime_data = any(
        v['total'] is not None for v in prev_overtime_summaries.values()
    )
    has_overtime_carryover = any(
        abs(float(v.get('carryover') or 0.0)) > 0.0 for v in overtime_summaries.values()
    )

    return render_template(
        'duty_roster/team_settings.html',
        team=team,
        members=members,
        configs=configs,
        effective_solls=effective_solls,
        externals=externals,
        planners=planners,
        planner_ids=planner_ids,
        stats=stats,
        selected_year=selected_year,
        selected_month=selected_month,
        prev_year=prev_year,
        back_url=back_url,
        back_roster_id=back_roster_id,
        next_url=next_url,
        today_iso=today.isoformat(),
        current_month_label=f'{MONTH_NAMES_DE[selected_month - 1]} {selected_year}',
        vacation_years=vacation_years,
        team_carryover_deadline=team_carryover_deadline,
        vacation_summaries=vacation_summaries,
        prev_vacation_summaries=prev_vacation_summaries,
        has_prev_year_carryover_data=has_prev_year_carryover_data,
        overtime_summaries=overtime_summaries,
        prev_overtime_summaries=prev_overtime_summaries,
        has_prev_year_overtime_data=has_prev_year_overtime_data,
        has_overtime_carryover=has_overtime_carryover,
        **_nav_context('team', team_id),
    )


# ---------------------------------------------------------------------------
# Public surface
# ---------------------------------------------------------------------------

@duty_roster_bp.route('/public')
@login_required
@check_module_access(MODULE_KEY)
def public_index():
    if not _module_on() or not is_global_public_enabled() or not user_may_access_public(current_user):
        return _denied()

    q = DutyRoster.query.filter_by(is_published=True)
    team_id = _parse_int(request.args.get('team_id'))
    if team_id:
        q = q.filter_by(team_id=team_id)
    rosters = q.order_by(DutyRoster.year.desc(), DutyRoster.month.desc()).all()
    teams = Team.query.order_by(Team.name).all()
    return render_template(
        'duty_roster/public_index.html',
        rosters=rosters,
        teams=teams,
        filter_team_id=team_id,
        **_nav_context('public', team_id),
    )


@duty_roster_bp.route('/public/<int:roster_id>')
@login_required
@check_module_access(MODULE_KEY)
def public_view(roster_id):
    if not _module_on() or not is_global_public_enabled():
        return _denied()
    roster = _get_roster_or_404(roster_id)
    if not can_view_published_roster(current_user, roster):
        return _denied('duty_roster.public_index')

    view = (request.args.get('view') or 'month').strip()
    if view not in ('day', 'week', 'month'):
        view = 'month'
    focus_raw = (request.args.get('focus') or '').strip()
    focus = None
    if focus_raw:
        try:
            focus = datetime.strptime(focus_raw, '%Y-%m-%d').date()
        except ValueError:
            focus = roster.month_start
    else:
        focus = roster.month_start

    if pull_boundary_days_from_owners(roster):
        db.session.commit()

    ctx = _table_context(
        roster,
        view=view,
        focus=focus,
        editable=False,
        show_person_stats=False,
        show_time_diffs=False,
    )
    ctx.update(_pager_urls(
        roster, view, focus,
        published_only=True,
        endpoint='duty_roster.public_view',
    ))
    ctx.update(_nav_context('public', roster.team_id))
    return render_template('duty_roster/public_view.html', **ctx)


@duty_roster_bp.route('/public/<int:roster_id>/pdf')
@login_required
@check_module_access(MODULE_KEY)
def public_pdf(roster_id):
    if not _module_on() or not is_global_public_enabled():
        return _denied()
    roster = _get_roster_or_404(roster_id)
    if not can_view_published_roster(current_user, roster):
        return _denied('duty_roster.public_index')
    buf = generate_duty_roster_pdf(roster)
    filename = f'dienstplan_{roster.year}-{roster.month:02d}.pdf'
    return _send_pdf_no_cache(buf, filename)


# ---------------------------------------------------------------------------
# Private surface
# ---------------------------------------------------------------------------

@duty_roster_bp.route('/private')
@login_required
@check_module_access(MODULE_KEY)
def private_index():
    if not _module_on() or not is_global_private_enabled() or not user_may_access_private(current_user):
        return _denied()
    blocked = _schema_guard()
    if blocked:
        return blocked

    today = date.today()
    all_member_teams, visible_teams, is_team_filtered = get_private_visible_teams(current_user)
    visible_team_ids = [t.id for t in visible_teams]
    visible_team_id_set = set(visible_team_ids)

    # Ist-Zeiten (genug Historie für „Vergangen“)
    time_q = DutyTimeEntry.query.filter_by(user_id=current_user.id)
    if is_team_filtered:
        time_q = time_q.filter(
            db.or_(
                DutyTimeEntry.team_id.in_(visible_team_ids),
                DutyTimeEntry.team_id.is_(None),
            )
        )
    time_entries = (
        time_q.order_by(DutyTimeEntry.date.desc(), DutyTimeEntry.id.desc())
        .limit(200)
        .all()
    )
    actual_by_date: dict[date, list] = {}
    for e in time_entries:
        actual_by_date.setdefault(e.date, []).append(e)

    # Geplante Schichten (Vergangenheit + Zukunft), gefiltert nach gewählten Teams
    # Bei Überschneidungen an Monatsgrenzen bevorzugen wir den Eigentümer-Monat.
    my_cols = (
        DutyRosterColumn.query.options(
            joinedload(DutyRosterColumn.roster).selectinload(DutyRoster.days),
            joinedload(DutyRosterColumn.roster).joinedload(DutyRoster.team),
        )
        .filter_by(user_id=current_user.id)
        .all()
    )
    col_ids = [c.id for c in my_cols]
    entries_by_day_col = (
        {
            (e.day_id, e.column_id): e
            for e in DutyRosterEntry.query.filter(DutyRosterEntry.column_id.in_(col_ids)).all()
        }
        if col_ids else {}
    )
    planned_best: dict[tuple[date, int], tuple[bool, dict]] = {}
    for col in my_cols:
        roster = col.roster
        if not roster:
            continue
        if is_team_filtered and roster.team_id not in visible_team_id_set:
            continue
        for day in roster.days:
            e = entries_by_day_col.get((day.id, col.id))
            if not e:
                continue
            is_owner = day.date.year == roster.year and day.date.month == roster.month
            key = (day.date, roster.team_id)
            prev = planned_best.get(key)
            if prev is not None and prev[0] and not is_owner:
                continue
            planned_best[key] = (
                is_owner,
                {
                    'team': roster.team,
                    'roster': roster,
                    'entry': e,
                    'whats_happening': day.whats_happening,
                },
            )

    planned_by_date: dict[date, list] = {}
    for (d, _tid), (_is_owner, payload) in sorted(
        planned_best.items(),
        key=lambda item: (item[0][0], (item[1][1]['team'].name if item[1][1]['team'] else '')),
    ):
        planned_by_date.setdefault(d, []).append(payload)

    visible_team_ids = [t.id for t in visible_teams]
    cfgs_by_team = (
        {
            c.team_id: c
            for c in DutyPersonConfig.query.filter(
                DutyPersonConfig.user_id == current_user.id,
                DutyPersonConfig.team_id.in_(visible_team_ids),
            ).all()
        }
        if visible_team_ids else {}
    )
    overtime_blocks = []
    for team in visible_teams:
        cfg = cfgs_by_team.get(team.id)
        stats = person_stats_for_team(team.id, current_user.id, today)
        overtime_blocks.append({
            'team': team,
            'config': cfg,
            'stats': stats,
        })

    daily_soll_by_team: dict[int, float] = {}
    for block in overtime_blocks:
        tid = block['team'].id if block.get('team') else None
        soll = block['stats'].get('weekly_hours_soll') if block.get('stats') else None
        d_soll = daily_soll_hours(soll)
        if tid is not None and d_soll is not None:
            daily_soll_by_team[tid] = d_soll

    fallback_daily_soll = (
        next(iter(daily_soll_by_team.values()))
        if len(daily_soll_by_team) == 1
        else None
    )

    def _planned_net_for_team(planned_list: list[dict], tid: int | None) -> float | None:
        matched = [
            p for p in planned_list
            if (tid is not None and p.get('team') and p['team'].id == tid)
            or (tid is None and len(planned_list) == 1)
        ]
        total_net = 0.0
        for p in matched:
            net = p['entry'].duration_hours()
            if net > 0:
                total_net += net
        return round(total_net, 4) if total_net > 0 else None

    def _day_row(d: date) -> dict:
        planned = planned_by_date.get(d, [])
        actual = actual_by_date.get(d, [])

        work_buckets: dict[int | None, list[DutyTimeEntry]] = {}
        for e in actual:
            if e.entry_type == TIME_ENTRY_WORK and e.start_time and e.end_time:
                work_buckets.setdefault(e.team_id, []).append(e)

        entry_diffs: dict[int, dict] = {}
        day_diffs: list[dict] = []
        for tid, bucket in work_buckets.items():
            net_sum = sum(e.duration_hours() for e in bucket)
            target = _planned_net_for_team(planned, tid)
            if target is None:
                if tid in daily_soll_by_team:
                    target = daily_soll_by_team[tid]
                elif tid is None and fallback_daily_soll is not None:
                    target = fallback_daily_soll
            if target is None:
                continue
            diff_parts = signed_hours_minutes_parts(net_sum - target)
            if len(bucket) == 1:
                entry_diffs[bucket[0].id] = diff_parts
            else:
                team_obj = bucket[0].team
                day_diffs.append({
                    'team': team_obj,
                    'net_hours': round(net_sum, 2),
                    'diff': diff_parts,
                })

        return {
            'date': d,
            'weekday': WEEKDAY_NAMES_DE[d.weekday()],
            'planned': planned,
            'actual': actual,
            'entry_diffs': entry_diffs,
            'day_diffs': day_diffs,
        }

    all_dates = set(planned_by_date) | set(actual_by_date)
    today_rows = [_day_row(today)] if today in all_dates else []

    future_dates = sorted(d for d in all_dates if d > today)
    past_dates = sorted((d for d in all_dates if d < today), reverse=True)

    summary = private_overview_summary(
        current_user.id,
        visible_team_ids,
        overtime_blocks,
        today,
        is_team_filtered=is_team_filtered,
    )

    breakdown_start = min(past_dates) if past_dates else date(today.year, 1, 1)
    breakdown_start = min(breakdown_start, date(today.year, 1, 1))
    all_weekly_rows = weekly_overtime_breakdown(
        current_user.id,
        breakdown_start,
        today,
        team_ids=visible_team_ids,
        include_unassigned=is_team_filtered,
    )
    weekly_map = {(w['iso_year'], w['iso_week']): w for w in all_weekly_rows}
    weekly_rows = list(reversed([w for w in all_weekly_rows if w['week_end'] >= date(today.year, 1, 1)]))

    total_weekly_soll = None
    soll_vals = [
        float(b['stats']['weekly_hours_soll'])
        for b in overtime_blocks
        if b.get('stats') and b['stats'].get('weekly_hours_soll') is not None
    ]
    if soll_vals:
        total_weekly_soll = round(sum(soll_vals), 2)

    def _build_week_blocks(dates_list: list[date], *, reverse_weeks: bool) -> list[dict]:
        grouped: dict[tuple[int, int], list[date]] = {}
        for d in dates_list:
            iso = d.isocalendar()
            grouped.setdefault((iso[0], iso[1]), []).append(d)
        keys = sorted(grouped.keys(), reverse=reverse_weeks)
        blocks: list[dict] = []
        for iso_year, iso_week in keys:
            w_dates = sorted(grouped[(iso_year, iso_week)])
            week_start = date.fromisocalendar(iso_year, iso_week, 1)
            week_end = week_start + timedelta(days=6)
            day_rows = [_day_row(d) for d in w_dates]
            planned_h = round(
                sum(
                    p['entry'].duration_hours()
                    for dr in day_rows
                    for p in dr['planned']
                ),
                2,
            )
            w_sum = weekly_map.get((iso_year, iso_week))
            if w_sum is None:
                holiday_or_off_days = sum(
                    1
                    for dr in day_rows
                    if any(
                        p['entry'].entry_type in (ENTRY_TYPE_VACATION, 'sick', ENTRY_TYPE_HOLIDAY)
                        for p in dr['planned']
                    )
                    or any(
                        a.entry_type in (TIME_ENTRY_VACATION, TIME_ENTRY_SICK, TIME_ENTRY_HOLIDAY)
                        for a in dr['actual']
                    )
                )
                eff_soll = (
                    round(max(0.0, total_weekly_soll - holiday_or_off_days * (total_weekly_soll / 5.0)), 2)
                    if total_weekly_soll is not None
                    else None
                )
                w_sum = {
                    'iso_year': iso_year,
                    'iso_week': iso_week,
                    'week_start': week_start,
                    'week_end': week_end,
                    'ist_hours': 0.0,
                    'soll_hours': eff_soll,
                    'overtime_hours': None,
                    'is_pending': False,
                }
            blocks.append({
                'iso_year': iso_year,
                'iso_week': iso_week,
                'week_start': week_start,
                'week_end': week_end,
                'days': day_rows,
                'planned_hours': planned_h,
                'summary': w_sum,
            })
        return blocks

    future_week_blocks = _build_week_blocks(future_dates, reverse_weeks=False)
    past_week_blocks = _build_week_blocks(past_dates, reverse_weeks=True)
    today_week_summary = weekly_map.get((today.isocalendar()[0], today.isocalendar()[1]))

    default_team_id = None
    if len(visible_teams) == 1:
        default_team_id = visible_teams[0].id
    elif visible_teams:
        configured_block = next(
            (b for b in overtime_blocks if b['stats'].get('weekly_hours_soll') is not None),
            None,
        )
        default_team_id = configured_block['team'].id if configured_block else visible_teams[0].id

    pdf_period_options: list[dict] = []
    cur_y, cur_m = today.year, today.month
    prev_y, prev_m = shift_year_month(cur_y, cur_m, -1)
    pdf_period_options.append({
        'value': f'{prev_y:04d}-{prev_m:02d}',
        'label': f'{MONTH_NAMES_DE[prev_m - 1]}:{prev_y}',
        'selected': False,
    })
    pdf_period_options.append({
        'value': f'{cur_y:04d}-{cur_m:02d}',
        'label': f'{MONTH_NAMES_DE[cur_m - 1]}:{cur_y}',
        'selected': True,
    })
    for delta in range(2, 24):
        opt_y, opt_m = shift_year_month(cur_y, cur_m, -delta)
        pdf_period_options.append({
            'value': f'{opt_y:04d}-{opt_m:02d}',
            'label': f'{MONTH_NAMES_DE[opt_m - 1]}:{opt_y}',
            'selected': False,
        })

    return render_template(
        'duty_roster/private_index.html',
        today=today,
        month_names=MONTH_NAMES_DE,
        pdf_period_options=pdf_period_options,
        today_rows=today_rows,
        today_week_summary=today_week_summary,
        future_week_blocks=future_week_blocks,
        past_week_blocks=past_week_blocks,
        overtime_blocks=overtime_blocks,
        weekly_rows=weekly_rows,
        summary=summary,
        all_member_teams=all_member_teams,
        visible_teams=visible_teams,
        visible_team_ids=visible_team_ids,
        is_team_filtered=is_team_filtered,
        default_team_id=default_team_id,
        **_nav_context('private'),
    )


@duty_roster_bp.route('/private/pdf', methods=['GET'])
@login_required
@check_module_access(MODULE_KEY)
def private_pdf():
    if not _module_on() or not is_global_private_enabled() or not user_may_access_private(current_user):
        return _denied()
    blocked = _schema_guard('duty_roster.private_index')
    if blocked:
        return blocked

    from calendar import monthrange
    from app.utils.duty_roster_pdf import generate_private_times_pdf

    today = date.today()
    period_raw = (request.args.get('period') or '').strip()
    if period_raw and '-' in period_raw:
        p_parts = period_raw.split('-', 1)
        year = _parse_int(p_parts[0], today.year) or today.year
        month = _parse_int(p_parts[1], today.month) or today.month
    else:
        year = _parse_int(request.args.get('year'), today.year) or today.year
        month = _parse_int(request.args.get('month'), today.month) or today.month
    if month < 1 or month > 12:
        month = today.month
    if year < 2000 or year > 2100:
        year = today.year

    month_start = date(year, month, 1)
    month_end = date(year, month, monthrange(year, month)[1])

    _all_teams, visible_teams, is_team_filtered = get_private_visible_teams(current_user)
    visible_team_ids = [t.id for t in visible_teams]
    visible_team_id_set = set(visible_team_ids)

    my_entries_q = DutyTimeEntry.query.filter(
        DutyTimeEntry.user_id == current_user.id,
        DutyTimeEntry.date >= month_start,
        DutyTimeEntry.date <= month_end,
    )
    if is_team_filtered:
        if visible_team_ids:
            my_entries_q = my_entries_q.filter(
                db.or_(DutyTimeEntry.team_id.in_(visible_team_ids), DutyTimeEntry.team_id.is_(None))
            )
        else:
            my_entries_q = my_entries_q.filter(DutyTimeEntry.team_id.is_(None))
    actual_by_date: dict[date, list[DutyTimeEntry]] = {}
    for e in my_entries_q.order_by(DutyTimeEntry.date.asc(), DutyTimeEntry.start_time.asc(), DutyTimeEntry.id.asc()).all():
        actual_by_date.setdefault(e.date, []).append(e)

    my_cols = (
        DutyRosterColumn.query.options(
            joinedload(DutyRosterColumn.roster).selectinload(DutyRoster.days),
            joinedload(DutyRosterColumn.roster).joinedload(DutyRoster.team),
        )
        .filter_by(user_id=current_user.id)
        .all()
    )
    col_ids = [c.id for c in my_cols]
    entries_by_day_col = (
        {
            (e.day_id, e.column_id): e
            for e in DutyRosterEntry.query.filter(DutyRosterEntry.column_id.in_(col_ids)).all()
        }
        if col_ids else {}
    )
    planned_best: dict[tuple[date, int], tuple[bool, dict]] = {}
    for col in my_cols:
        roster = col.roster
        if not roster:
            continue
        if is_team_filtered and roster.team_id not in visible_team_id_set:
            continue
        for day in roster.days:
            if day.date < month_start or day.date > month_end:
                continue
            e = entries_by_day_col.get((day.id, col.id))
            if not e:
                continue
            is_owner = day.date.year == roster.year and day.date.month == roster.month
            key = (day.date, roster.team_id)
            prev = planned_best.get(key)
            if prev is not None and prev[0] and not is_owner:
                continue
            planned_best[key] = (
                is_owner,
                {'team': roster.team, 'entry': e},
            )

    planned_by_date: dict[date, list[dict]] = {}
    for (d, _tid), (_is_owner, payload) in sorted(planned_best.items(), key=lambda x: x[0][0]):
        planned_by_date.setdefault(d, []).append(payload)

    overtime_blocks = []
    for team in visible_teams:
        stats = person_stats_for_team(team.id, current_user.id, date(year, 12, 31) if year < today.year else today)
        overtime_blocks.append({'team': team, 'stats': stats})

    summary = private_overview_summary(
        current_user.id,
        visible_team_ids,
        overtime_blocks,
        month_end if (year, month) < (today.year, today.month) else today,
        is_team_filtered=is_team_filtered,
    )

    daily_soll_by_team: dict[int, float] = {}
    for block in overtime_blocks:
        tid = block['team'].id if block.get('team') else None
        soll = block['stats'].get('weekly_hours_soll') if block.get('stats') else None
        d_soll = daily_soll_hours(soll)
        if tid is not None and d_soll is not None:
            daily_soll_by_team[tid] = d_soll
    fallback_daily_soll = next(iter(daily_soll_by_team.values())) if len(daily_soll_by_team) == 1 else None

    pdf_rows: list[dict] = []
    month_worked = 0.0
    month_diff_hours = 0.0
    has_month_diff = False
    cur = month_start
    while cur <= month_end:
        planned = planned_by_date.get(cur, [])
        actual = actual_by_date.get(cur, [])

        planned_parts = []
        for p in planned:
            txt = p['entry'].display_text()
            if p.get('team') and len(visible_teams) > 1:
                txt += f" ({p['team'].name})"
            if txt:
                planned_parts.append(txt)

        actual_parts = []
        note_parts = []
        day_net = 0.0
        for e in actual:
            txt = e.display_text()
            if e.entry_type == TIME_ENTRY_WORK and e.start_time and e.end_time:
                net_h = e.duration_hours()
                day_net += net_h
                brk_m = e.break_minutes()
                if brk_m > 0:
                    txt += f' (-{brk_m}m)'
            if txt:
                actual_parts.append(txt)
            if e.note:
                note_parts.append(e.note)
        month_worked += day_net

        diff_text = ''
        if day_net > 0:
            target = sum(p['entry'].duration_hours() for p in planned if p['entry'].duration_hours() > 0)
            if target <= 0:
                target = fallback_daily_soll or 0.0
            if target > 0:
                month_diff_hours += (day_net - target)
                has_month_diff = True
                dp = signed_hours_minutes_parts(day_net - target)
                if dp['total_minutes'] == 0:
                    diff_text = '0'
                else:
                    pref = '+' if dp['sign'] == '+' else '-'
                    diff_text = f"{pref}{dp['hours']}:{dp['minutes']:02d}"

        pdf_rows.append({
            'date': cur,
            'weekday': WEEKDAY_NAMES_DE[cur.weekday()],
            'planned_text': ', '.join(planned_parts),
            'actual_text': ', '.join(actual_parts),
            'net_text': f'{day_net:g}h' if day_net > 0 else '',
            'diff_text': diff_text,
            'note_text': '; '.join(note_parts),
        })
        cur += timedelta(days=1)

    month_ref = month_end if (year, month) < (today.year, today.month) else today
    month_weeks = weekly_overtime_breakdown(
        current_user.id,
        month_start,
        month_ref,
        team_ids=visible_team_ids,
        include_unassigned=is_team_filtered,
    )
    month_ot_vals = [w['overtime_hours'] for w in month_weeks if w['overtime_hours'] is not None]
    if month_ot_vals:
        month_overtime = round(sum(month_ot_vals), 2)
    elif has_month_diff:
        month_overtime = round(month_diff_hours, 2)
    else:
        month_overtime = None

    team_label = ', '.join(t.name for t in visible_teams) if is_team_filtered and visible_teams else None
    buf = generate_private_times_pdf(
        current_user.full_name,
        year,
        month,
        MONTH_NAMES_DE[month - 1],
        pdf_rows,
        month_worked_hours=round(month_worked, 2),
        month_overtime=month_overtime,
        overtime_ytd=summary.get('overtime_ytd'),
        vacation_remaining=summary.get('vacation_days_remaining'),
        sick_days_year=summary.get('sick_days_year', 0),
        team_filter_label=team_label,
    )
    return _send_pdf_no_cache(buf, f'Zeiterfassung_{year}_{month:02d}.pdf')


@duty_roster_bp.route('/private/preferences', methods=['POST'])
@login_required
@check_module_access(MODULE_KEY)
def private_update_preferences():
    if not _module_on() or not is_global_private_enabled() or not user_may_access_private(current_user):
        return _denied()
    blocked = _schema_guard('duty_roster.private_index')
    if blocked:
        return blocked

    member_ids = set(user_team_ids(current_user))
    mode = (request.form.get('team_filter_mode') or 'custom').strip()

    pref = DutyPrivatePreference.query.filter_by(user_id=current_user.id).first()
    if not pref:
        pref = DutyPrivatePreference(user_id=current_user.id)
        db.session.add(pref)

    if mode == 'all':
        pref.set_visible_team_ids(None)
    else:
        chosen: list[int] = []
        for raw in request.form.getlist('team_ids'):
            tid = _parse_int(raw)
            if tid and tid in member_ids and tid not in chosen:
                chosen.append(tid)
        if not chosen or set(chosen) == member_ids:
            pref.set_visible_team_ids(None)
        else:
            pref.set_visible_team_ids(chosen)

    db.session.commit()
    flash(translate('duty_roster.flash.preferences_saved'), 'success')
    return redirect(url_for('duty_roster.private_index'))


@duty_roster_bp.route('/private/entry', methods=['POST'])
@login_required
@check_module_access(MODULE_KEY)
def private_add_entry():
    if not _module_on() or not is_global_private_enabled() or not user_may_access_private(current_user):
        return _denied()

    next_raw = (request.form.get('next') or '').strip()
    parsed_next = urlsplit(next_raw) if next_raw else None
    redirect_target = (
        next_raw
        if (
            next_raw.startswith('/')
            and not next_raw.startswith(('//', '/\\'))
            and '\\' not in next_raw
            and parsed_next is not None
            and not parsed_next.scheme
            and not parsed_next.netloc
        )
        else url_for('duty_roster.private_index')
    )

    date_raw = (request.form.get('date') or '').strip()
    try:
        entry_date = datetime.strptime(date_raw, '%Y-%m-%d').date()
    except ValueError:
        flash(translate('duty_roster.flash.invalid_date'), 'danger')
        return redirect(redirect_target)

    entry_type = (request.form.get('entry_type') or TIME_ENTRY_WORK).strip()
    if entry_type not in (
        TIME_ENTRY_WORK,
        TIME_ENTRY_SICK,
        TIME_ENTRY_VACATION,
        TIME_ENTRY_HOLIDAY,
        TIME_ENTRY_OTHER,
    ):
        entry_type = TIME_ENTRY_WORK

    start = parse_time(request.form.get('start_time', ''))
    end = parse_time(request.form.get('end_time', ''))
    # Ende vor/gleich Start → Folgetag, sonst gleicher Tag (kein Checkbox)
    ends_next = bool(start and end and end <= start)

    note = (request.form.get('note') or '').strip()[:500] or None

    team_ids = user_team_ids(current_user)
    raw_team_id = request.form.get('team_id')
    team_id = _parse_int(raw_team_id)
    if team_id and team_id not in team_ids:
        team_id = None
    if team_id is None and (raw_team_id is None or raw_team_id == ''):
        if raw_team_id is None:
            _all_teams, visible_teams, _filtered = get_private_visible_teams(current_user)
            if len(visible_teams) == 1:
                team_id = visible_teams[0].id
            elif len(team_ids) == 1:
                team_id = team_ids[0]
        elif len(team_ids) == 1:
            team_id = team_ids[0]

    if entry_type == TIME_ENTRY_WORK and (not start or not end):
        flash(translate('duty_roster.flash.times_required'), 'danger')
        return redirect(redirect_target)

    entry = DutyTimeEntry(
        user_id=current_user.id,
        team_id=team_id,
        date=entry_date,
        start_time=start if entry_type == TIME_ENTRY_WORK else None,
        end_time=end if entry_type == TIME_ENTRY_WORK else None,
        ends_next_day=ends_next if entry_type == TIME_ENTRY_WORK else False,
        entry_type=entry_type,
        note=note,
    )
    db.session.add(entry)
    db.session.commit()
    flash(translate('duty_roster.flash.time_saved'), 'success')
    return redirect(redirect_target)


@duty_roster_bp.route('/private/entry/<int:entry_id>/delete', methods=['POST'])
@login_required
@check_module_access(MODULE_KEY)
def private_delete_entry(entry_id):
    if not _module_on() or not is_global_private_enabled() or not user_may_access_private(current_user):
        return _denied()
    entry = DutyTimeEntry.query.get_or_404(entry_id)
    if entry.user_id != current_user.id:
        return _denied('duty_roster.private_index')
    db.session.delete(entry)
    db.session.commit()
    flash(translate('duty_roster.flash.time_deleted'), 'info')
    return redirect(url_for('duty_roster.private_index'))
