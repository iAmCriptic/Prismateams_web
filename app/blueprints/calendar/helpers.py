"""Shared helpers for the calendar module."""

from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, Response, current_app, session
from flask_login import login_required, current_user
from app import db
from app.models.calendar import Calendar, CalendarEvent, EventParticipant, PublicCalendarFeed, CalendarSyncSource
from app.models.user import User
from app.models.booking import BookingRequest
from app.utils.access_control import check_module_access
from app.utils.common import portal_now_naive
from app.utils.dashboard_events import emit_dashboard_update_multiple
from app.utils.i18n import translate
from app.utils.multi_calendars import (
    calendar_display_name,
    calendar_to_dict,
    can_create_in_calendar,
    can_delete_event,
    can_edit_event,
    create_extra_calendar,
    default_calendar_for_user,
    delete_extra_calendar,
    display_color_for_event,
    ensure_imported_calendar_for_source,
    events_query_for_calendars,
    filter_events_for_calendars,
    filter_viewable_calendar_ids,
    get_or_create_events_calendar,
    get_or_create_personal_calendar,
    get_public_calendar,
    is_calendar_export_enabled,
    is_calendar_import_enabled,
    is_calendar_multi_enabled,
    is_calendar_personal_enabled,
    is_calendar_team_enabled,
    is_calendar_public_enabled,
    list_sidebar_calendars,
    list_writable_calendars,
    parse_calendar_ids_param,
    participations_for_user,
    update_calendar_meta,
    user_calendar_team_ids,
)
from app.utils.ical import (
    generate_ical_feed,
    import_events_from_ical,
    normalize_ical_url,
    sync_calendar_source,
)
from sqlalchemy import or_
from datetime import datetime, timedelta
from dateutil.relativedelta import relativedelta
import logging
import threading
import secrets
import calendar

from app.blueprints.calendar._bp import DEFAULT_EVENT_COLOR, calendar_bp, logger

_SYNC_LOCK = threading.Lock()
_ACTIVE_SYNC_SOURCES: set[int] = set()
_NC_BG_SYNC_LOCK = threading.Lock()
_NC_BG_SYNC_RUNNING = False
_NC_BG_LAST_TRIGGER = 0.0


def _enqueue_calendar_source_sync(source_id, user_id):
    """P22: iCal-Sync im Background — Request wartet nicht auf Download/Parse (dedupliziert)."""
    with _SYNC_LOCK:
        if source_id in _ACTIVE_SYNC_SOURCES:
            return
        _ACTIVE_SYNC_SOURCES.add(source_id)

    app = current_app._get_current_object()

    def _run():
        try:
            with app.app_context():
                try:
                    source = CalendarSyncSource.query.get(source_id)
                    if not source:
                        return
                    sync_calendar_source(source, user_id)
                except Exception as exc:
                    logger.exception('Background iCal-Sync fehlgeschlagen (source=%s): %s', source_id, exc)
        finally:
            with _SYNC_LOCK:
                _ACTIVE_SYNC_SOURCES.discard(source_id)

    threading.Thread(
        target=_run,
        name=f'ical-sync-{source_id}',
        daemon=True,
    ).start()


def _trigger_nextcloud_background_sync():
    """Startet einen nicht-blockierenden Nextcloud-Sync im Hintergrund (max. 1x pro 15s)."""
    global _NC_BG_SYNC_RUNNING, _NC_BG_LAST_TRIGGER
    if current_app.config.get('TESTING'):
        return
    import time as _time
    now = _time.monotonic()
    with _NC_BG_SYNC_LOCK:
        if _NC_BG_SYNC_RUNNING or (now - _NC_BG_LAST_TRIGGER) < 15.0:
            return
        _NC_BG_SYNC_RUNNING = True
        _NC_BG_LAST_TRIGGER = now

    app = current_app._get_current_object()

    def _run():
        global _NC_BG_SYNC_RUNNING
        try:
            with app.app_context():
                from app.utils.nextcloud_calendar_sync import sync_all_nextcloud_calendars
                sync_all_nextcloud_calendars(force=False)
        except Exception as exc:
            logger.warning('Background Nextcloud calendar sync failed: %s', exc)
        finally:
            with _NC_BG_SYNC_LOCK:
                _NC_BG_SYNC_RUNNING = False

    threading.Thread(
        target=_run,
        name='nextcloud-cal-bg-sync',
        daemon=True,
    ).start()

def sanitize_event_color(raw_color):
    """Validiert einen Hex-Farbwert und liefert eine sichere Standardfarbe."""
    if not raw_color:
        return DEFAULT_EVENT_COLOR
    color = raw_color.strip().lower()
    if len(color) == 7 and color.startswith('#') and all(c in '0123456789abcdef' for c in color[1:]):
        return color
    return DEFAULT_EVENT_COLOR


def _selected_calendar_ids_from_request(user):
    """Parse ?calendars= from query, session, or cookie; default = personal + public when multi on."""
    multi = is_calendar_multi_enabled()
    if not multi:
        return []
    raw = request.args.get('calendars')
    if raw:
        ids = filter_viewable_calendar_ids(user, parse_calendar_ids_param(raw))
        if ids:
            session['calendar_selected_ids'] = ids
            return ids
    # Session fallback
    sess_ids = session.get('calendar_selected_ids')
    if sess_ids and isinstance(sess_ids, list):
        ids = filter_viewable_calendar_ids(user, [int(x) for x in sess_ids if str(x).isdigit()])
        if ids:
            return ids
    # Cookie fallback
    cookie_raw = request.cookies.get('pt_calendar_selected_ids')
    if cookie_raw:
        c_ids = filter_viewable_calendar_ids(user, parse_calendar_ids_param(cookie_raw))
        if c_ids:
            session['calendar_selected_ids'] = c_ids
            return c_ids
    # Default calendars
    from app.utils.nextcloud_calendar_settings import (
        is_nextcloud_calendar_active,
        is_portal_calendar_active,
    )
    defaults = []
    if is_portal_calendar_active():
        if is_calendar_personal_enabled() and user:
            p = get_or_create_personal_calendar(user)
            if p:
                defaults.append(p.id)
        if is_calendar_public_enabled():
            pub = get_public_calendar()
            if pub and pub.id not in defaults:
                defaults.append(pub.id)
    if is_nextcloud_calendar_active():
        for nc in Calendar.query.filter_by(storage_backend='nextcloud').order_by(Calendar.name.asc()).all():
            if nc.id not in defaults:
                defaults.append(nc.id)
    if not defaults:
        d = default_calendar_for_user(user)
        if d:
            defaults.append(d.id)
    return defaults


def _sidebar_context(user, selected_ids=None):
    from app.utils.nextcloud_calendar_settings import (
        get_calendar_storage_mode,
        is_nextcloud_calendar_active,
        is_portal_calendar_active,
    )
    nc_active = is_nextcloud_calendar_active()
    portal_active = is_portal_calendar_active()
    if nc_active:
        _trigger_nextcloud_background_sync()

    multi = is_calendar_multi_enabled()
    if not multi:
        return {
            'calendar_multi_enabled': False,
            'calendar_portal_active': portal_active,
            'calendar_nextcloud_active': nc_active,
            'calendar_storage_mode': get_calendar_storage_mode(),
            'calendar_personal_enabled': is_calendar_personal_enabled(),
            'calendar_team_enabled': is_calendar_team_enabled(),
            'calendar_public_enabled': is_calendar_public_enabled(),
            'calendar_export_enabled': is_calendar_export_enabled(),
            'calendar_import_enabled': is_calendar_import_enabled(),
            'sidebar_calendars': None,
            'selected_calendar_ids': [],
            'focus_calendar_id': None,
            'can_create_focus': True,
            'user_calendar_teams': [],
        }
    sidebar = list_sidebar_calendars(user)
    if selected_ids is None:
        selected_ids = _selected_calendar_ids_from_request(user)
    default = (
        sidebar.get('personal')
        or sidebar.get('public')
        or (sidebar.get('teams')[0] if sidebar.get('teams') else None)
        or (sidebar.get('nextcloud')[0] if sidebar.get('nextcloud') else None)
        or (sidebar.get('others')[0] if sidebar.get('others') else None)
    )
    focus_raw = request.args.get('focus', type=int)
    focus_id = focus_raw or (selected_ids[0] if selected_ids else (default.id if default else None))
    focus_cal = Calendar.query.get(focus_id) if focus_id else default
    from app.models.team import Team
    team_ids = list(user_calendar_team_ids(user))
    teams = Team.query.filter(Team.id.in_(team_ids)).order_by(Team.name).all() if team_ids else []
    raw_view = request.args.get('view')
    if raw_view in ('month', 'week', 'day', 'list'):
        session['calendar_view'] = raw_view
    active_view = raw_view or session.get('calendar_view') or request.cookies.get('pt_calendar_view') or 'month'
    if active_view not in ('month', 'week', 'day', 'list'):
        active_view = 'month'
    return {
        'active_view': active_view,
        'calendar_multi_enabled': True,
        'calendar_portal_active': portal_active,
        'calendar_nextcloud_active': nc_active,
        'calendar_storage_mode': get_calendar_storage_mode(),
        'calendar_personal_enabled': is_calendar_personal_enabled(),
        'calendar_team_enabled': is_calendar_team_enabled(),
        'calendar_public_enabled': is_calendar_public_enabled(),
        'calendar_export_enabled': is_calendar_export_enabled(),
        'calendar_import_enabled': is_calendar_import_enabled(),
        'sidebar_calendars': {
            'personal': calendar_to_dict(sidebar['personal'], user) if sidebar.get('personal') else None,
            'personals': [calendar_to_dict(c, user) for c in sidebar.get('personals') or []],
            'public': calendar_to_dict(sidebar['public'], user) if sidebar.get('public') else None,
            'publics': [calendar_to_dict(c, user) for c in sidebar.get('publics') or []],
            'events': calendar_to_dict(sidebar['events'], user) if sidebar.get('events') else None,
            'teams': [calendar_to_dict(c, user) for c in sidebar.get('teams') or []],
            'rooms': [calendar_to_dict(c, user) for c in sidebar.get('rooms') or []],
            'others': [calendar_to_dict(c, user) for c in sidebar.get('others') or []],
            'nextcloud': [calendar_to_dict(c, user) for c in sidebar.get('nextcloud') or []],
        },
        'selected_calendar_ids': selected_ids,
        'focus_calendar_id': focus_cal.id if focus_cal else None,
        'can_create_focus': can_create_in_calendar(user, focus_cal) if focus_cal else True,
        'user_calendar_teams': [{'id': t.id, 'name': t.name} for t in teams],
    }


def _page_shell_context(user=None):
    """Sidebar context for create/edit/view pages (non-interactive list)."""
    return _sidebar_context(user or current_user)


def _notify_event_invites(event, invitee_ids):
    import logging

    from app.models.user import User
    from app.utils.access_control import has_module_access
    from app.utils.module_roles_cache import clear_module_roles_fallback, prefetch_user_module_roles
    from app.utils.notifications import get_notification_settings_map, notify_user

    ids = []
    seen = set()
    for uid in invitee_ids or []:
        if uid == event.created_by or uid in seen:
            continue
        seen.add(uid)
        ids.append(uid)
    if not ids:
        return

    users_by_id = {u.id: u for u in User.query.filter(User.id.in_(ids)).all()}
    prefetch_user_module_roles(ids)
    settings_by_id = get_notification_settings_map(ids)
    try:
        for uid in ids:
            try:
                user = users_by_id.get(uid)
                if not user:
                    continue
                if not has_module_access(user, 'module_calendar'):
                    continue
                settings = settings_by_id.get(uid)
                if not settings or not settings.calendar_notifications_enabled:
                    continue
                notify_user(
                    uid,
                    title=translate('calendar.notifications.invite_title', language=user.language),
                    body=translate('calendar.notifications.invite_body', language=user.language, title=event.title),
                    url=url_for('calendar.view_event', event_id=event.id, _external=False),
                    notification_type='calendar_invite',
                    dedup_key=f'calendar_invite:{event.id}:{uid}',
                    source_id=event.id,
                    data={'event_id': event.id, 'type': 'calendar_invite'},
                )
            except Exception:
                logging.exception('Invite notification failed for user %s event %s', uid, event.id)
    finally:
        clear_module_roles_fallback()


def _parse_invitee_ids():
    raw = request.form.getlist('invitee_ids')
    ids = []
    for item in raw:
        try:
            ids.append(int(item))
        except (TypeError, ValueError):
            continue
    return ids


def _add_participants_for_event(event, multi_mode, invitee_ids=None):
    """Legacy: all users pending. Multi: creator accepted + selected invitees pending."""
    if multi_mode:
        db.session.add(EventParticipant(
            event_id=event.id,
            user_id=event.created_by,
            status='accepted',
            responded_at=datetime.utcnow(),
        ))
        notify_ids = []
        candidate_ids = [uid for uid in (invitee_ids or []) if uid != event.created_by]
        valid_ids = (
            {u.id for u in User.query.filter(User.id.in_(candidate_ids), User.is_active.is_(True)).all()}
            if candidate_ids else set()
        )
        for uid in candidate_ids:
            if uid not in valid_ids:
                continue
            db.session.add(EventParticipant(
                event_id=event.id,
                user_id=uid,
                status='pending',
            ))
            notify_ids.append(uid)
        return notify_ids

    active_users = User.query.filter_by(is_active=True).all()
    for user in active_users:
        db.session.add(EventParticipant(
            event_id=event.id,
            user_id=user.id,
            status='pending',
        ))
    return []


def deduplicate_multi_room_events(events):
    """Fasst Mehrfach-Raumbuchungen derselben Veranstaltung im selben Zeitraum zusammen.

    Wenn mehrere Raum-Kalender ausgewählt sind, erzeugt eine Veranstaltung mit N Räumen
    N einzelne CalendarEvents (über BookingRequest.event_id verknüpft). Diese Funktion
    reduziert sie in der Gesamtansicht auf genau einen Eintrag und kombiniert die
    Raum-Orte in `_display_location` (ohne das ORM-Modell zu mutieren).
    """
    events_list = list(events or [])
    if len(events_list) <= 1:
        return events_list

    req_ids = sorted({
        ev.booking_request_id
        for ev in events_list
        if getattr(ev, 'booking_request_id', None) is not None
    })
    if not req_ids:
        return events_list

    from app.models.booking import BookingRequest

    req_rows = BookingRequest.query.filter(BookingRequest.id.in_(req_ids)).all()
    event_id_by_req = {
        row.id: row.event_id
        for row in req_rows
        if row.event_id is not None
    }
    if not event_id_by_req:
        return events_list

    grouped = {}
    output = []
    for ev in events_list:
        linked_event_id = event_id_by_req.get(getattr(ev, 'booking_request_id', None))
        if linked_event_id is None:
            output.append(ev)
            continue

        key = (linked_event_id, ev.start_time, ev.end_time)
        bucket = grouped.get(key)
        if bucket is None:
            grouped[key] = [ev]
            output.append(ev)
        else:
            bucket.append(ev)

    for bucket in grouped.values():
        if len(bucket) <= 1:
            continue
        rep = bucket[0]
        seen_locs = []
        for item in bucket:
            loc = (item.location or '').strip()
            if loc and loc not in seen_locs:
                seen_locs.append(loc)
        if seen_locs:
            rep._display_location = ', '.join(seen_locs)

    return output


def event_to_api_dict(event, participation_status=None, extra=None, user=None):
    duration = (event.end_time.date() - event.start_time.date()).days + 1
    is_all_day = (
        event.start_time.strftime('%H:%M') == '00:00'
        and event.end_time.strftime('%H:%M') == '23:59'
    )
    viewer = user if user is not None else current_user
    display_color = display_color_for_event(event, viewer)
    data = {
        'id': event.id,
        'title': event.title,
        'start_time': event.start_time.isoformat(),
        'end_time': event.end_time.isoformat(),
        'start_date': event.start_time.date().isoformat(),
        'end_date': event.end_time.date().isoformat(),
        'duration_days': duration,
        'is_all_day': is_all_day,
        'location': getattr(event, '_display_location', None) or event.location,
        'event_color': event.event_color or DEFAULT_EVENT_COLOR,
        'display_color': display_color,
        'description': event.description,
        'day': event.start_time.day,
        'time': None if is_all_day else event.start_time.strftime('%H:%M'),
        'participation_status': participation_status,
        'is_recurring': False,
        'calendar_id': event.calendar_id,
        'url': url_for('calendar.view_event', event_id=event.id),
    }
    if event.calendar:
        data['calendar_color'] = event.calendar.color or data['event_color']
        data['calendar_name'] = calendar_display_name(event.calendar, viewer)
        data['calendar_type'] = event.calendar.calendar_type
        data['calendar_owner_id'] = event.calendar.owner_id
    else:
        data['calendar_type'] = None
        data['calendar_owner_id'] = None
        data['calendar_name'] = None
    if extra:
        data.update(extra)
    return data


def generate_recurring_instances(master_event, start_date, end_date, max_instances=1000):
    """
    Generiert wiederkehrende Event-Instanzen für einen gegebenen Zeitraum.
    
    Args:
        master_event: Das Master-Event mit Wiederholungsinformationen
        start_date: Startdatum des Zeitraums
        end_date: Enddatum des Zeitraums
        max_instances: Maximale Anzahl generierter Instanzen (DoS-Schutz)
    
    Returns:
        Liste von Event-Instanzen (als Dictionary-Repräsentationen)
    """
    instances = []
    current_date = master_event.start_time
    duration = master_event.end_time - master_event.start_time
    sequence = 0
    try:
        interval = max(1, int(master_event.recurrence_interval or 1))
    except (TypeError, ValueError):
        interval = 1

    valid_days = []
    if master_event.recurrence_type == 'weekly' and master_event.recurrence_days:
        for d in str(master_event.recurrence_days).split(','):
            d = d.strip()
            if not d:
                continue
            try:
                day_num = int(d)
                if 0 <= day_num <= 6 and day_num not in valid_days:
                    valid_days.append(day_num)
            except ValueError:
                continue
        valid_days.sort()
    
    # Enddatum für Wiederholungen bestimmen
    recurrence_end = master_event.recurrence_end_date if master_event.recurrence_end_date else end_date
    recurrence_end = min(recurrence_end, end_date)
    
    # Wenn Startdatum vor dem gewünschten Zeitraum liegt, springe vor
    if current_date < start_date:
        # Berechne wie viele Wiederholungen bis zum Startdatum
        if master_event.recurrence_type == 'daily':
            days_diff = (start_date - current_date).days
            skip_count = days_diff // interval
            current_date += timedelta(days=skip_count * interval)
            sequence = skip_count
        elif master_event.recurrence_type == 'weekly':
            weeks_diff = (start_date - current_date).days // 7
            skip_count = weeks_diff // interval
            current_date += timedelta(weeks=skip_count * interval)
            sequence = skip_count
        elif master_event.recurrence_type in ('monthly', 'yearly'):
            # Für monatlich/jährlich verwenden wir relativedelta
            while current_date < start_date and current_date <= recurrence_end:
                if master_event.recurrence_type == 'monthly':
                    current_date += relativedelta(months=interval)
                else:
                    current_date += relativedelta(years=interval)
                sequence += 1
    
    while current_date <= recurrence_end and current_date <= end_date and len(instances) < max_instances:
        # Prüfe ob Instanz im gewünschten Zeitraum liegt
        if current_date >= start_date:
            instance_end = current_date + duration
            
            instance = {
                'id': master_event.id,  # Verwende Master-ID für Instanzen
                'title': master_event.title,
                'description': master_event.description,
                'location': master_event.location,
                'event_color': master_event.event_color or DEFAULT_EVENT_COLOR,
                'start_time': current_date,
                'end_time': instance_end,
                'is_recurring': True,
                'parent_event_id': master_event.id,
                'recurrence_sequence': sequence,
                'participation_status': None  # Wird später gesetzt
            }
            instances.append(instance)
        
        # Berechne nächsten Termin basierend auf Wiederholungstyp
        if master_event.recurrence_type == 'daily':
            current_date += timedelta(days=interval)
        elif master_event.recurrence_type == 'weekly':
            if valid_days:
                # Spezielle Wochentage
                current_weekday = current_date.weekday()  # 0=Mo, 6=So
                next_day = None
                for day in valid_days:
                    if day > current_weekday:
                        next_day = day
                        break
                if next_day is None:
                    # Nächste Woche, erster Tag
                    current_date += timedelta(days=7 * interval - (current_weekday - valid_days[0]))
                else:
                    current_date += timedelta(days=next_day - current_weekday)
                # Wenn Intervall > 1, springe Wochen
                if interval > 1 and next_day is not None:
                    current_date += timedelta(weeks=interval - 1)
            else:
                current_date += timedelta(weeks=interval)
        elif master_event.recurrence_type == 'monthly':
            current_date += relativedelta(months=interval)
        elif master_event.recurrence_type == 'yearly':
            current_date += relativedelta(years=interval)
        else:
            break
        
        sequence += 1
    
    return instances


def _participation_status(participations, event_id):
    row = participations.get(event_id)
    return row.status if row else None


def _recurring_instance_api_dict(master_event, instance, participation_status):
    duration = (instance['end_time'].date() - instance['start_time'].date()).days + 1
    is_all_day = (
        instance['start_time'].strftime('%H:%M') == '00:00'
        and instance['end_time'].strftime('%H:%M') == '23:59'
    )
    return {
        'id': master_event.id,
        'title': instance['title'],
        'start_time': instance['start_time'].isoformat(),
        'end_time': instance['end_time'].isoformat(),
        'start_date': instance['start_time'].date().isoformat(),
        'end_date': instance['end_time'].date().isoformat(),
        'duration_days': duration,
        'is_all_day': is_all_day,
        'location': instance['location'],
        'event_color': instance['event_color'],
        'display_color': display_color_for_event(master_event, current_user),
        'description': instance['description'],
        'day': instance['start_time'].day,
        'time': None if is_all_day else instance['start_time'].strftime('%H:%M'),
        'participation_status': participation_status,
        'is_recurring': True,
        'parent_event_id': master_event.id,
        'calendar_id': master_event.calendar_id,
        'calendar_type': master_event.calendar.calendar_type if master_event.calendar else None,
        'calendar_color': (master_event.calendar.color if master_event.calendar else None),
        'url': url_for('calendar.view_event', event_id=master_event.id),
    }


__all__ = [
    '_enqueue_calendar_source_sync',
    'sanitize_event_color',
    '_selected_calendar_ids_from_request',
    '_sidebar_context',
    '_page_shell_context',
    '_notify_event_invites',
    '_parse_invitee_ids',
    '_add_participants_for_event',
    'event_to_api_dict',
    'deduplicate_multi_room_events',
    'generate_recurring_instances',
    '_participation_status',
    '_recurring_instance_api_dict',
]
