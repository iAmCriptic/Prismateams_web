"""
Portal 3.5.8: Mehrfach-Zuweisungen für Kanban-Checklistenpunkte (kanban_checklist_item_assignees).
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
        if not inspector.has_table('kanban_checklist_items'):
            report.note_skip('Tabelle kanban_checklist_items existiert noch nicht')
            return

        from app.models.kanban import KanbanChecklistItemAssignee

        if not inspector.has_table('kanban_checklist_item_assignees'):
            KanbanChecklistItemAssignee.__table__.create(bind=db.engine, checkfirst=True)
            report.note_ok('Tabelle kanban_checklist_item_assignees erstellt')

        # Bestehende Einzelzuweisungen (assignee_id) idempotent übernehmen
        db.session.execute(text(
            'INSERT INTO kanban_checklist_item_assignees (item_id, user_id) '
            'SELECT i.id, i.assignee_id FROM kanban_checklist_items i '
            'WHERE i.assignee_id IS NOT NULL '
            'AND NOT EXISTS ('
            '  SELECT 1 FROM kanban_checklist_item_assignees a '
            '  WHERE a.item_id = i.id AND a.user_id = i.assignee_id'
            ')'
        ))
        db.session.commit()
    finally:
        if ctx is not None:
            ctx.pop()


if __name__ == '__main__':
    run()
