"""
Portal 3.5.10: Rspamd Spamfilter-Flag pro Postfach (mailboxes.rspamd_enabled).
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
        if not inspector.has_table('mailboxes'):
            report.note_skip('Tabelle mailboxes existiert noch nicht')
            return

        cols = {col['name'] for col in inspector.get_columns('mailboxes')}
        if 'rspamd_enabled' not in cols:
            dialect = db.engine.dialect.name
            bool_false = 'BOOLEAN NOT NULL DEFAULT 0' if dialect == 'sqlite' else 'TINYINT(1) NOT NULL DEFAULT 0'
            with db.engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE mailboxes ADD COLUMN rspamd_enabled {bool_false}'))
            report.note_ok('Spalte mailboxes.rspamd_enabled ergänzt')
        else:
            report.note_skip('Spalte mailboxes.rspamd_enabled existiert bereits')

        if inspector.has_table('email_messages'):
            em_cols = {col['name'] for col in inspector.get_columns('email_messages')}
            for col_name, ddl in (
                ('ai_trust_score', 'INTEGER NULL'),
                ('ai_trust_result_json', 'TEXT NULL'),
            ):
                if col_name not in em_cols:
                    with db.engine.begin() as conn:
                        conn.execute(text(f'ALTER TABLE email_messages ADD COLUMN {col_name} {ddl}'))
                    report.note_ok(f'Spalte email_messages.{col_name} ergänzt')
    finally:
        if ctx is not None:
            ctx.pop()


if __name__ == '__main__':
    run()
