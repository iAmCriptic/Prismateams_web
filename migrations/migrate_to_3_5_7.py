"""
Portal 3.5.7: Schlüssel-Snapshots (Schließsystem-Nr., Typ-Nr., Anhänger-Nr., Aufbewahrungsort,
Beschreibung) in key_handover_items für vollständige Übergabeprotokolle.
"""

from __future__ import annotations

import os
import sys

from sqlalchemy import inspect, text

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

NEW_COLUMNS = (
    ('locking_system_number_snapshot', 'VARCHAR(120)'),
    ('type_number_snapshot', 'VARCHAR(80)'),
    ('tag_number_snapshot', 'VARCHAR(80)'),
    ('vault_location_snapshot', 'VARCHAR(120)'),
    ('description_snapshot', 'TEXT'),
)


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
        if not inspector.has_table('key_handover_items'):
            report.note_skip('Tabelle key_handover_items existiert noch nicht')
            return

        cols = {c['name'] for c in inspector.get_columns('key_handover_items')}
        for name, ddl in NEW_COLUMNS:
            if name not in cols:
                db.session.execute(text(f'ALTER TABLE key_handover_items ADD COLUMN {name} {ddl}'))
                report.note_ok(f'Spalte key_handover_items.{name} hinzugefügt')

        # Bestehende Protokolle: Snapshots aus aktuellem Schlüssel nachfüllen
        db.session.execute(text(
            'UPDATE key_handover_items SET '
            'locking_system_number_snapshot = (SELECT k.locking_system_number FROM key_items k WHERE k.id = key_handover_items.key_item_id), '
            'type_number_snapshot = (SELECT k.type_number FROM key_items k WHERE k.id = key_handover_items.key_item_id), '
            'tag_number_snapshot = (SELECT k.tag_number FROM key_items k WHERE k.id = key_handover_items.key_item_id), '
            'vault_location_snapshot = (SELECT k.vault_location FROM key_items k WHERE k.id = key_handover_items.key_item_id), '
            'description_snapshot = (SELECT k.description FROM key_items k WHERE k.id = key_handover_items.key_item_id) '
            'WHERE locking_system_number_snapshot IS NULL AND type_number_snapshot IS NULL '
            'AND tag_number_snapshot IS NULL AND vault_location_snapshot IS NULL AND description_snapshot IS NULL'
        ))
        db.session.commit()
    finally:
        if ctx is not None:
            ctx.pop()


if __name__ == '__main__':
    run()
