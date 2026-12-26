from datetime import datetime, timedelta

from flask import jsonify, request
from flask_login import current_user, login_required
from sqlalchemy.orm import joinedload

from app.models.calendar import CalendarEvent, EventParticipant
from app.utils.access_control import has_module_access
from app.utils.common import portal_now_naive
from app.utils.multi_calendars import (
    can_view_calendar,
    can_view_event,
    default_calendar_for_user,
    events_query_for_calendars,
    is_calendar_multi_enabled,
    parse_calendar_ids_param,
    participations_for_user,
)


def register_calendar_routes(api_bp, require_api_auth):
    @api_bp.route("/events", methods=["GET"])
    @login_required
    def get_events():
        if not has_module_access(current_user, "module_calendar"):
            return jsonify({"error": "Keine Berechtigung"}), 403
        multi = is_calendar_multi_enabled()
        base_filters = []
        raw_start = request.args.get('start')
        raw_end = request.args.get('end')
        if raw_start:
            try:
                base_filters.append(CalendarEvent.end_time >= datetime.fromisoformat(raw_start))
            except ValueError:
                pass
        if raw_end:
            try:
                base_filters.append(CalendarEvent.start_time <= datetime.fromisoformat(raw_end))
            except ValueError:
                pass

        if multi:
            default = default_calendar_for_user(current_user)
            default_ids = [default.id] if default else []
            selected = parse_calendar_ids_param(
                request.args.get('calendars'),
                default_ids=default_ids,
            ) or default_ids
            q = (
                events_query_for_calendars(current_user, selected, base_filters=base_filters or None)
                .options(joinedload(CalendarEvent.creator))
                .order_by(CalendarEvent.start_time)
            )
            if not (raw_start and raw_end):
                q = q.limit(500)
            events = q.all()
        else:
            q = CalendarEvent.query.options(
                joinedload(CalendarEvent.creator),
                joinedload(CalendarEvent.calendar),
            )
            if base_filters:
                q = q.filter(*base_filters)
            q = q.order_by(CalendarEvent.start_time)
            if not (raw_start and raw_end):
                q = q.limit(500)
            events = [ev for ev in q.all() if can_view_event(current_user, ev)]
        by_id = participations_for_user([event.id for event in events], current_user.id)
        result = []
        for event in events:
            participation = by_id.get(event.id)
            result.append({
                "id": event.id,
                "title": event.title,
                "description": event.description,
                "start_time": event.start_time.isoformat(),
                "end_time": event.end_time.isoformat(),
                "location": event.location,
                "event_color": event.event_color,
                "calendar_id": event.calendar_id,
                "created_by": event.creator.full_name,
                "participation_status": participation.status if participation else "pending",
            })
        return jsonify(result)

    @api_bp.route("/events/<int:event_id>", methods=["GET"])
    @login_required
    def get_event(event_id):
        if not has_module_access(current_user, "module_calendar"):
            return jsonify({"error": "Keine Berechtigung"}), 403
        event = CalendarEvent.query.get_or_404(event_id)
        if not can_view_event(current_user, event):
            return jsonify({"error": "Keine Berechtigung"}), 403
        participants = (
            EventParticipant.query.options(joinedload(EventParticipant.user))
            .filter_by(event_id=event_id)
            .all()
        )
        return jsonify({
            "id": event.id,
            "title": event.title,
            "description": event.description,
            "start_time": event.start_time.isoformat(),
            "end_time": event.end_time.isoformat(),
            "location": event.location,
            "event_color": event.event_color,
            "calendar_id": event.calendar_id,
            "created_by": event.creator.full_name,
            "participants": [{
                "user_id": p.user_id,
                "user_name": p.user.full_name,
                "status": p.status,
            } for p in participants],
        })

    @api_bp.route("/calendar/upcoming-count", methods=["GET"])
    @require_api_auth
    def get_upcoming_events_count():
        if not has_module_access(current_user, "module_calendar"):
            return jsonify({"error": "Keine Berechtigung"}), 403
        try:
            now = portal_now_naive()
            week_from_now = now + timedelta(days=7)
            multi = is_calendar_multi_enabled()
            if multi and current_user.is_authenticated:
                default = default_calendar_for_user(current_user)
                upcoming_count = events_query_for_calendars(
                    current_user,
                    [default.id] if default else [],
                    [
                        CalendarEvent.start_time > now,
                        CalendarEvent.start_time <= week_from_now,
                    ],
                ).count()
            else:
                upcoming_count = CalendarEvent.query.filter(
                    CalendarEvent.start_time > now,
                    CalendarEvent.start_time <= week_from_now,
                ).count()
            return jsonify({"count": upcoming_count})
        except Exception:
            return jsonify({"error": "Interner Serverfehler"}), 500
