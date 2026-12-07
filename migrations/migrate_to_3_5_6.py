"""
Portal 3.5.6: Neue Felder locking_system_number und type_number in key_items.
"""

from __future__ import annotations

import os
import sys

from sqlalchemy import inspect, text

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
        if not inspector.has_table('key_items'):
            report.note_skip('Tabelle key_items existiert noch nicht')
            return

        cols = {c['name'] for c in inspector.get_columns('key_items')}
        if 'locking_system_number' not in cols:
            db.session.execute(text('ALTER TABLE key_items ADD COLUMN locking_system_number VARCHAR(120)'))
            report.note_ok('Spalte key_items.locking_system_number hinzugefügt')
        if 'type_number' not in cols:
            db.session.execute(text('ALTER TABLE key_items ADD COLUMN type_number VARCHAR(80)'))
            report.note_ok('Spalte key_items.type_number hinzugefügt')
        db.session.commit()
    finally:
        if ctx is not None:
            ctx.pop()


if __name__ == '__main__':
    run()
