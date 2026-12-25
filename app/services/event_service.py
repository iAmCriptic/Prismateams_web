from datetime import datetime

from app import db
from app.models.calendar import CalendarEvent, EventParticipant
from app.models.event import EventAssignment
from app.models.user import User


class EventService:
    @staticmethod
    def _calendar_title(event_name, appointment_label):
        return f"{event_name} - {appointment_label}"

    @staticmethod
    def sync_calendar_for_appointment(event_obj, appointment, actor_user_id, active_users=None):
        calendar_event = appointment.calendar_event
        if calendar_event is None:
            calendar_id = None
            try:
                from app.utils.multi_calendars import target_calendar_id_for_module_events
                calendar_id = target_calendar_id_for_module_events()
            except Exception:
                calendar_id = None
            calendar_event = CalendarEvent(
                title=EventService._calendar_title(event_obj.name, appointment.label),
                description=appointment.description or event_obj.description,
                start_time=appointment.start_time,
                end_time=appointment.end_time,
                location=appointment.location or event_obj.default_location,
                created_by=actor_user_id,
                recurrence_type='none',
                calendar_id=calendar_id,
            )
            db.session.add(calendar_event)
            appointment.calendar_event = calendar_event
        elif getattr(calendar_event, 'calendar_id', None) is None:
            try:
                from app.utils.multi_calendars import target_calendar_id_for_module_events
                calendar_event.calendar_id = target_calendar_id_for_module_events()
            except Exception:
                pass

        calendar_event.title = EventService._calendar_title(event_obj.name, appointment.label)
        calendar_event.description = appointment.description or event_obj.description
        calendar_event.start_time = appointment.start_time
        calendar_event.end_time = appointment.end_time
        calendar_event.location = appointment.location or event_obj.default_location

        assigned_user_ids = {
            assignment.user_id
            for assignment in event_obj.assignments
            if assignment.user_id is not None
        }
        if calendar_event.id is None:
            db.session.flush()
        if active_users is None:
            active_users = User.query.filter_by(is_active=True).all()
        participant_by_user = {
            participant.user_id: participant
            for participant in EventParticipant.query.filter_by(event_id=calendar_event.id).all()
        }

        for user in active_users:
            target_status = 'accepted' if user.id in assigned_user_ids else 'declined'
            participant = participant_by_user.get(user.id)
            if participant is None:
                participant = EventParticipant(
                    event_id=calendar_event.id,
                    user_id=user.id,
                    status=target_status,
                    responded_at=datetime.utcnow(),
                )
                db.session.add(participant)
            else:
                participant.status = target_status
                participant.responded_at = datetime.utcnow()

        if getattr(calendar_event.calendar, 'storage_backend', 'local') == 'nextcloud':
            try:
                from app.utils.nextcloud_calendar_sync import push_event_to_nextcloud
                push_event_to_nextcloud(calendar_event)
            except Exception:
                pass

    @staticmethod
    def sync_calendar_for_event(event_obj, actor_user_id):
        active_users = User.query.filter_by(is_active=True).all()
        for appointment in event_obj.appointments:
            EventService.sync_calendar_for_appointment(
                event_obj, appointment, actor_user_id, active_users=active_users
            )

    @staticmethod
    def remove_orphan_calendar_entries(event_obj):
        for appointment in event_obj.appointments:
            if appointment.calendar_event:
                if getattr(appointment.calendar_event.calendar, 'storage_backend', 'local') == 'nextcloud':
                    from app.utils.nextcloud_calendar_sync import delete_event_from_nextcloud
                    delete_event_from_nextcloud(appointment.calendar_event)
                db.session.delete(appointment.calendar_event)
