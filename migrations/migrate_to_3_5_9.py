"""
Portal 3.5.9: Stages/Bühnen mit Einzelbudgets und Timetable-System im Booking-Modul.
"""

from __future__ import annotations

import os
import sys

from sqlalchemy import inspect

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def run(db=None, report=None):
    if db is None:
        os.environ.setdefault('PRISMATEAMS_RUNNING_MIGRATIONS', '1')
        os.environ.setdefault('PRISMATEAMS_SKIP_BACKGROUND_JOBS', '1')
        from app import create_app, db as _db
        app = create_app()
        ctx = app.app_context()
        ctx.push()
        db = _db
    else:
        ctx = None

    class _Nop:
        def note_ok(self, *a, **k): pass
        def note_warn(self, *a, **k): pass
        def note_skip(self, *a, **k): pass
        def note_error(self, *a, **k): pass

    report = report or _Nop()

    try:
        inspector = inspect(db.engine)
        if not inspector.has_table('booking_personal_events'):
            report.note_skip('Tabelle booking_personal_events existiert noch nicht')
            return

        from app.models.booking_personal import (
            BookingPersonalStage,
            BookingPersonalTimetableDay,
            BookingPersonalTimetableCustomField,
            BookingPersonalTimetableSlot,
        )

        tables = [
            ('booking_personal_stages', BookingPersonalStage),
            ('booking_personal_timetable_days', BookingPersonalTimetableDay),
            ('booking_personal_timetable_custom_fields', BookingPersonalTimetableCustomField),
            ('booking_personal_timetable_slots', BookingPersonalTimetableSlot),
        ]
        for table_name, model in tables:
            if not inspector.has_table(table_name):
                model.__table__.create(bind=db.engine, checkfirst=True)
                report.note_ok(f'Tabelle {table_name} erstellt')
    finally:
        if ctx is not None:
            ctx.pop()


if __name__ == '__main__':
    run()
