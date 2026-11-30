"""
Portal 3.5.4: disable_whats_new_screen auf users (What's New-Screen pro Benutzer abschaltbar).
"""

from __future__ import annotations

import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def run(db=None, report=None):
    from sqlalchemy import inspect, text
    from sqlalchemy.schema import Column, CreateColumn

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
        from app.models.user import User

        db.create_all()
        inspector = inspect(db.engine)
        dialect = db.engine.dialect
        table_name = User.__tablename__
        column = User.__table__.c.disable_whats_new_screen

        if table_name in inspector.get_table_names():
            existing = {c['name'] for c in inspector.get_columns(table_name)}
            if column.name not in existing:
                safe = Column(
                    column.name,
                    column.type,
                    nullable=column.nullable,
                    server_default=text('0'),
                )
                ddl = str(CreateColumn(safe).compile(dialect=dialect)).strip()
                with db.engine.begin() as conn:
                    conn.execute(text(f'ALTER TABLE {table_name} ADD COLUMN {ddl}'))
                report.note_ok('users.disable_whats_new_screen hinzugefügt')
            else:
                report.note_skip('users.disable_whats_new_screen existiert bereits')

        report.note_ok('migrate_to_3_5_4 abgeschlossen')
    except Exception as exc:
        report.note_error(f'migrate_to_3_5_4 fehlgeschlagen: {exc}')
        raise
    finally:
        if ctx is not None:
            ctx.pop()


if __name__ == '__main__':
    run()
