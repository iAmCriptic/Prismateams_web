"""Helpers for optional multi-calendar mode (public / personal / team)."""

from sqlalchemy import or_
from sqlalchemy.orm import joinedload

from app import db
from app.models.calendar import Calendar, CalendarEvent, EventParticipant
from app.models.team import Team, TeamMember
from app.models.user import User
from app.utils.system_settings_cache import setting_bool as _setting_bool, setting_exists as _setting_exists

PUBLIC_CALENDAR_NAME = 'Public'
EVENTS_CALENDAR_NAME = 'Veranstaltungen'
PERSONAL_CALENDAR_NAME = 'Mein Kalender'
TEAM_CALENDAR_NAME = 'Team-Kalender'
DEFAULT_PUBLIC_COLOR = '#198754'
DEFAULT_EVENTS_COLOR = '#e85d04'
DEFAULT_IMPORT_COLOR = '#6c757d'
DEFAULT_TEAM_COLOR = '#6f42c1'

PERSONAL_COLORS = (
    '#0d6efd', '#6610f2', '#d63384', '#fd7e14',
    '#20c997', '#0dcaf0', '#ffc107', '#dc3545',
)


def is_calendar_public_enabled():
    from app.utils.module_visibility_settings import is_global_public_enabled
    if not is_global_public_enabled():
        return False
    if _setting_exists('calendar_public_enabled'):
        return _setting_bool('calendar_public_enabled', True)
    return True


def is_calendar_personal_enabled():
    from app.utils.module_visibility_settings import is_global_private_enabled
    if not is_global_private_enabled():
        return False
    if _setting_exists('calendar_personal_enabled'):
        return _setting_bool('calendar_personal_enabled', False)
    return _setting_bool('calendar_multi_enabled', False)


def is_calendar_team_enabled():
    from app.utils.module_visibility_settings import is_global_team_enabled
    if not is_global_team_enabled():
        return False
    return _setting_bool('calendar_team_enabled', False)


def is_calendar_multi_enabled():
    """Sidebar / multi-calendar UI: personal, team, extra public, or Nextcloud calendars."""
    from app.utils.nextcloud_calendar_settings import is_nextcloud_calendar_active
    if is_nextcloud_calendar_active():
        return True
    if is_calendar_personal_enabled() or is_calendar_team_enabled() or is_calendar_public_enabled():
        return True
    try:
        return Calendar.query.filter_by(calendar_type='public').count() > 1
    except Exception:
        return False


def is_calendar_export_enabled():
    return _setting_bool('calendar_export_enabled', True)


def is_calendar_import_enabled():
    return _setting_bool('calendar_import_enabled', True)


def _color_for_user(user_id):
    return PERSONAL_COLORS[int(user_id or 0) % len(PERSONAL_COLORS)]


def user_calendar_team_ids(user):
    if not user or not getattr(user, 'id', None):
        return set()
    return {m.team_id for m in TeamMember.query.filter_by(user_id=user.id).all()}


def _is_team_member(user, team_id):
    if not user or not team_id:
        return False
    return TeamMember.query.filter_by(team_id=team_id, user_id=user.id).first() is not None


def _mark_default(cal):
    if cal and not cal.is_default:
        cal.is_default = True
    return cal


def get_public_calendar():
    cal = Calendar.query.filter_by(calendar_type='public', is_default=True).order_by(Calendar.id.asc()).first()
    if cal:
        return cal
    cal = Calendar.query.filter_by(calendar_type='public').order_by(Calendar.id.asc()).first()
    if cal:
        return _mark_default(cal)
    cal = Calendar(
        name=PUBLIC_CALENDAR_NAME,
        calendar_type='public',
        owner_id=None,
        color=DEFAULT_PUBLIC_COLOR,
        is_default=True,
    )
    db.session.add(cal)
    db.session.flush()
    return cal


def list_public_calendars():
    get_public_calendar()
    return (
        Calendar.query.filter_by(calendar_type='public')
        .order_by(Calendar.is_default.desc(), Calendar.name.asc(), Calendar.id.asc())
        .all()
    )


def get_or_create_events_calendar():
    """Singleton calendar for Events/Booking module entries."""
    cal = Calendar.query.filter_by(calendar_type='events').first()
    if cal:
        return _mark_default(cal)
    cal = Calendar(
        name=EVENTS_CALENDAR_NAME,
        calendar_type='events',
        owner_id=None,
        color=DEFAULT_EVENTS_COLOR,
        is_default=True,
    )
    db.session.add(cal)
    db.session.flush()
    return cal


def target_calendar_id_for_module_events():
    """Calendar for Events/Booking module entries (internal or Nextcloud)."""
    from app.utils.nextcloud_calendar_settings import (
        get_events_internal_calendar_id,
        get_events_nextcloud_url,
        get_events_sync_target,
        is_nextcloud_calendar_active,
    )

    if get_events_sync_target() == 'nextcloud' and is_nextcloud_calendar_active():
        nc_url = get_events_nextcloud_url()
        if nc_url:
            cal = Calendar.query.filter_by(
                storage_backend='nextcloud',
                remote_url=nc_url,
            ).first()
            if cal and not cal.remote_read_only:
                return cal.id
        try:
            from app.utils.nextcloud_calendar_sync import ensure_nextcloud_events_calendar
            nc_cal = ensure_nextcloud_events_calendar()
            if nc_cal:
                return nc_cal.id
        except Exception:
            pass

    internal_id = get_events_internal_calendar_id()
    if internal_id:
        cal = Calendar.query.get(internal_id)
        if cal and getattr(cal, 'storage_backend', 'local') == 'local':
            return cal.id

    if is_calendar_multi_enabled():
        return get_or_create_events_calendar().id
    return get_public_calendar().id


def fold_events_calendar_into_public():
    """Move Veranstaltungen events into Public (when multi-calendar is turned off)."""
    events_cal = Calendar.query.filter_by(calendar_type='events').first()
    if not events_cal:
        return 0
    public = get_public_calendar()
    if events_cal.id == public.id:
        return 0
    updated = (
        CalendarEvent.query
        .filter_by(calendar_id=events_cal.id)
        .update({CalendarEvent.calendar_id: public.id}, synchronize_session=False)
    )
    return updated or 0


def _is_guest_user(user) -> bool:
    return bool(user and getattr(user, 'is_guest', False))


def get_or_create_personal_calendar(user):
    if not user:
        return None
    user_id = user.id if hasattr(user, 'id') else int(user)
    owner = user if hasattr(user, 'is_guest') else User.query.get(user_id)
    if _is_guest_user(owner):
        return None
    cal = (
        Calendar.query.filter_by(calendar_type='personal', owner_id=user_id, is_default=True)
        .order_by(Calendar.id.asc())
        .first()
    )
    if cal:
        return cal
    cal = (
        Calendar.query.filter_by(calendar_type='personal', owner_id=user_id)
        .order_by(Calendar.id.asc())
        .first()
    )
    if cal:
        return _mark_default(cal)
    if not hasattr(owner, 'full_name'):
        owner = User.query.get(user_id)
    name = PERSONAL_CALENDAR_NAME
    if owner and getattr(owner, 'full_name', None):
        name = owner.full_name
    cal = Calendar(
        name=name,
        calendar_type='personal',
        owner_id=user_id,
        color=_color_for_user(user_id),
        is_default=True,
    )
    db.session.add(cal)
    db.session.flush()
    return cal


def _ensure_personal_calendars_for_active_users():
    """Ensure every active non-guest user has a default personal calendar (only fetches missing users)."""
    has_default_subq = (
        db.session.query(Calendar.owner_id)
        .filter(
            Calendar.calendar_type == 'personal',
            Calendar.is_default.is_(True),
            Calendar.owner_id.isnot(None),
        )
        .subquery()
    )
    missing_users = (
        User.query.filter(
            User.is_active.is_(True),
            User.is_guest.is_(False),
            ~User.id.in_(db.session.query(has_default_subq.c.owner_id)),
        )
        .all()
    )
    if not missing_users:
        return
    missing_ids = [u.id for u in missing_users]
    existing_cals = (
        Calendar.query.filter(
            Calendar.calendar_type == 'personal',
            Calendar.owner_id.in_(missing_ids),
        )
        .order_by(Calendar.id.asc())
        .all()
    )
    by_owner = {}
    for cal in existing_cals:
        by_owner.setdefault(cal.owner_id, []).append(cal)
    for u in missing_users:
        cals = by_owner.get(u.id)
        if cals:
            cals[0].is_default = True
        else:
            name = getattr(u, 'full_name', None) or PERSONAL_CALENDAR_NAME
            db.session.add(Calendar(
                name=name,
                calendar_type='personal',
                owner_id=u.id,
                color=_color_for_user(u.id),
                is_default=True,
            ))
    db.session.flush()


def list_personal_calendars(user):
    if not user or _is_guest_user(user):
        return []
    user_id = user.id if hasattr(user, 'id') else int(user)
    if get_or_create_personal_calendar(user) is None:
        return []
    return (
        Calendar.query.filter_by(calendar_type='personal', owner_id=user_id)
        .order_by(Calendar.is_default.desc(), Calendar.name.asc(), Calendar.id.asc())
        .all()
    )


def get_or_create_team_calendar(team, created_by=None):
    if not team or not getattr(team, 'id', None):
        return None
    cals = (
        Calendar.query.filter_by(calendar_type='team', team_id=team.id)
        .order_by(Calendar.is_default.desc(), Calendar.id.asc())
        .all()
    )
    if cals:
        primary = cals[0]
        changed = False
        if not primary.is_default:
            primary.is_default = True
            changed = True
        if primary.name != team.name:
            primary.name = team.name
            changed = True
        if team.color and primary.color != team.color:
            primary.color = team.color
            changed = True
        # Ensure every team gets exactly one calendar: merge any duplicates
        if len(cals) > 1:
            for extra in cals[1:]:
                CalendarEvent.query.filter_by(calendar_id=extra.id).update(
                    {CalendarEvent.calendar_id: primary.id},
                    synchronize_session=False,
                )
                db.session.delete(extra)
            changed = True
        if changed:
            db.session.flush()
        return primary

    cal = Calendar(
        name=team.name or TEAM_CALENDAR_NAME,
        calendar_type='team',
        team_id=team.id,
        owner_id=created_by or team.leader_id,
        color=team.color or DEFAULT_TEAM_COLOR,
        is_default=True,
    )
    db.session.add(cal)
    db.session.flush()
    return cal


def list_team_calendars_for_user(user):
    if not is_calendar_team_enabled():
        return []
    from app.utils.team_module_settings import filter_teams_with_section

    team_ids = list(user_calendar_team_ids(user))
    if not team_ids:
        return []
    teams = Team.query.filter(Team.id.in_(team_ids)).order_by(Team.name.asc()).all()
    teams = filter_teams_with_section(teams, 'calendar')
    if not teams:
        return []
    existing_team_cals = (
        Calendar.query.filter(
            Calendar.calendar_type == 'team',
            Calendar.team_id.in_([t.id for t in teams]),
        )
        .order_by(Calendar.is_default.desc(), Calendar.id.asc())
        .all()
    )
    cals_by_team = {}
    for cal in existing_team_cals:
        cals_by_team.setdefault(cal.team_id, []).append(cal)

    calendars = []
    seen_team_ids = set()
    dirty = False
    for team in teams:
        if team.id in seen_team_ids:
            continue
        seen_team_ids.add(team.id)
        team_cals = cals_by_team.get(team.id, [])
        if len(team_cals) == 1:
            cal = team_cals[0]
            if not cal.is_default:
                cal.is_default = True
                dirty = True
            if cal.name != team.name:
                cal.name = team.name
                dirty = True
            if team.color and cal.color != team.color:
                cal.color = team.color
                dirty = True
            calendars.append(cal)
        else:
            cal = get_or_create_team_calendar(team, created_by=getattr(user, 'id', None))
            if cal:
                calendars.append(cal)
    if dirty:
        db.session.flush()
    return calendars


def ensure_imported_calendar_for_source(source):
    """Ensure a Calendar row exists for a sync source (multi mode)."""
    cal = Calendar.query.filter_by(sync_source_id=source.id).first()
    if cal:
        if cal.name != source.name:
            cal.name = source.name
        return cal
    cal = Calendar(
        name=source.name,
        calendar_type='imported',
        owner_id=source.created_by,
        sync_source_id=source.id,
        color=DEFAULT_IMPORT_COLOR,
        is_default=False,
    )
    db.session.add(cal)
    db.session.flush()
    return cal


def can_view_calendar(user, calendar):
    if not calendar:
        return False
    from app.utils.user_content_access import (
        user_bypasses_content_restrictions,
        user_may_access_private,
        user_may_access_public,
        user_may_access_team,
    )

    ctype = calendar.calendar_type
    if ctype == 'nextcloud':
        from app.utils.nextcloud_calendar_settings import is_nextcloud_calendar_active
        return is_nextcloud_calendar_active()
    if ctype in ('public', 'events', 'room'):
        if not is_calendar_public_enabled():
            return False
        if ctype in ('public', 'room') and user and not user_bypasses_content_restrictions(user):
            if not user_may_access_public(user):
                return False
        return True
    if ctype == 'imported':
        return calendar.owner_id == getattr(user, 'id', None)
    if ctype == 'personal':
        if not is_calendar_personal_enabled():
            return False
        if user and not user_bypasses_content_restrictions(user) and not user_may_access_private(user):
            return False
        if calendar.owner_id == getattr(user, 'id', None):
            return True
        if calendar.owner and not calendar.owner.is_active:
            return False
        return not bool(calendar.hidden_from_others)
    if ctype == 'team':
        if not is_calendar_team_enabled():
            return False
        if user and not user_bypasses_content_restrictions(user) and not user_may_access_team(user):
            return False
        return _is_team_member(user, calendar.team_id)
    return False


def can_create_in_calendar(user, calendar):
    if not calendar or not user:
        return False
    if calendar.calendar_type == 'events':
        return False
    if calendar.calendar_type == 'imported':
        return False
    if calendar.calendar_type == 'nextcloud':
        if _is_guest_user(user):
            return False
        from app.utils.nextcloud_calendar_settings import is_nextcloud_calendar_active
        return is_nextcloud_calendar_active() and not bool(getattr(calendar, 'remote_read_only', False))
    from app.utils.user_content_access import (
        user_bypasses_content_restrictions,
        user_may_access_private,
        user_may_access_public,
        user_may_access_team,
    )
    if calendar.calendar_type == 'public':
        if not is_calendar_public_enabled():
            return False
        if not user_bypasses_content_restrictions(user) and not user_may_access_public(user):
            return False
        return True
    if calendar.calendar_type == 'personal':
        if not is_calendar_personal_enabled() or _is_guest_user(user):
            return False
        if not user_bypasses_content_restrictions(user) and not user_may_access_private(user):
            return False
        return calendar.owner_id == user.id
    if calendar.calendar_type == 'team':
        if not is_calendar_team_enabled():
            return False
        if not user_bypasses_content_restrictions(user) and not user_may_access_team(user):
            return False
        return _is_team_member(user, calendar.team_id)
    return False


def can_manage_calendar(user, calendar):
    """Rename / color / hide / delete extra calendars."""
    if not user or not calendar:
        return False
    if calendar.calendar_type == 'events':
        return False
    if calendar.calendar_type == 'imported':
        return calendar.owner_id == user.id
    if calendar.calendar_type == 'personal':
        return not _is_guest_user(user) and calendar.owner_id == user.id
    if calendar.calendar_type == 'team':
        return _is_team_member(user, calendar.team_id)
    if calendar.calendar_type == 'public':
        return True
    if calendar.calendar_type == 'nextcloud':
        if _is_guest_user(user):
            return False
        from app.utils.nextcloud_calendar_settings import is_nextcloud_calendar_active
        return is_nextcloud_calendar_active() and not bool(getattr(calendar, 'remote_read_only', False))
    return False


def can_delete_calendar_row(user, calendar):
    if not can_manage_calendar(user, calendar):
        return False
    if calendar.calendar_type in ('events', 'team'):
        return False
    if calendar.is_default and calendar.calendar_type in ('personal', 'public'):
        return False
    if calendar.calendar_type in ('imported', 'nextcloud'):
        return True
    return calendar.calendar_type in ('personal', 'public')


def _is_module_managed_calendar_event(event):
    """Termine aus Events-/Booking-Modul — nicht frei über die Kalender-UI änderbar.

    Admins dürfen weiterhin über can_edit_event / can_delete_event.
    Änderungen laufen sonst über Events-/Booking-Modul (Sync schreibt zurück).
    """
    if event is None:
        return False
    cal = getattr(event, 'calendar', None)
    if cal is not None and getattr(cal, 'calendar_type', None) == 'events':
        return True
    if getattr(event, 'booking_request_id', None):
        return True
    event_id = getattr(event, 'id', None)
    if not event_id:
        return False
    try:
        from app.models.event import EventAppointment
        return (
            EventAppointment.query
            .filter_by(calendar_event_id=event_id)
            .first()
            is not None
        )
    except Exception:
        return False


def can_edit_event(user, event):
    cal = event.calendar
    if cal is not None and cal.calendar_type == 'nextcloud':
        if not user or getattr(user, 'is_guest', False):
            return False
        if getattr(cal, 'remote_read_only', False):
            return False
        from app.utils.nextcloud_calendar_settings import is_nextcloud_calendar_active
        return is_nextcloud_calendar_active()
    if _is_module_managed_calendar_event(event):
        return False
    if not is_calendar_multi_enabled():
        return True
    if cal is None:
        return event.created_by == user.id
    if cal.calendar_type == 'public':
        return True
    if cal.calendar_type == 'personal':
        return event.created_by == user.id
    if cal.calendar_type == 'team':
        return _is_team_member(user, cal.team_id)
    return False


def can_delete_event(user, event):
    cal = event.calendar
    if cal is not None and cal.calendar_type == 'nextcloud':
        if not user or getattr(user, 'is_guest', False):
            return False
        if getattr(cal, 'remote_read_only', False):
            return False
        from app.utils.nextcloud_calendar_settings import is_nextcloud_calendar_active
        return is_nextcloud_calendar_active()
    if _is_module_managed_calendar_event(event):
        return False
    if not is_calendar_multi_enabled():
        return False
    if cal is None:
        return event.created_by == user.id
    if cal.calendar_type == 'public':
        return True
    if cal.calendar_type == 'personal':
        return event.created_by == user.id
    if cal.calendar_type == 'team':
        return _is_team_member(user, cal.team_id)
    return False


def parse_calendar_ids_param(raw, default_ids=None):
    if raw is None or str(raw).strip() == '':
        return list(default_ids or [])
    ids = []
    for part in str(raw).split(','):
        part = part.strip()
        if not part:
            continue
        try:
            ids.append(int(part))
        except ValueError:
            continue
    return ids


def event_ids_for_invites(user_id):
    rows = (
        EventParticipant.query
        .filter(
            EventParticipant.user_id == user_id,
            EventParticipant.status.in_(('pending', 'accepted')),
        )
        .with_entities(EventParticipant.event_id)
        .all()
    )
    return {r[0] for r in rows}


def _invite_overlay_event_ids(user, selected_calendar_ids):
    """Invite IDs that may appear when personal is selected.

    Only events on *other personal* calendars — never public/events/imported
    (those must be explicitly selected to avoid the participant leak).
    """
    if not is_calendar_personal_enabled() or _is_guest_user(user):
        return set()
    personal = get_or_create_personal_calendar(user)
    if not personal:
        return set()
    selected = set(selected_calendar_ids or [])
    own_personal_ids = {
        c.id for c in Calendar.query.filter_by(calendar_type='personal', owner_id=user.id).all()
    }
    if not (own_personal_ids & selected) and personal.id not in selected:
        return set()

    invite_ids = event_ids_for_invites(user.id)
    if not invite_ids:
        return set()

    rows = (
        CalendarEvent.query
        .filter(CalendarEvent.id.in_(list(invite_ids)))
        .join(Calendar, CalendarEvent.calendar_id == Calendar.id)
        .filter(
            Calendar.calendar_type == 'personal',
            Calendar.owner_id != user.id,
            Calendar.hidden_from_others.is_(False),
        )
        .with_entities(CalendarEvent.id)
        .all()
    )
    return {r[0] for r in rows}


def filter_events_for_calendars(events, user, selected_calendar_ids):
    """Filter a list of CalendarEvent by selected calendars + invite overlay."""
    if not is_calendar_multi_enabled():
        return list(events)

    selected = set(selected_calendar_ids or [])
    invite_ids = _invite_overlay_event_ids(user, selected)

    result = []
    seen = set()
    for event in events:
        if event.id in seen:
            continue
        cid = event.calendar_id
        if cid in selected:
            result.append(event)
            seen.add(event.id)
        elif event.id in invite_ids:
            result.append(event)
            seen.add(event.id)
    return result


def filter_viewable_calendar_ids(user, calendar_ids):
    """Filter calendar IDs to those the user is allowed to view via can_view_calendar."""
    ids = []
    for raw in (calendar_ids or []):
        try:
            cid = int(raw)
        except (TypeError, ValueError):
            continue
        if cid not in ids:
            ids.append(cid)
    if not ids:
        return []
    cals = {c.id: c for c in Calendar.query.filter(Calendar.id.in_(ids)).all()}
    return [cid for cid in ids if cid in cals and can_view_calendar(user, cals[cid])]


def can_view_event(user, event):
    """Whether the user may view a CalendarEvent (via calendar access or active participation)."""
    if not user or not event:
        return False
    if event.calendar is not None:
        if can_view_calendar(user, event.calendar):
            return True
        part = EventParticipant.query.filter_by(
            event_id=event.id,
            user_id=getattr(user, 'id', None),
        ).first()
        return part is not None and part.status != 'removed'
    if event.created_by == getattr(user, 'id', None):
        return True
    part = EventParticipant.query.filter_by(
        event_id=event.id,
        user_id=getattr(user, 'id', None),
    ).first()
    if part is not None and part.status != 'removed':
        return True
    from app.utils.user_content_access import user_may_access_public
    return is_calendar_public_enabled() and user_may_access_public(user)


def events_query_for_calendars(user, selected_calendar_ids, base_filters=None):
    """Build a CalendarEvent query filtered for multi-calendar selection."""
    q = CalendarEvent.query
    if base_filters:
        for f in base_filters:
            q = q.filter(f)

    if not is_calendar_multi_enabled():
        return q

    had_explicit_selection = bool(selected_calendar_ids)
    selected = filter_viewable_calendar_ids(user, selected_calendar_ids) if had_explicit_selection else []
    if not selected:
        if had_explicit_selection:
            return q.filter(False)
        default = default_calendar_for_user(user)
        selected = [default.id] if default else []

    invite_ids = _invite_overlay_event_ids(user, selected)

    conditions = [CalendarEvent.calendar_id.in_(selected)] if selected else []
    if invite_ids:
        conditions.append(CalendarEvent.id.in_(list(invite_ids)))
    if not conditions:
        return q.filter(False)
    return q.filter(or_(*conditions))


def participations_for_user(event_ids, user_id):
    """One IN() load of EventParticipant rows for a user, keyed by event_id."""
    ids = sorted({int(eid) for eid in (event_ids or []) if eid is not None})
    if not ids or user_id is None:
        return {}
    rows = EventParticipant.query.filter(
        EventParticipant.event_id.in_(ids),
        EventParticipant.user_id == int(user_id),
    ).all()
    return {row.event_id: row for row in rows}


def default_calendar_for_user(user):
    from app.utils.nextcloud_calendar_settings import (
        is_nextcloud_calendar_active,
        is_portal_calendar_active,
    )
    if not is_portal_calendar_active() and is_nextcloud_calendar_active():
        nc = Calendar.query.filter_by(storage_backend='nextcloud', remote_read_only=False).order_by(Calendar.name.asc()).first()
        if nc:
            return nc
    from app.utils.user_content_access import (
        user_may_access_private,
        user_may_access_public,
        user_may_access_team,
    )

    if is_calendar_personal_enabled() and user and not _is_guest_user(user) and user_may_access_private(user):
        personal = get_or_create_personal_calendar(user)
        if personal:
            return personal
    if is_calendar_team_enabled() and user and user_may_access_team(user):
        teams = list_team_calendars_for_user(user)
        if teams:
            return teams[0]
    if is_calendar_public_enabled() and (not user or user_may_access_public(user)):
        return get_public_calendar()
    if is_calendar_personal_enabled() and user and not _is_guest_user(user):
        personal = get_or_create_personal_calendar(user)
        if personal:
            return personal
    if is_calendar_team_enabled() and user:
        teams = list_team_calendars_for_user(user)
        if teams:
            return teams[0]
    if is_calendar_public_enabled():
        return get_public_calendar()
    return get_public_calendar()


def list_writable_calendars(user):
    from app.utils.nextcloud_calendar_settings import (
        is_nextcloud_calendar_active,
        is_portal_calendar_active,
    )
    from app.utils.user_content_access import user_may_access_team, user_may_access_public
    cals = []
    if is_portal_calendar_active():
        if is_calendar_personal_enabled() and user:
            cals.extend(list_personal_calendars(user))
        if is_calendar_team_enabled() and user and user_may_access_team(user):
            cals.extend(list_team_calendars_for_user(user))
        if is_calendar_public_enabled() and (not user or user_may_access_public(user)):
            cals.extend(list_public_calendars())
    if is_nextcloud_calendar_active():
        nc_cals = Calendar.query.filter_by(storage_backend='nextcloud', remote_read_only=False).order_by(Calendar.name.asc()).all()
        cals.extend(nc_cals)
    return [c for c in cals if can_create_in_calendar(user, c)]


def list_sidebar_calendars(user):
    """Ordered calendars for sidebar groups."""
    from app.utils.nextcloud_calendar_settings import (
        is_nextcloud_calendar_active,
        is_portal_calendar_active,
    )
    from app.utils.user_content_access import (
        user_may_access_private,
        user_may_access_public,
        user_may_access_team,
    )

    portal_active = is_portal_calendar_active()
    nc_active = is_nextcloud_calendar_active()

    personal = None
    personals = []
    publics = []
    public = None
    events_cal = None
    teams = []
    rooms = []
    personal_others = []
    imported = []

    if portal_active:
        if is_calendar_personal_enabled() and user and not _is_guest_user(user) and user_may_access_private(user):
            _ensure_personal_calendars_for_active_users()
            personals = list_personal_calendars(user)
            personal = get_or_create_personal_calendar(user)

        allow_public = is_calendar_public_enabled() and (not user or user_may_access_public(user))
        publics = list_public_calendars() if allow_public else []
        public = get_public_calendar() if allow_public else None
        events_cal = get_or_create_events_calendar() if is_calendar_multi_enabled() and allow_public else None
        teams = list_team_calendars_for_user(user) if (is_calendar_team_enabled() and (not user or user_may_access_team(user))) else []
        rooms = Calendar.query.filter_by(calendar_type='room').order_by(Calendar.name.asc()).all() if allow_public else []

        reserved_ids = {c.id for c in personals}
        reserved_ids.update(c.id for c in publics)
        reserved_ids.update(c.id for c in teams)
        if events_cal:
            reserved_ids.add(events_cal.id)
        reserved_ids.update(c.id for c in rooms)

        others_q = Calendar.query.options(
            joinedload(Calendar.owner),
            joinedload(Calendar.team),
        ).filter(
            Calendar.id.notin_(list(reserved_ids) or [0]),
            Calendar.storage_backend == 'local',
        )
        others = others_q.order_by(Calendar.calendar_type.asc(), Calendar.name.asc()).all()
        for cal in others:
            if cal.calendar_type == 'personal':
                if not is_calendar_personal_enabled() or not can_view_calendar(user, cal):
                    continue
                if cal.owner and not cal.owner.is_active:
                    continue
                personal_others.append(cal)
            elif cal.calendar_type == 'imported':
                if can_view_calendar(user, cal):
                    imported.append(cal)
            elif cal.calendar_type == 'team':
                continue
        personal_others.sort(key=lambda c: (calendar_display_name(c, user) or c.name or '').lower())
        imported.sort(key=lambda c: (c.name or '').lower())

    nextcloud_cals = (
        Calendar.query.filter_by(storage_backend='nextcloud').order_by(Calendar.name.asc()).all()
        if nc_active else []
    )

    return {
        'personal': personal,
        'personals': personals,
        'public': public,
        'publics': publics,
        'events': events_cal,
        'teams': teams,
        'rooms': rooms,
        'others': personal_others + imported,
        'nextcloud': nextcloud_cals,
    }


def calendar_display_name(cal, user=None):
    """Human-readable calendar source name for UI."""
    if not cal:
        return ''
    if cal.calendar_type == 'personal':
        if user and cal.owner_id == getattr(user, 'id', None):
            if cal.is_default and (not cal.name or cal.name == getattr(user, 'full_name', None)):
                return PERSONAL_CALENDAR_NAME
            return cal.name or PERSONAL_CALENDAR_NAME
        owner_name = cal.owner.full_name if cal.owner and cal.owner.full_name else (cal.name or PERSONAL_CALENDAR_NAME)
        if cal.is_default:
            return owner_name
        return f'{owner_name} – {cal.name}' if cal.name else owner_name
    if cal.calendar_type == 'public':
        return cal.name or PUBLIC_CALENDAR_NAME
    if cal.calendar_type == 'events':
        return EVENTS_CALENDAR_NAME
    if cal.calendar_type == 'team':
        team_name = cal.team.name if cal.team else (cal.name or TEAM_CALENDAR_NAME)
        if cal.is_default:
            return team_name
        return f'{team_name} – {cal.name}' if cal.name else team_name
    return cal.name or ''


def calendar_to_dict(cal, user=None):
    display_name = calendar_display_name(cal, user)
    return {
        'id': cal.id,
        'name': display_name,
        'raw_name': cal.name,
        'calendar_type': cal.calendar_type,
        'owner_id': cal.owner_id,
        'team_id': cal.team_id,
        'color': cal.color or '#0d6efd',
        'sync_source_id': cal.sync_source_id,
        'is_default': bool(cal.is_default),
        'hidden_from_others': bool(cal.hidden_from_others),
        'can_create': can_create_in_calendar(user, cal) if user else False,
        'can_manage': can_manage_calendar(user, cal) if user else False,
        'can_hide': (
            user is not None
            and cal.calendar_type == 'personal'
            and cal.owner_id == user.id
        ),
        'can_delete_calendar': can_delete_calendar_row(user, cal) if user else False,
    }


def display_color_for_event(event, user=None):
    """Color for overview: own/public/events use event_color; others use calendar color."""
    event_color = event.event_color or '#0d6efd'
    cal = event.calendar
    if not cal:
        return event_color
    if cal.calendar_type in ('public', 'events', 'team', 'room'):
        return cal.color or event_color
    if cal.calendar_type == 'personal':
        if user and cal.owner_id == getattr(user, 'id', None):
            return event_color
        return cal.color or event_color
    if cal.calendar_type == 'imported':
        return cal.color or event_color
    return event_color


def fallback_calendar_for(calendar):
    if not calendar:
        return get_public_calendar()
    if calendar.calendar_type == 'personal' and calendar.owner_id:
        default = (
            Calendar.query.filter_by(
                calendar_type='personal',
                owner_id=calendar.owner_id,
                is_default=True,
            ).first()
        )
        if default and default.id != calendar.id:
            return default
    if calendar.calendar_type == 'team' and calendar.team_id:
        default = (
            Calendar.query.filter_by(
                calendar_type='team',
                team_id=calendar.team_id,
                is_default=True,
            ).first()
        )
        if default and default.id != calendar.id:
            return default
    if calendar.calendar_type == 'public':
        default = get_public_calendar()
        if default.id != calendar.id:
            return default
    return get_public_calendar()


def _sanitize_hex_color(color, default):
    if not color:
        return default
    cleaned = str(color).strip().lower()
    if len(cleaned) == 7 and cleaned.startswith('#') and all(c in '0123456789abcdef' for c in cleaned[1:]):
        return cleaned
    return default


def create_extra_calendar(user, name, calendar_type, color=None, team_id=None):
    name = (name or '').strip()
    if not name:
        return None, 'name_required'
    calendar_type = (calendar_type or '').strip().lower()
    if calendar_type not in ('personal', 'public'):
        return None, 'invalid_type'
    if calendar_type == 'personal':
        if not is_calendar_personal_enabled() or _is_guest_user(user):
            return None, 'personal_disabled'
        cal = Calendar(
            name=name,
            calendar_type='personal',
            owner_id=user.id,
            color=_sanitize_hex_color(color, _color_for_user(user.id)),
            is_default=False,
        )
        db.session.add(cal)
        db.session.flush()
        return cal, None
    if calendar_type == 'public':
        cal = Calendar(
            name=name,
            calendar_type='public',
            owner_id=user.id,
            color=_sanitize_hex_color(color, DEFAULT_PUBLIC_COLOR),
            is_default=False,
        )
        db.session.add(cal)
        db.session.flush()
        return cal, None
    return None, 'invalid_type'


def update_calendar_meta(user, calendar, *, name=None, color=None, hidden_from_others=None):
    if not can_manage_calendar(user, calendar):
        return False
    if name is not None:
        name = name.strip()
        if name:
            calendar.name = name
    if color is not None:
        sanitized = _sanitize_hex_color(color, None)
        if sanitized:
            calendar.color = sanitized
    if hidden_from_others is not None and calendar.calendar_type == 'personal' and calendar.owner_id == user.id:
        calendar.hidden_from_others = bool(hidden_from_others)
    return True


def delete_extra_calendar(user, calendar):
    if not can_delete_calendar_row(user, calendar):
        return False
    target = fallback_calendar_for(calendar)
    if target and target.id != calendar.id:
        CalendarEvent.query.filter_by(calendar_id=calendar.id).update(
            {CalendarEvent.calendar_id: target.id},
            synchronize_session=False,
        )
    db.session.delete(calendar)
    return True


def backfill_space_calendars():
    """Create default public / personal / team / events calendars as needed."""
    if is_calendar_public_enabled():
        get_public_calendar()
        if is_calendar_personal_enabled() or is_calendar_team_enabled():
            get_or_create_events_calendar()
    if is_calendar_personal_enabled():
        _ensure_personal_calendars_for_active_users()
    if is_calendar_team_enabled():
        all_teams = Team.query.all()
        if all_teams:
            team_ids = [t.id for t in all_teams]
            existing_team_cals = {
                c.team_id for c in Calendar.query.filter(
                    Calendar.calendar_type == 'team',
                    Calendar.team_id.in_(team_ids),
                ).all()
            }
            for team in all_teams:
                if team.id not in existing_team_cals:
                    get_or_create_team_calendar(team)
    # Mark legacy first-of-type rows as default
    public = Calendar.query.filter_by(calendar_type='public').order_by(Calendar.id.asc()).first()
    if public:
        public.is_default = True
        Calendar.query.filter(
            Calendar.calendar_type == 'public',
            Calendar.id != public.id,
            Calendar.is_default.is_(True),
        ).update({Calendar.is_default: False}, synchronize_session=False)


def ensure_multi_calendar_schema_ready():
    """Create public + events + personal calendars if multi is on (idempotent helpers)."""
    get_public_calendar()
    if is_calendar_multi_enabled():
        get_or_create_events_calendar()
