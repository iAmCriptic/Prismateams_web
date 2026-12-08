"""
Portal 3.5.5: Tabellen für Schlüsselverwaltung (key_folders, key_persons, key_items, key_handovers, key_handover_items).
"""

from __future__ import annotations

import os
import sys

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
        from app.models import key_management  # noqa: F401
        db.create_all()
        report.note_ok('Tabellen für Schlüsselverwaltung sichergestellt')
    finally:
        if ctx is not None:
            ctx.pop()


if __name__ == '__main__':
    run()
