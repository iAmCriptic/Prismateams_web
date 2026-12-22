#!/usr/bin/env python3
"""
Konsolidierte Upgrade-/Repair-Migration: Legacy (2.4 / 2.5+) -> 3.5.4.

Idempotent und modellbasiert. Fasst alle Migrationen unterhalb von v3.5.5
in einem einzigen Skript zusammen (3.0.0–3.1.0, 3.2.0, 3.3.1–3.3.9,
3.4.0–3.4.17, 3.5.0–3.5.4):

  1. Fehlende Tabellen aus SQLAlchemy-Models anlegen
  2. Fehlende Spalten per ALTER TABLE nachziehen
  3. Spezielle Schema-Fixes (Shares, BIGINT, E-Mail, Nullable-Spalten, Typ-Erweiterungen, Indizes)
  4. Daten-Backfills, Token-Hashing, Team/Kalender-Deduplizierung & SystemSettings-Seeds

Aufruf:
  python migrations/migrate_to_3_5_4.py
  python migrations/migrate_to_3_5_4.py --force
  python migrations/run_all.py
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import sys
import traceback
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import Column, inspect, text
from sqlalchemy.schema import CreateColumn

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Einmal-Marker: verhindert Doppel-Lauf nach erfolgreichem 3.5.4-Sync
_SYNC_MARKER = "_internal_full_schema_sync_v3_5_4"
_PREVIOUS_SYNC_MARKERS = (
    "_internal_full_schema_sync_v1",
    "_internal_full_schema_sync_v3_1_0",
)

# Legacy-Schrittnamen - nach erfolgreichem Lauf als angewendet markieren,
# falls jemand noch Tracking-Einträge aus der alten Einzel-Skript-Zeit erwartet.
_LEGACY_STEP_MARKERS = (
    "migrate_calendar_sync.py",
    "migrate_to_2_4_3.py",
    "migrate_to_2_5_0_events.py",
    "migrate_to_2_6_0_shares.py",
    "migrate_to_2_7_0_multi_calendars.py",
    "migrate_to_2_7_0_private_files.py",
    "migrate_to_2_7_1_folder_favorites.py",
    "migrate_to_2_7_2_chat_pins.py",
    "migrate_to_2_7_3_manual_folders.py",
    "migrate_to_2_7_4_inventory_checkouts.py",
    "migrate_to_2_7_5_checkout_contact_email.py",
    "migrate_to_2_7_6_booking_notifications.py",
    "migrate_to_2_7_7_checkout_event_link.py",
    "migrate_to_2_7_8_credential_favorites.py",
    "migrate_to_2_7_9_contact_favorites.py",
    "migrate_to_2_7_10_file_edit_locks.py",
    "migrate_to_2_7_11_inventory_counted_quantity.py",
    "migrate_to_2_7_12_booking_messages.py",
    "migrate_to_2_7_13_booking_message_notifications.py",
    "migrate_to_2_7_13_checkout_item_source_set.py",
    "migrate_to_3_0_0.py",
    "migrate_to_3_0_0_whats_new.py",
    "migrate_to_3_0_1_full_upgrade.py",
    "migrate_google_login.py",
    "migrate_mailbox_provider_oauth.py",
    "migrate_mailbox_wizard_ux.py",
    "migrate_to_multi_mailbox.py",
    "migrate_to_3_1_0_file_storage_quotas.py",
    "migrate_to_3_1_1_events_calendar.py",
    "migrate_to_3_1_1_fix_email_attachments.py",
    "migrate_to_3_1_2_checkout_email_flags.py",
    "migrate_to_3_1_0.py",
    "migrate_to_3_2_0.py",
    "migrate_to_3_3_1.py",
    "migrate_to_3_3_2.py",
    "migrate_to_3_3_3.py",
    "migrate_to_3_3_4.py",
    "migrate_to_3_3_5.py",
    "migrate_to_3_3_6.py",
    "migrate_to_3_3_7.py",
    "migrate_to_3_3_8.py",
    "migrate_to_3_3_9.py",
    "migrate_to_3_4_0.py",
    "migrate_to_3_4_1.py",
    "migrate_to_3_4_2.py",
    "migrate_to_3_4_3.py",
    "migrate_to_3_4_4.py",
    "migrate_to_3_4_5.py",
    "migrate_to_3_4_6.py",
    "migrate_to_3_4_7.py",
    "migrate_to_3_4_8.py",
    "migrate_to_3_4_9.py",
    "migrate_to_3_4_10.py",
    "migrate_to_3_4_11.py",
    "migrate_to_3_4_12.py",
    "migrate_to_3_4_13.py",
    "migrate_to_3_4_14.py",
    "migrate_to_3_4_15.py",
    "migrate_to_3_4_16.py",
    "migrate_to_3_4_17.py",
    "migrate_to_3_5_0.py",
    "migrate_to_3_5_1.py",
    "migrate_to_3_5_2.py",
    "migrate_to_3_5_3.py",
)


class MigrationReport:
    def __init__(self) -> None:
        self.ok: list[str] = []
        self.skipped: list[str] = []
        self.warnings: list[str] = []
        self.errors: list[str] = []

    def note_ok(self, msg: str) -> None:
        self.ok.append(msg)
        print(f"[OK] {msg}")

    def note_skip(self, msg: str) -> None:
        self.skipped.append(msg)
        print(f"[INFO] {msg}")

    def note_warn(self, msg: str) -> None:
        self.warnings.append(msg)
        print(f"[WARNUNG] {msg}")

    def note_error(self, msg: str) -> None:
        self.errors.append(msg)
        print(f"[FEHLER] {msg}")


def _safe_ident(name: str) -> str:
    if not _IDENT_RE.match(name or ""):
        raise ValueError(f"Ungültiger SQL-Identifier: {name!r}")
    return name


def _table_exists(engine, table_name: str) -> bool:
    return table_name in inspect(engine).get_table_names()


def _column_exists(engine, table_name: str, column_name: str) -> bool:
    if not _table_exists(engine, table_name):
        return False
    return column_name in {c["name"] for c in inspect(engine).get_columns(table_name)}


def _index_exists(engine, table_name: str, index_name: str) -> bool:
    if not _table_exists(engine, table_name):
        return False
    return any(idx.get("name") == index_name for idx in inspect(engine).get_indexes(table_name))


def _unique_exists(engine, table_name: str, name: str) -> bool:
    if not _table_exists(engine, table_name):
        return False
    try:
        if any(u.get("name") == name for u in inspect(engine).get_unique_constraints(table_name)):
            return True
    except Exception:
        pass
    return _index_exists(engine, table_name, name)


def _already_exists_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return any(
        needle in msg
        for needle in (
            "duplicate column",
            "already exists",
            "duplicate key name",
            "1060",
            "1050",
            "42s21",
        )
    )


def _compile_add_column_ddl(column: Column, dialect) -> str:
    """
    Baut ADD-COLUMN-DDL ohne Foreign Keys (FK später optional).
    NOT NULL ohne Default wird als NULL angelegt, damit Bestandsdaten nicht blockieren.
    """
    safe = Column(
        column.name,
        column.type,
        primary_key=False,
        autoincrement=False,
        nullable=True if (not column.nullable and column.server_default is None and column.default is None) else column.nullable,
        server_default=column.server_default,
    )
    # Boolean-Defaults aus Python-default übernehmen, wenn kein server_default gesetzt ist
    if safe.server_default is None and column.default is not None and column.default.is_scalar:
        try:
            from sqlalchemy.sql import false as sql_false
            from sqlalchemy.sql import true as sql_true

            val = column.default.arg
            if val is True:
                safe.server_default = sql_true()
                safe.nullable = column.nullable
            elif val is False:
                safe.server_default = sql_false()
                safe.nullable = column.nullable
            elif isinstance(val, (int, float, str)):
                from sqlalchemy.sql import literal

                safe.server_default = literal(val)
                safe.nullable = column.nullable
        except Exception:
            pass

    compiled = str(CreateColumn(safe).compile(dialect=dialect)).strip()
    # CreateColumn liefert "colname TYPE ..." - für ALTER TABLE ADD COLUMN geeignet
    return compiled


def step_import_models(report: MigrationReport) -> None:
    from app.utils.schema_init import import_all_models

    import_all_models()
    # Zusätzliche Modelle, die schema_init ggf. nicht vollständig lädt
    import app.models  # noqa: F401
    from app.models.api_token import ApiToken  # noqa: F401
    from app.models.comment import Comment, CommentMention  # noqa: F401
    from app.models.credential import Credential, CredentialFavorite, CredentialFolder  # noqa: F401
    from app.models.email import (  # noqa: F401
        EmailAttachment,
        EmailFolder,
        EmailMessage,
        EmailPermission,
        Mailbox,
        MailboxMembership,
        MailboxUserPref,
    )
    from app.models.file import (  # noqa: F401
        File,
        FileEditLock,
        FileStorageException,
        FileVersion,
        Folder,
        FolderFavorite,
        ResourceACL,
    )
    from app.models.guest import GuestShareAccess  # noqa: F401
    from app.models.media_downloader import MediaDownloadJob  # noqa: F401
    from app.models.music import MusicProviderToken, MusicQueue, MusicSettings, MusicWish  # noqa: F401
    from app.models.notification import (  # noqa: F401
        ChatNotificationSettings,
        NotificationLog,
        NotificationSettings,
        PushSubscription,
    )
    from app.models.onlyoffice_session import OnlyOfficeSession  # noqa: F401
    from app.models.role import UserModuleRole  # noqa: F401
    from app.models.shortlink import ShortLink  # noqa: F401
    from app.models.user import User  # noqa: F401
    from app.models.user_session import UserSession  # noqa: F401
    from app.models.whitelist import WhitelistEntry  # noqa: F401
    from app.models.wiki import WikiCategory, WikiFavorite, WikiPage, WikiPageVersion, WikiTag  # noqa: F401
    from app.models.app_password import AppPassword  # noqa: F401
    from app.models.booking import BookingRoom  # noqa: F401
    from app.models.booking_personal import (  # noqa: F401
        BookingPersonalEntry,
        BookingPersonalEvent,
        BookingPersonalField,
        BookingPersonalFile,
        BookingPersonalTemplate,
    )
    from app.models.email import MailboxAutoReply, MailboxAutoReplyLog  # noqa: F401
    from app.models.event import (  # noqa: F401
        Event,
        EventAppointment,
        EventBookingPersonalLink,
        EventDay,
        EventTodoItem,
        EventTodoList,
        event_rooms,
    )
    from app.models.inventory import DguvExamination, ProductDocument  # noqa: F401
    from app.models.kanban import (  # noqa: F401
        KanbanCardFieldEnabled,
        KanbanChecklistItem,
        KanbanCustomField,
        KanbanCustomFieldCategory,
    )
    from app.models.meetings import Meeting, MeetingInvite  # noqa: F401
    from app.models.passkey import UserPasskey  # noqa: F401
    from app.models.protocol import Protocol, ProtocolAgendaItem  # noqa: F401
    from app.models.team import Team, TeamInviteCode, TeamMember, TeamModuleSetting  # noqa: F401

    report.note_ok("Alle Modelle geladen")


def step_sync_tables(db, report: MigrationReport) -> None:
    from app.utils.schema_init import ensure_all_tables

    try:
        db.create_all()
        report.note_ok("db.create_all() ausgeführt")
    except Exception as exc:
        report.note_warn(f"db.create_all() teilweise fehlgeschlagen: {exc}")

    ok, missing = ensure_all_tables(db)
    if ok:
        report.note_ok("Kritische Tabellen vollständig")
    else:
        report.note_error(f"Kritische Tabellen fehlen weiterhin: {', '.join(missing)}")

    # Alle Metadata-Tabellen einzeln nachziehen (auch nicht-kritische)
    inspector = inspect(db.engine)
    existing = set(inspector.get_table_names())
    for table_name, table in db.metadata.tables.items():
        if table_name in existing:
            continue
        try:
            table.create(db.engine, checkfirst=True)
            report.note_ok(f"Tabelle angelegt: {table_name}")
        except Exception as exc:
            if _already_exists_error(exc):
                report.note_skip(f"Tabelle {table_name} existiert bereits")
            else:
                report.note_warn(f"Tabelle {table_name} nicht anlegbar: {exc}")


def step_sync_columns(db, report: MigrationReport) -> None:
    engine = db.engine
    dialect = engine.dialect
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())

    added = 0
    for table_name, table in db.metadata.tables.items():
        if table_name not in existing_tables:
            continue
        try:
            existing_cols = {c["name"] for c in inspector.get_columns(table_name)}
        except Exception as exc:
            report.note_warn(f"Spalten von {table_name} nicht lesbar: {exc}")
            continue

        for column in table.columns:
            if column.name in existing_cols:
                continue
            # Autoincrement-PKs nicht per ADD nachziehen
            if column.primary_key:
                report.note_warn(
                    f"{table_name}.{column.name} fehlt als PK - bitte manuell prüfen"
                )
                continue
            try:
                ddl = _compile_add_column_ddl(column, dialect)
                table_sql = _safe_ident(table_name)
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {table_sql} ADD COLUMN {ddl}"))
                added += 1
                report.note_ok(f"Spalte hinzugefügt: {table_name}.{column.name}")
                existing_cols.add(column.name)
            except Exception as exc:
                if _already_exists_error(exc):
                    report.note_skip(f"{table_name}.{column.name} existiert bereits")
                    existing_cols.add(column.name)
                else:
                    report.note_warn(
                        f"Spalte {table_name}.{column.name} nicht hinzufügbar: {exc}"
                    )

        # Inspector-Cache invalidieren für nächste Tabelle
        try:
            inspector = inspect(engine)
        except Exception:
            pass

    if added == 0:
        report.note_skip("Keine fehlenden Spalten - Schema aktuell")
    else:
        report.note_ok(f"{added} Spalte(n) nachgezogen")


def step_fix_public_shares_constraint(db, report: MigrationReport) -> None:
    """Entfernt veraltetes Unique(resource_type, resource_id, mode) aus 2.5."""
    engine = db.engine
    if not _table_exists(engine, "public_shares"):
        report.note_skip("public_shares fehlt - Constraint-Fix übersprungen")
        return

    constraint_name = "uq_public_share_resource_mode"
    dialect = engine.dialect.name

    if dialect == "sqlite":
        # SQLite: nur wenn Constraint noch als Unique-Index existiert
        if not _unique_exists(engine, "public_shares", constraint_name):
            # Prüfe ob irgendein Unique auf (resource_type, resource_id, mode) liegt
            try:
                uniques = inspect(engine).get_unique_constraints("public_shares")
                has_triple = any(
                    set(u.get("column_names") or [])
                    >= {"resource_type", "resource_id", "mode"}
                    for u in uniques
                )
            except Exception:
                has_triple = False
            if not has_triple:
                report.note_skip("public_shares Unique-Constraint bereits entfernt")
                return
        report.note_warn(
            "SQLite: Unique auf public_shares ggf. noch aktiv - "
            "bei Problemen Tabelle manuell neu aufbauen"
        )
        return

    if not _unique_exists(engine, "public_shares", constraint_name):
        report.note_skip(f"{constraint_name} nicht vorhanden")
        return

    with engine.begin() as conn:
        try:
            conn.execute(text(f"ALTER TABLE public_shares DROP INDEX `{constraint_name}`"))
            report.note_ok(f"Index {constraint_name} entfernt")
            return
        except Exception:
            pass
        try:
            conn.execute(
                text(f"ALTER TABLE public_shares DROP CONSTRAINT `{constraint_name}`")
            )
            report.note_ok(f"Constraint {constraint_name} entfernt")
        except Exception as exc:
            report.note_warn(f"Constraint {constraint_name} nicht entfernt: {exc}")


def step_ensure_bigint_file_sizes(db, report: MigrationReport) -> None:
    engine = db.engine
    dialect = engine.dialect.name
    if dialect == "sqlite":
        report.note_skip("SQLite Integer dynamisch - BIGINT-ALTER unnötig")
        return

    for table_name, column_name in (("files", "file_size"), ("file_versions", "file_size")):
        if not _column_exists(engine, table_name, column_name):
            continue
        type_name = ""
        for col in inspect(engine).get_columns(table_name):
            if col["name"] == column_name:
                type_name = str(col["type"]).upper()
                break
        if "BIGINT" in type_name:
            report.note_skip(f"{table_name}.{column_name} bereits BIGINT")
            continue
        try:
            with engine.begin() as conn:
                if dialect in ("mysql", "mariadb"):
                    conn.execute(
                        text(
                            f"ALTER TABLE {_safe_ident(table_name)} "
                            f"MODIFY COLUMN {_safe_ident(column_name)} BIGINT NOT NULL"
                        )
                    )
                elif dialect == "postgresql":
                    conn.execute(
                        text(
                            f"ALTER TABLE {_safe_ident(table_name)} "
                            f"ALTER COLUMN {_safe_ident(column_name)} TYPE BIGINT"
                        )
                    )
                else:
                    report.note_skip(f"{table_name}.{column_name}: Dialekt {dialect}")
                    continue
            report.note_ok(f"{table_name}.{column_name} -> BIGINT")
        except Exception as exc:
            report.note_warn(f"BIGINT-Konvertierung {table_name}.{column_name}: {exc}")


def step_repair_email_attachments(db, report: MigrationReport) -> None:
    """Repariert verwaiste/unlesbare email_attachments (MySQL 1932)."""
    engine = db.engine
    table_name = "email_attachments"
    if not _table_exists(engine, table_name):
        try:
            from app.models.email import EmailAttachment

            EmailAttachment.__table__.create(engine, checkfirst=True)
            report.note_ok("email_attachments neu angelegt")
        except Exception as exc:
            report.note_warn(f"email_attachments nicht anlegbar: {exc}")
        return

    try:
        with engine.connect() as conn:
            conn.execute(text(f"SELECT 1 FROM {_safe_ident(table_name)} LIMIT 1"))
        report.note_skip("email_attachments lesbar")
        return
    except Exception:
        pass

    dialect = engine.dialect.name
    if dialect not in ("mysql", "mariadb"):
        report.note_warn("email_attachments unlesbar - bitte manuell prüfen")
        return

    try:
        from app.models.email import EmailAttachment

        with engine.begin() as conn:
            bak = f"{table_name}_bak_mig"
            try:
                conn.execute(text(f"RENAME TABLE `{table_name}` TO `{bak}`"))
                report.note_ok(f"Alte Tabelle umbenannt nach {bak}")
            except Exception:
                conn.execute(text(f"DROP TABLE IF EXISTS `{table_name}`"))
                report.note_ok("Orphan email_attachments gedroppt")
        EmailAttachment.__table__.create(engine, checkfirst=True)
        report.note_ok("email_attachments neu erstellt")
    except Exception as exc:
        report.note_error(f"email_attachments-Repair fehlgeschlagen: {exc}")


def _seed_setting(db, key: str, value: str, description: str = "") -> bool:
    from app.models.settings import SystemSettings

    existing = SystemSettings.query.filter_by(key=key).first()
    if existing:
        return False
    db.session.add(
        SystemSettings(key=key, value=value, description=description or None)
    )
    return True


def step_seed_settings(db, report: MigrationReport) -> None:
    seeds = [
        ("calendar_multi_enabled", "False", "Multi-Kalender aktiv"),
        ("calendar_personal_enabled", "False", "Private Kalender aktiv"),
        ("calendar_team_enabled", "False", "Team-Kalender aktiv"),
        ("calendar_export_enabled", "True", "Kalender-Export aktiv"),
        ("calendar_import_enabled", "True", "Kalender-Import aktiv"),
        ("files_private_folders_enabled", "False", "Private Ordner aktiv"),
        ("files_team_folders_enabled", "False", "Team-Ablagen aktiv"),
        ("files_max_file_size_bytes", "104857600", "Max. Dateigröße Bytes"),
        ("files_storage_quota_enabled", "false", "Speicherkontingente aktiv"),
        ("files_storage_quota_bytes", "16106127360", "Standard-Kontingent Bytes"),
        ("module_assessment", "True", "Assessment-Modul"),
        ("default_language", "de", "Standard-Sprache"),
        ("email_multi_enabled", "False", "Multi-Postfach aktiv"),
        ("email_max_private_mailboxes", "3", "Max. private Postfächer pro Nutzer"),
        ("email_compose_html_design_default", "True", "Standard: HTML-Design beim Verfassen"),
        ("credentials_allow_private", "true", "Zugangsdaten: Privat"),
        ("credentials_allow_team", "true", "Zugangsdaten: Team"),
        ("credentials_allow_public", "true", "Zugangsdaten: Public"),
        ("manuals_allow_private", "true", "Handbücher: Privat"),
        ("manuals_allow_team", "true", "Handbücher: Team"),
        ("manuals_allow_public", "true", "Handbücher: Public"),
        ("contacts_allow_private", "true", "Kontakte: Privat"),
        ("contacts_allow_team", "true", "Kontakte: Team"),
        ("contacts_allow_public", "true", "Kontakte: Public"),
        ("wiki_allow_private", "true", "Wiki: Privat"),
        ("wiki_allow_team", "true", "Wiki: Team"),
        ("wiki_allow_public", "true", "Wiki: Public"),
        ("shortlinks_allow_private", "true", "Kurzlinks: Privat"),
        ("shortlinks_allow_team", "true", "Kurzlinks: Team"),
        ("shortlinks_allow_public", "true", "Kurzlinks: Public"),
    ]
    created = 0
    for key, value, desc in seeds:
        try:
            if _seed_setting(db, key, value, desc):
                created += 1
        except Exception as exc:
            report.note_warn(f"Setting {key}: {exc}")
            db.session.rollback()
    try:
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        report.note_warn(f"Settings-Commit: {exc}")
        return
    if created:
        report.note_ok(f"{created} SystemSettings angelegt")
    else:
        report.note_skip("SystemSettings bereits vorhanden")


def step_backfill_private_files_space(db, report: MigrationReport) -> None:
    engine = db.engine
    with engine.begin() as conn:
        for table_name in ("folders", "files"):
            if not _column_exists(engine, table_name, "space"):
                continue
            result = conn.execute(
                text(
                    f"UPDATE {_safe_ident(table_name)} SET space='public' "
                    f"WHERE space IS NULL OR space=''"
                )
            )
            report.note_ok(
                f"{table_name}.space Backfill ({result.rowcount or 0} Zeilen)"
            )


def step_backfill_contacts_sort_name(db, report: MigrationReport) -> None:
    engine = db.engine
    if not _column_exists(engine, "contacts", "sort_name"):
        return
    if not _column_exists(engine, "contacts", "name"):
        return
    with engine.begin() as conn:
        result = conn.execute(
            text(
                "UPDATE contacts SET sort_name = name "
                "WHERE sort_name IS NULL OR TRIM(sort_name) = ''"
            )
        )
    report.note_ok(f"contacts.sort_name initialisiert ({result.rowcount or 0})")


def step_backfill_multi_calendars(db, report: MigrationReport) -> None:
    if not _table_exists(db.engine, "calendars"):
        report.note_skip("calendars fehlt - Multi-Kalender-Backfill übersprungen")
        return
    if not _column_exists(db.engine, "calendar_events", "calendar_id"):
        report.note_skip("calendar_events.calendar_id fehlt")
        return

    try:
        from app.models.calendar import Calendar, CalendarEvent, CalendarSyncSource
        from app.models.user import User
        from app.utils.multi_calendars import (
            DEFAULT_IMPORT_COLOR,
            DEFAULT_PUBLIC_COLOR,
            PUBLIC_CALENDAR_NAME,
            _color_for_user,
        )

        public = Calendar.query.filter_by(calendar_type="public").first()
        if not public:
            public = Calendar(
                name=PUBLIC_CALENDAR_NAME,
                calendar_type="public",
                owner_id=None,
                color=DEFAULT_PUBLIC_COLOR,
            )
            db.session.add(public)
            db.session.flush()
            report.note_ok("Public-Kalender angelegt")
        else:
            report.note_skip("Public-Kalender existiert")

        updated = (
            CalendarEvent.query.filter(CalendarEvent.calendar_id.is_(None))
            .update({CalendarEvent.calendar_id: public.id}, synchronize_session=False)
        )
        db.session.commit()
        report.note_ok(f"{updated} Events -> Public-Kalender")

        created_personal = 0
        for user in User.query.filter_by(is_active=True).all():
            existing = Calendar.query.filter_by(
                calendar_type="personal", owner_id=user.id
            ).first()
            if existing:
                continue
            db.session.add(
                Calendar(
                    name=user.full_name or f"User {user.id}",
                    calendar_type="personal",
                    owner_id=user.id,
                    color=_color_for_user(user.id),
                )
            )
            created_personal += 1
        db.session.commit()
        report.note_ok(f"{created_personal} Personal-Kalender angelegt")

        if _table_exists(db.engine, "calendar_sync_sources"):
            for source in CalendarSyncSource.query.all():
                cal = Calendar.query.filter_by(sync_source_id=source.id).first()
                if not cal:
                    cal = Calendar(
                        name=source.name,
                        calendar_type="imported",
                        owner_id=source.created_by,
                        sync_source_id=source.id,
                        color=DEFAULT_IMPORT_COLOR,
                    )
                    db.session.add(cal)
                    db.session.flush()
                moved = (
                    CalendarEvent.query.filter_by(sync_source_id=source.id)
                    .update(
                        {CalendarEvent.calendar_id: cal.id},
                        synchronize_session=False,
                    )
                )
                if moved:
                    report.note_ok(f"{moved} Sync-Events -> Kalender {cal.id}")
            db.session.commit()
    except Exception as exc:
        db.session.rollback()
        report.note_warn(f"Multi-Kalender-Backfill: {exc}")


def step_backfill_events_calendar(db, report: MigrationReport) -> None:
    engine = db.engine
    if not _table_exists(engine, "calendars"):
        return
    if not _column_exists(engine, "calendar_events", "calendar_id"):
        return

    events_name = "Veranstaltungen"
    events_color = "#e85d04"
    with engine.begin() as conn:
        row = conn.execute(
            text("SELECT id FROM calendars WHERE calendar_type = 'events' LIMIT 1")
        ).fetchone()
        if row:
            events_id = row[0]
            report.note_skip(f"Veranstaltungen-Kalender existiert (id={events_id})")
        else:
            conn.execute(
                text(
                    "INSERT INTO calendars (name, calendar_type, owner_id, color, created_at) "
                    "VALUES (:name, 'events', NULL, :color, CURRENT_TIMESTAMP)"
                ),
                {"name": events_name, "color": events_color},
            )
            row = conn.execute(
                text("SELECT id FROM calendars WHERE calendar_type = 'events' LIMIT 1")
            ).fetchone()
            events_id = row[0]
            report.note_ok(f"Veranstaltungen-Kalender angelegt (id={events_id})")

        public_row = conn.execute(
            text("SELECT id FROM calendars WHERE calendar_type = 'public' LIMIT 1")
        ).fetchone()
        if not public_row:
            return
        public_id = public_row[0]
        moved = 0
        if _column_exists(engine, "calendar_events", "booking_request_id"):
            result = conn.execute(
                text(
                    "UPDATE calendar_events SET calendar_id = :events_id "
                    "WHERE calendar_id = :public_id AND booking_request_id IS NOT NULL"
                ),
                {"events_id": events_id, "public_id": public_id},
            )
            moved += result.rowcount or 0
        if _table_exists(engine, "event_appointments") and _column_exists(
            engine, "event_appointments", "calendar_event_id"
        ):
            result = conn.execute(
                text(
                    "UPDATE calendar_events SET calendar_id = :events_id "
                    "WHERE calendar_id = :public_id "
                    "AND id IN ("
                    "  SELECT calendar_event_id FROM event_appointments "
                    "  WHERE calendar_event_id IS NOT NULL"
                    ")"
                ),
                {"events_id": events_id, "public_id": public_id},
            )
            moved += result.rowcount or 0
        report.note_ok(f"{moved} Termine -> Veranstaltungen-Kalender")


def step_backfill_module_visibility(db, report: MigrationReport) -> None:
    engine = db.engine
    tables = (
        ("credentials", "public"),
        ("contacts", "public"),
        ("wiki_pages", "public"),
        ("manuals", "public"),
        ("short_links", "private"),
    )
    with engine.begin() as conn:
        for table_name, default_vis in tables:
            if not _column_exists(engine, table_name, "visibility"):
                continue
            result = conn.execute(
                text(
                    f"UPDATE {_safe_ident(table_name)} SET visibility=:vis "
                    f"WHERE visibility IS NULL OR TRIM(visibility) = ''"
                ),
                {"vis": default_vis},
            )
            report.note_ok(
                f"{table_name}.visibility Backfill ({result.rowcount or 0} Zeilen → {default_vis})"
            )


def step_backfill_credential_favorites(db, report: MigrationReport) -> None:
    engine = db.engine
    if not _table_exists(engine, "credential_favorites"):
        return
    if not _column_exists(engine, "credentials", "is_favorite"):
        return
    dialect = engine.dialect.name
    try:
        with engine.begin() as conn:
            if dialect == "sqlite":
                sql = """
                    INSERT OR IGNORE INTO credential_favorites (user_id, credential_id, created_at)
                    SELECT created_by, id, CURRENT_TIMESTAMP
                    FROM credentials
                    WHERE is_favorite = 1
                """
            else:
                sql = """
                    INSERT IGNORE INTO credential_favorites (user_id, credential_id, created_at)
                    SELECT created_by, id, CURRENT_TIMESTAMP
                    FROM credentials
                    WHERE is_favorite = 1
                """
            result = conn.execute(text(sql))
        report.note_ok(
            f"Legacy Credential-Favoriten migriert ({result.rowcount or 0})"
        )
    except Exception as exc:
        report.note_warn(f"Credential-Favoriten-Backfill: {exc}")


def step_migrate_dropboxes(db, report: MigrationReport) -> None:
    engine = db.engine
    if not _table_exists(engine, "folders") or not _table_exists(engine, "public_shares"):
        return
    if not _column_exists(engine, "folders", "is_dropbox"):
        return
    if not _column_exists(engine, "folders", "dropbox_token"):
        return

    dialect = engine.dialect.name
    try:
        with engine.begin() as conn:
            rows = conn.execute(
                text(
                    """
                    SELECT id, dropbox_token, dropbox_password_hash, created_by
                    FROM folders
                    WHERE is_dropbox = 1
                      AND dropbox_token IS NOT NULL
                      AND dropbox_token != ''
                    """
                )
            ).fetchall()
            migrated = 0
            for row in rows:
                folder_id, token, password_hash, created_by = (
                    row[0],
                    row[1],
                    row[2],
                    row[3],
                )
                exists = conn.execute(
                    text(
                        "SELECT id FROM public_shares "
                        "WHERE resource_type='folder' AND resource_id=:rid AND mode='dropbox' "
                        "LIMIT 1"
                    ),
                    {"rid": folder_id},
                ).fetchone()
                if exists:
                    continue
                if dialect == "sqlite":
                    conn.execute(
                        text(
                            """
                            INSERT INTO public_shares (
                                resource_type, resource_id, mode, token, enabled,
                                password_hash, created_by, created_at, label
                            ) VALUES (
                                'folder', :rid, 'dropbox', :token, 1,
                                :pw, :uid, CURRENT_TIMESTAMP, 'Dropbox'
                            )
                            """
                        ),
                        {
                            "rid": folder_id,
                            "token": token,
                            "pw": password_hash,
                            "uid": created_by,
                        },
                    )
                else:
                    conn.execute(
                        text(
                            """
                            INSERT INTO public_shares (
                                resource_type, resource_id, mode, token, enabled,
                                password_hash, created_by, created_at, label
                            ) VALUES (
                                'folder', :rid, 'dropbox', :token, 1,
                                :pw, :uid, CURRENT_TIMESTAMP, 'Dropbox'
                            )
                            """
                        ),
                        {
                            "rid": folder_id,
                            "token": token,
                            "pw": password_hash,
                            "uid": created_by,
                        },
                    )
                migrated += 1
        report.note_ok(f"{migrated} Dropbox-Ordner -> public_shares")
    except Exception as exc:
        report.note_warn(f"Dropbox-Migration: {exc}")


def step_assessment_defaults(db, report: MigrationReport) -> None:
    try:
        from app.blueprints.assessment.migration import run_assessment_migrations
        from app.models.assessment import AssessmentAppSetting, AssessmentRole

        default_roles = [
            "Administrator",
            "Bewerter",
            "Betrachter",
            "Inspektor",
            "Verwarner",
        ]
        for role_name in default_roles:
            if not AssessmentRole.query.filter_by(name=role_name).first():
                db.session.add(AssessmentRole(name=role_name))
        assessment_defaults = {
            "welcome_title": "Willkommen im Bewertungstool",
            "welcome_subtitle": "Bewerten, Ränge prüfen und Verwaltung - alles an einem Ort.",
            "ranking_active_mode": "standard",
            "ranking_sort_mode": "total",
        }
        for key, value in assessment_defaults.items():
            if not AssessmentAppSetting.query.filter_by(setting_key=key).first():
                db.session.add(
                    AssessmentAppSetting(setting_key=key, setting_value=value)
                )
        db.session.commit()
        run_assessment_migrations()
        report.note_ok("Assessment-Defaults / Migrationen")
    except Exception as exc:
        db.session.rollback()
        report.note_warn(f"Assessment-Migration übersprungen: {exc}")


def step_google_login_index(db, report: MigrationReport) -> None:
    """Unique-Index users.google_sub (Spalten kommen über step_sync_columns)."""
    engine = db.engine
    if not _column_exists(engine, "users", "google_sub"):
        report.note_skip("users.google_sub fehlt - Index übersprungen")
        return
    if _index_exists(engine, "users", "uq_users_google_sub"):
        report.note_skip("uq_users_google_sub bereits vorhanden")
        return
    dialect = engine.dialect.name
    try:
        with engine.begin() as conn:
            if dialect == "sqlite":
                conn.execute(
                    text(
                        "CREATE UNIQUE INDEX IF NOT EXISTS uq_users_google_sub "
                        "ON users(google_sub)"
                    )
                )
            else:
                conn.execute(
                    text("CREATE UNIQUE INDEX uq_users_google_sub ON users(google_sub)")
                )
        report.note_ok("Unique-Index users.google_sub")
    except Exception as exc:
        if _already_exists_error(exc):
            report.note_skip("uq_users_google_sub existiert bereits")
        else:
            report.note_warn(f"Index google_sub: {exc}")


def step_multi_mailbox_indexes(db, report: MigrationReport) -> None:
    """
    Multi-Postfach: alte Unique(name) auf email_folders entfernen und
    Unique(name, mailbox_id) anlegen (MySQL/MariaDB).
    Spalten/Tabellen kommen über step_sync_tables/columns.
    """
    engine = db.engine
    dialect = engine.dialect.name
    if dialect == "sqlite":
        report.note_skip("SQLite: email_folders Unique-Anpassung ohne Rebuild übersprungen")
        return
    if not _table_exists(engine, "email_folders"):
        report.note_skip("email_folders fehlt - Index-Fix übersprungen")
        return

    try:
        indexes = inspect(engine).get_indexes("email_folders")
        for idx in indexes:
            cols = idx.get("column_names") or []
            if idx.get("unique") and cols == ["name"]:
                name = idx.get("name")
                if not name:
                    continue
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE email_folders DROP INDEX `{name}`"))
                report.note_ok(f"Alten Unique-Index {name} auf email_folders.name entfernt")
    except Exception as exc:
        report.note_warn(f"Unique-Index Anpassung email_folders: {exc}")

    if _unique_exists(engine, "email_folders", "uq_email_folder_name_mailbox"):
        report.note_skip("uq_email_folder_name_mailbox bereits vorhanden")
        return
    if not _column_exists(engine, "email_folders", "mailbox_id"):
        report.note_skip("email_folders.mailbox_id fehlt - Unique übersprungen")
        return
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "ALTER TABLE email_folders "
                    "ADD UNIQUE KEY uq_email_folder_name_mailbox (name, mailbox_id)"
                )
            )
        report.note_ok("Unique (name, mailbox_id) auf email_folders")
    except Exception as exc:
        if _already_exists_error(exc):
            report.note_skip("uq_email_folder_name_mailbox existiert bereits")
        else:
            report.note_warn(f"Unique (name, mailbox_id): {exc}")


_HOT_INDEXES_3_3_8 = (
    ("ix_email_messages_mailbox_folder_received", "email_messages", ("mailbox_id", "folder", "received_at")),
    ("ix_email_messages_folder_is_read", "email_messages", ("folder", "is_read")),
    ("ix_email_messages_folder", "email_messages", ("folder",)),
    ("ix_email_attachments_email_id", "email_attachments", ("email_id",)),
    ("ix_chat_messages_chat_id", "chat_messages", ("chat_id",)),
    ("ix_chat_messages_chat_created", "chat_messages", ("chat_id", "created_at")),
    ("ix_chat_members_chat_id", "chat_members", ("chat_id",)),
    ("ix_chat_members_user_id", "chat_members", ("user_id",)),
    ("ix_files_folder_id", "files", ("folder_id",)),
    ("ix_files_is_current", "files", ("is_current",)),
    ("ix_files_deleted_at", "files", ("deleted_at",)),
    ("ix_files_folder_deleted", "files", ("folder_id", "deleted_at")),
    ("ix_folders_parent_id", "folders", ("parent_id",)),
    ("ix_folders_deleted_at", "folders", ("deleted_at",)),
    ("ix_resource_acl_type_id", "resource_acl", ("resource_type", "resource_id")),
    ("ix_resource_acl_grantee_user_id", "resource_acl", ("grantee_user_id",)),
    ("ix_resource_acl_grantee_team_id", "resource_acl", ("grantee_team_id",)),
)


def _create_index_if_missing(
    db,
    report: MigrationReport,
    name: str,
    table: str,
    columns: tuple[str, ...],
    *,
    unique: bool = False,
) -> None:
    inspector = inspect(db.engine)
    if table not in set(inspector.get_table_names()):
        report.note_skip(f"{table} fehlt - Index {name} übersprungen")
        return

    existing_cols = {c["name"] for c in inspector.get_columns(table)}
    missing = [c for c in columns if c not in existing_cols]
    if missing:
        report.note_skip(f"{name}: Spalten fehlen ({', '.join(missing)})")
        return

    for idx in inspector.get_indexes(table) or []:
        if idx.get("name") == name or (not unique and tuple(idx.get("column_names") or ()) == columns):
            report.note_skip(f"{name} bereits vorhanden")
            return

    dialect = db.engine.dialect.name
    quote = '"' if dialect == "sqlite" else "`"
    cols_sql = ", ".join(f"{quote}{_safe_ident(c)}{quote}" for c in columns)
    table_sql = f"{quote}{_safe_ident(table)}{quote}"
    idx_sql = f"{quote}{_safe_ident(name)}{quote}"
    kind = "UNIQUE INDEX" if unique else "INDEX"
    if_not_exists = "IF NOT EXISTS " if dialect in ("sqlite", "postgresql") else ""

    try:
        with db.engine.begin() as conn:
            conn.execute(text(f"CREATE {kind} {if_not_exists}{idx_sql} ON {table_sql} ({cols_sql})"))
        report.note_ok(f"Index {name} angelegt")
    except Exception as exc:
        if _already_exists_error(exc):
            report.note_skip(f"{name} bereits vorhanden")
        else:
            report.note_warn(f"Index {name}: {exc}")


def _make_columns_nullable(
    db,
    report: MigrationReport,
    table_name: str,
    col_mysql_types: dict[str, str],
) -> None:
    inspector = inspect(db.engine)
    if table_name not in set(inspector.get_table_names()):
        report.note_skip(f"{table_name} fehlt - Nullable-Fix übersprungen")
        return

    cols = {c["name"]: c for c in inspector.get_columns(table_name)}
    to_nullable: list[str] = []
    for name in col_mysql_types:
        info = cols.get(name)
        if info is None:
            report.note_warn(f"{table_name}.{name} fehlt")
        elif info.get("nullable"):
            report.note_skip(f"{table_name}.{name} bereits nullable")
        else:
            to_nullable.append(name)

    if not to_nullable:
        return

    dialect = db.engine.dialect.name
    if dialect == "sqlite":
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        with db.engine.begin() as conn:
            op = Operations(MigrationContext.configure(conn))
            with op.batch_alter_table(table_name) as batch_op:
                for name in to_nullable:
                    batch_op.alter_column(name, nullable=True)
                    report.note_ok(f"{table_name}.{name} -> nullable (sqlite batch)")
    elif dialect in ("mysql", "mariadb"):
        with db.engine.begin() as conn:
            for name in to_nullable:
                conn.execute(
                    text(
                        f"ALTER TABLE {_safe_ident(table_name)} "
                        f"MODIFY COLUMN {_safe_ident(name)} {col_mysql_types[name]} NULL"
                    )
                )
                report.note_ok(f"{table_name}.{name} -> nullable ({dialect})")
    else:
        with db.engine.begin() as conn:
            for name in to_nullable:
                conn.execute(
                    text(
                        f"ALTER TABLE {_safe_ident(table_name)} "
                        f"ALTER COLUMN {_safe_ident(name)} DROP NOT NULL"
                    )
                )
                report.note_ok(f"{table_name}.{name} -> nullable ({dialect})")


def step_3_3_1_users_onboarding(db, report: MigrationReport) -> None:
    """Ergänzt users.portal_onboarding_completed vor step_sync_columns und markiert Bestandskonten."""
    from app.models.user import User

    engine = db.engine
    table_name = User.__tablename__
    if not _table_exists(engine, table_name):
        report.note_skip("users fehlt - Onboarding-Spalte übersprungen")
        return

    column = User.__table__.c.portal_onboarding_completed
    if _column_exists(engine, table_name, column.name):
        report.note_skip("users.portal_onboarding_completed existiert bereits")
        return

    ddl = _compile_add_column_ddl(column, engine.dialect)
    with engine.begin() as conn:
        conn.execute(text(f"ALTER TABLE {_safe_ident(table_name)} ADD COLUMN {ddl}"))
        conn.execute(text(f"UPDATE {_safe_ident(table_name)} SET {column.name} = 1"))
    report.note_ok("users.portal_onboarding_completed ergänzt + Bestandskonten markiert")


def step_3_2_0_kanban_backfill(db, report: MigrationReport) -> None:
    """Aktiviert bestehende Board-Custom-Fields auf allen vorhandenen Karten (3.2.0)."""
    if not _table_exists(db.engine, "kanban_card_field_enabled"):
        report.note_skip("kanban_card_field_enabled fehlt")
        return
    with db.engine.begin() as conn:
        count = conn.execute(text("SELECT COUNT(*) FROM kanban_card_field_enabled")).scalar() or 0
        if count == 0:
            conn.execute(
                text(
                    """
                    INSERT INTO kanban_card_field_enabled (card_id, field_id)
                    SELECT c.id, f.id
                    FROM kanban_cards c
                    JOIN kanban_lists l ON l.id = c.list_id
                    JOIN kanban_custom_fields f ON f.board_id = l.board_id
                    WHERE f.card_id IS NULL
                    AND NOT EXISTS (
                        SELECT 1 FROM kanban_card_field_enabled e
                        WHERE e.card_id = c.id AND e.field_id = f.id
                    )
                    """
                )
            )
            report.note_ok("Bestehende Kanban Custom Fields auf allen Karten aktiviert")
        else:
            report.note_skip("kanban_card_field_enabled bereits befüllt")


def step_3_3_5_3_3_6_3_4_6_nullable_columns(db, report: MigrationReport) -> None:
    """Macht ProductDocument.file_path/file_name, Contact.email und ChatMessage.sender_id nullable."""
    _make_columns_nullable(
        db,
        report,
        "product_documents",
        {"file_path": "VARCHAR(500)", "file_name": "VARCHAR(255)"},
    )
    _make_columns_nullable(db, report, "contacts", {"email": "VARCHAR(255)"})
    _make_columns_nullable(db, report, "chat_messages", {"sender_id": "INT"})


def step_3_3_8_hot_indexes(db, report: MigrationReport) -> None:
    """Legt Hot-Column-/Composite-Indizes für E-Mail, Chat, Dateien und ACL an (3.3.8)."""
    for name, table, columns in _HOT_INDEXES_3_3_8:
        _create_index_if_missing(db, report, name, table, columns)


def step_3_3_9_meetings_setting(db, report: MigrationReport) -> None:
    """Stellt SystemSettings.module_meetings sicher (3.3.9)."""
    from app.models.settings import SystemSettings

    if not SystemSettings.query.filter_by(key="module_meetings").first():
        db.session.add(
            SystemSettings(
                key="module_meetings",
                value="True",
                description="Modul Meetings aktiviert",
            )
        )
        db.session.commit()
        report.note_ok("SystemSettings.module_meetings angelegt")
    else:
        report.note_skip("SystemSettings.module_meetings bereits vorhanden")


def step_3_4_0_3_4_4_widen_user_tokens(db, report: MigrationReport) -> None:
    """Erweitert users.password_reset_code und users.totp_recovery_code auf VARCHAR(128)."""
    engine = db.engine
    if not _table_exists(engine, "users"):
        report.note_skip("users fehlt - Token-Erweiterung übersprungen")
        return

    dialect = engine.dialect.name
    cols = {c["name"]: c for c in inspect(engine).get_columns("users")}

    for col_name in ("password_reset_code", "totp_recovery_code"):
        info = cols.get(col_name)
        if info is None:
            report.note_skip(f"users.{col_name} fehlt")
            continue
        col_type = str(info.get("type") or "").upper()
        if "128" in col_type or "TEXT" in col_type or "255" in col_type:
            report.note_skip(f"users.{col_name} bereits ausreichend ({col_type})")
            continue
        if dialect == "sqlite":
            report.note_skip(f"SQLite: users.{col_name} Typ-Erweiterung nicht nötig")
            continue
        with engine.begin() as conn:
            if dialect in ("mysql", "mariadb"):
                conn.execute(
                    text(f"ALTER TABLE users MODIFY COLUMN {col_name} VARCHAR(128) NULL")
                )
            else:
                conn.execute(
                    text(f"ALTER TABLE users ALTER COLUMN {col_name} TYPE VARCHAR(128)")
                )
        report.note_ok(f"users.{col_name} auf VARCHAR(128) erweitert")


def _looks_like_sha256_hex(value: str) -> bool:
    if not value or len(value) != 64:
        return False
    try:
        int(value, 16)
        return True
    except ValueError:
        return False


def step_3_4_1_hash_api_tokens(db, report: MigrationReport) -> None:
    """Hasht Klartext-API-Tokens auf SHA-256 + setzt token_prefix + Index (3.4.1)."""
    if not _table_exists(db.engine, "api_tokens"):
        report.note_skip("api_tokens fehlt")
        return

    _create_index_if_missing(
        db, report, "ix_api_tokens_token_prefix", "api_tokens", ("token_prefix",)
    )

    from app.models.api_token import ApiToken

    migrated = 0
    for row in ApiToken.query.all():
        raw = row.token or ""
        if _looks_like_sha256_hex(raw):
            continue
        row.token_prefix = raw[: ApiToken.PREFIX_LEN] if raw else None
        row.token = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        migrated += 1

    if migrated:
        db.session.commit()
        report.note_ok(f"{migrated} API-Token(s) gehasht")
    else:
        report.note_skip("Keine Klartext-API-Tokens zu hashen")


def step_3_4_2_mailbox_fernet_key(db, report: MigrationReport) -> None:
    """Schlüsselt Mailbox-Passwörter auf MAILBOX_ENCRYPTION_KEY um (3.4.2)."""
    from cryptography.fernet import Fernet

    from app.models.email import Mailbox
    from app.models.settings import SystemSettings
    from app.utils.encryption import read_encryption_key
    from app.utils.multi_mailboxes import (
        ENC_KEY_SETTING,
        decrypt_password,
        encrypt_password,
    )

    env_key = read_encryption_key("MAILBOX_ENCRYPTION_KEY")
    if env_key:
        try:
            Fernet(env_key)
        except Exception:
            report.note_warn("MAILBOX_ENCRYPTION_KEY ungültig - behandle als nicht gesetzt")
            env_key = None

    if not env_key:
        report.note_skip("MAILBOX_ENCRYPTION_KEY nicht gesetzt - Legacy-Keys bleiben nutzbar")
        return

    changed = 0
    failed = 0
    for mb in Mailbox.query.all():
        row_changed = False
        for field in ("smtp_password_enc", "imap_password_enc"):
            enc = getattr(mb, field, None)
            if not enc:
                continue
            plain = decrypt_password(enc)
            if plain is None:
                failed += 1
                report.note_warn(f"Mailbox {mb.id}: {field} nicht entschlüsselbar")
                continue
            new_enc = encrypt_password(plain)
            if new_enc != enc:
                setattr(mb, field, new_enc)
                row_changed = True
        if row_changed:
            changed += 1

    if changed:
        db.session.commit()
        report.note_ok(f"{changed} Mailbox(en) auf MAILBOX_ENCRYPTION_KEY umgeschlüsselt")
    else:
        report.note_skip("Keine Mailbox-Passwörter zum Umschlüsseln")

    if not failed:
        legacy = SystemSettings.query.filter_by(key=ENC_KEY_SETTING).first()
        if legacy:
            db.session.delete(legacy)
            db.session.commit()
            report.note_ok(f"SystemSettings.{ENC_KEY_SETTING} entfernt")


def step_3_4_3_3_4_8_3_4_14_ass_users_columns(db, report: MigrationReport) -> None:
    """Ergänzt Lockout- und Access-Spalten an ass_users, falls Tabelle existiert."""
    engine = db.engine
    if not _table_exists(engine, "ass_users"):
        report.note_skip("ass_users nicht vorhanden - übersprungen")
        return

    dialect = engine.dialect.name
    cols = {c["name"] for c in inspect(engine).get_columns("ass_users")}
    bool_def = (
        "TINYINT(1) NOT NULL DEFAULT 1"
        if dialect in ("mysql", "mariadb")
        else ("BOOLEAN NOT NULL DEFAULT TRUE" if dialect == "postgresql" else "BOOLEAN NOT NULL DEFAULT 1")
    )
    specs = [
        ("failed_login_attempts", "INT NOT NULL DEFAULT 0" if dialect in ("mysql", "mariadb") else "INTEGER NOT NULL DEFAULT 0"),
        ("failed_login_until", "DATETIME NULL" if dialect in ("mysql", "mariadb") else "DATETIME"),
        ("can_access_public", bool_def),
        ("can_access_private", bool_def),
        ("can_access_team", bool_def),
    ]
    for name, ddl in specs:
        if name in cols:
            continue
        with engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE ass_users ADD COLUMN {name} {ddl}"))
        report.note_ok(f"ass_users.{name} ergänzt")


def step_3_4_5_products_owner_index(db, report: MigrationReport) -> None:
    """Stellt Index ix_products_owner_user_id sicher (3.4.5)."""
    _create_index_if_missing(
        db, report, "ix_products_owner_user_id", "products", ("owner_user_id",)
    )


def step_3_4_12_app_passwords_username(db, report: MigrationReport) -> None:
    """Ergänzt Unique-Index und Username-Backfill auf app_passwords (3.4.12)."""
    if not _table_exists(db.engine, "app_passwords"):
        report.note_skip("app_passwords fehlt")
        return

    _create_index_if_missing(
        db,
        report,
        "ix_app_passwords_username",
        "app_passwords",
        ("username",),
        unique=True,
    )

    from app.models.app_password import AppPassword, build_app_username
    from app.models.user import User

    rows = AppPassword.query.filter(
        (AppPassword.username.is_(None)) | (AppPassword.username == "")
    ).all()
    filled = 0
    for row in rows:
        user = User.query.get(row.user_id)
        candidate = build_app_username(
            getattr(user, "first_name", None) if user else None,
            getattr(user, "last_name", None) if user else None,
            row.id,
        )
        clash = AppPassword.query.filter(
            AppPassword.username == candidate,
            AppPassword.id != row.id,
        ).first()
        if clash:
            candidate = f"{candidate}u{row.user_id}"
        row.username = candidate
        filled += 1

    if filled:
        db.session.commit()
        report.note_ok(f"{filled} App-Passwort-Username(s) nachgetragen")
    else:
        report.note_skip("Keine App-Passwort-Usernames nachzutragen")


def step_3_4_13_deduplicate_teams_and_calendars(db, report: MigrationReport) -> None:
    """Führt doppelte Teams zusammen und dedupliziert Team-Kalender (3.4.13)."""
    from app.models.calendar import Calendar, CalendarEvent
    from app.models.chat import Chat, ChatMember, ChatMessage
    from app.models.team import Team, TeamInviteCode, TeamMember, TeamModuleSetting
    from app.utils.multi_calendars import DEFAULT_TEAM_COLOR, get_public_calendar

    tables = set(inspect(db.engine).get_table_names())

    if "teams" in tables:
        by_name: dict[str, list[Team]] = defaultdict(list)
        for t in Team.query.order_by(Team.id.asc()).all():
            by_name[(t.name or "").strip().lower()].append(t)

        merged_teams = 0
        for team_list in by_name.values():
            if len(team_list) <= 1:
                continue

            sorted_teams = sorted(
                team_list,
                key=lambda t: (10 if t.leader_id is not None else 0) + len(t.members or []),
                reverse=True,
            )
            canonical = sorted_teams[0]
            canonical_member_ids = {m.user_id for m in canonical.members}

            for dup in sorted_teams[1:]:
                for m in list(dup.members):
                    if m.user_id not in canonical_member_ids:
                        canonical_member_ids.add(m.user_id)
                        db.session.add(TeamMember(team_id=canonical.id, user_id=m.user_id))
                    db.session.delete(m)

                TeamInviteCode.query.filter_by(team_id=dup.id).update(
                    {TeamInviteCode.team_id: canonical.id},
                    synchronize_session=False,
                )

                existing_mod_keys = {
                    s.module_key
                    for s in TeamModuleSetting.query.filter_by(team_id=canonical.id).all()
                }
                for ms in list(dup.module_settings):
                    if ms.module_key not in existing_mod_keys:
                        ms.team_id = canonical.id
                        existing_mod_keys.add(ms.module_key)
                    else:
                        db.session.delete(ms)

                dup_chat = Chat.query.filter_by(team_id=dup.id).first()
                canonical_chat = Chat.query.filter_by(team_id=canonical.id).first()
                if dup_chat:
                    if canonical_chat:
                        ChatMessage.query.filter_by(chat_id=dup_chat.id).update(
                            {ChatMessage.chat_id: canonical_chat.id},
                            synchronize_session=False,
                        )
                        ChatMember.query.filter_by(chat_id=dup_chat.id).delete(
                            synchronize_session=False
                        )
                        db.session.delete(dup_chat)
                    else:
                        dup_chat.team_id = canonical.id

                table_col_pairs = (
                    ("cloud_imports", "team_id"),
                    ("contacts", "team_id"),
                    ("credentials", "team_id"),
                    ("credential_shares", "team_id"),
                    ("duty_rosters", "team_id"),
                    ("duty_roster_shifts", "team_id"),
                    ("duty_roster_assignments", "team_id"),
                    ("duty_roster_columns", "team_id"),
                    ("duty_roster_notifications", "team_id"),
                    ("email_permissions", "team_id"),
                    ("excalidraw_rooms", "team_id"),
                    ("files", "team_id"),
                    ("folders", "team_id"),
                    ("file_shares", "grantee_team_id"),
                    ("kanban_boards", "team_id"),
                    ("manual_categories", "team_id"),
                    ("manual_articles", "team_id"),
                    ("protocols", "team_id"),
                    ("shortlinks", "team_id"),
                    ("surveys", "team_id"),
                    ("wiki_articles", "team_id"),
                )
                for tbl, col in table_col_pairs:
                    if tbl in tables:
                        try:
                            with db.engine.begin() as conn:
                                conn.execute(
                                    text(f"UPDATE {tbl} SET {col} = :cid WHERE {col} = :did"),
                                    {"cid": canonical.id, "did": dup.id},
                                )
                        except Exception:
                            pass

                Calendar.query.filter_by(calendar_type="team", team_id=dup.id).update(
                    {Calendar.team_id: canonical.id},
                    synchronize_session=False,
                )
                db.session.delete(dup)
                merged_teams += 1

        if merged_teams:
            db.session.commit()
            report.note_ok(f"{merged_teams} doppelte(s) Team(s) zusammengeführt")
        else:
            report.note_skip("Keine doppelten Teams vorhanden")

    if "calendars" in tables:
        public_cal = get_public_calendar()
        valid_team_ids = {t.id for t in Team.query.all()} if "teams" in tables else set()
        orphans = Calendar.query.filter(
            Calendar.calendar_type == "team",
            (~Calendar.team_id.in_(list(valid_team_ids) or [-1])) | (Calendar.team_id.is_(None)),
        ).all()
        for orphan in orphans:
            if public_cal and public_cal.id != orphan.id:
                CalendarEvent.query.filter_by(calendar_id=orphan.id).update(
                    {CalendarEvent.calendar_id: public_cal.id},
                    synchronize_session=False,
                )
            db.session.delete(orphan)

        merged_cals = 0
        if "teams" in tables:
            for team in Team.query.all():
                team_cals = (
                    Calendar.query.filter_by(calendar_type="team", team_id=team.id)
                    .order_by(Calendar.is_default.desc(), Calendar.id.asc())
                    .all()
                )
                if not team_cals:
                    db.session.add(
                        Calendar(
                            name=team.name or "Team-Kalender",
                            calendar_type="team",
                            team_id=team.id,
                            owner_id=team.leader_id,
                            color=team.color or DEFAULT_TEAM_COLOR,
                            is_default=True,
                        )
                    )
                else:
                    primary = team_cals[0]
                    primary.is_default = True
                    primary.name = team.name
                    if team.color:
                        primary.color = team.color
                    for extra in team_cals[1:]:
                        CalendarEvent.query.filter_by(calendar_id=extra.id).update(
                            {CalendarEvent.calendar_id: primary.id},
                            synchronize_session=False,
                        )
                        db.session.delete(extra)
                        merged_cals += 1

        db.session.commit()
        if merged_cals:
            report.note_ok(f"{merged_cals} überzählige Team-Kalender bereinigt")
        else:
            report.note_skip("Keine überzähligen Team-Kalender vorhanden")

    _create_index_if_missing(db, report, "uq_teams_name", "teams", ("name",), unique=True)
    _create_index_if_missing(
        db, report, "uq_calendars_team_id", "calendars", ("team_id",), unique=True
    )


def run_3_4_13_deduplication(db, report=None) -> None:
    """Einstiegspunkt für gezielte Tests der Team-/Kalender-Deduplizierung."""
    step_3_4_13_deduplicate_teams_and_calendars(db, report or MigrationReport())


def step_3_4_16_booking_personal_default_template(db, report: MigrationReport) -> None:
    """Stellt Standard-Vorlage 'Festival Standard' sicher (3.4.16)."""
    if not _table_exists(db.engine, "booking_personal_templates"):
        report.note_skip("booking_personal_templates fehlt")
        return
    from app.utils.booking_personal_presets import ensure_default_template

    ensure_default_template(db.session)
    db.session.commit()
    report.note_ok("Booking/Personal Standard-Vorlage sichergestellt")


def step_3_4_17_booking_personal_apply_tokens(db, report: MigrationReport) -> None:
    """Index + apply_token-Backfill für booking_personal_events (3.4.17)."""
    if not _table_exists(db.engine, "booking_personal_events"):
        report.note_skip("booking_personal_events fehlt")
        return

    _create_index_if_missing(
        db,
        report,
        "ix_booking_personal_events_apply_token",
        "booking_personal_events",
        ("apply_token",),
        unique=True,
    )

    with db.engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id FROM booking_personal_events "
                "WHERE apply_token IS NULL OR apply_token = ''"
            )
        ).fetchall()

    if rows:
        with db.engine.begin() as conn:
            for r in rows:
                conn.execute(
                    text("UPDATE booking_personal_events SET apply_token = :token WHERE id = :id"),
                    {"token": secrets.token_urlsafe(32), "id": r[0]},
                )
        report.note_ok(f"{len(rows)} Booking/Personal Event(s) mit apply_token initialisiert")
    else:
        report.note_skip("Alle Booking/Personal Events besitzen bereits ein apply_token")


def step_3_5_1_events_multiday_backfill(db, report: MigrationReport) -> None:
    """Initialisiert EventDay-Einträge für bestehende Events mit Terminen (3.5.1)."""
    from app.models.event import Event, EventDay

    if not _table_exists(db.engine, "events") or not _table_exists(db.engine, "event_days"):
        report.note_skip("events/event_days fehlen")
        return

    updated = 0
    for ev in Event.query.all():
        if not ev.days and ev.appointments:
            dates_dict: dict = {}
            for appt in ev.appointments:
                dates_dict.setdefault(appt.start_time.date(), []).append(appt)
            sorted_dates = sorted(dates_dict.keys())
            ev.is_multiday = len(sorted_dates) > 1
            ev.start_date = sorted_dates[0] if sorted_dates else None
            ev.end_date = sorted_dates[-1] if sorted_dates else None

            for idx, d in enumerate(sorted_dates, start=1):
                day_obj = EventDay(
                    event_id=ev.id,
                    day_number=idx,
                    date=d,
                    label=f"Tag {idx}" if ev.is_multiday else "Haupttermin",
                )
                db.session.add(day_obj)
                db.session.flush()
                for appt in dates_dict[d]:
                    appt.day_id = day_obj.id
            updated += 1

    db.session.commit()
    if updated:
        report.note_ok(f"{updated} Event(s) auf EventDays migriert")
    else:
        report.note_skip("Keine Events für EventDay-Backfill offen")


def step_3_5_3_event_rooms_backfill(db, report: MigrationReport) -> None:
    """Überträgt bestehende events.room_id-Zuordnungen idempotent in event_rooms (3.5.3)."""
    if not _table_exists(db.engine, "events") or not _table_exists(db.engine, "event_rooms"):
        report.note_skip("events/event_rooms fehlen")
        return

    with db.engine.begin() as conn:
        rows = conn.execute(
            text("SELECT id, room_id FROM events WHERE room_id IS NOT NULL")
        ).fetchall()
        inserted = 0
        for ev_id, room_id in rows:
            exists = conn.execute(
                text("SELECT 1 FROM event_rooms WHERE event_id = :eid AND room_id = :rid"),
                {"eid": ev_id, "rid": room_id},
            ).fetchone()
            if not exists:
                conn.execute(
                    text("INSERT INTO event_rooms (event_id, room_id) VALUES (:eid, :rid)"),
                    {"eid": ev_id, "rid": room_id},
                )
                inserted += 1

    if inserted:
        report.note_ok(f"{inserted} Raum-Zuordnung(en) nach event_rooms übertragen")
    else:
        report.note_skip("Keine offenen Raum-Zuordnungen für event_rooms")


def _marker_applied(db, filename: str) -> bool:
    try:
        with db.engine.connect() as conn:
            row = conn.execute(
                text("SELECT 1 FROM schema_migrations WHERE filename = :f LIMIT 1"),
                {"f": filename},
            ).fetchone()
        return row is not None
    except Exception:
        return False


def _mark_filename(db, filename: str) -> None:
    from datetime import datetime

    from app.utils.auto_migrate import _ensure_schema_migrations_table

    _ensure_schema_migrations_table(db)
    if _marker_applied(db, filename):
        return
    with db.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO schema_migrations (filename, applied_at) "
                "VALUES (:filename, :applied_at)"
            ),
            {"filename": filename, "applied_at": datetime.utcnow()},
        )


def step_mark_legacy_applied(db, report: MigrationReport) -> None:
    """Markiert alte Einzel-Skript-Namen als angewendet (Tracking-Kompatibilität)."""
    try:
        for filename in _LEGACY_STEP_MARKERS:
            _mark_filename(db, filename)
        for marker in _PREVIOUS_SYNC_MARKERS:
            _mark_filename(db, marker)
        _mark_filename(db, _SYNC_MARKER)
        report.note_ok(
            f"{len(_LEGACY_STEP_MARKERS)} Legacy-Migrationsmarker + Sync-Marker gesetzt"
        )
    except Exception as exc:
        report.note_warn(f"Legacy-Marker: {exc}")


def _run_step(name: str, fn, report: MigrationReport, *args) -> None:
    print("")
    print(f"--- {name} ---")
    try:
        fn(*args, report)
    except Exception as exc:
        report.note_error(f"{name}: {exc}")
        traceback.print_exc()
        try:
            from app import db

            db.session.rollback()
        except Exception:
            pass


def migrate(*, force: bool = False) -> bool:
    print("=" * 60)
    print("Upgrade-Migration: Legacy (2.5+) -> 3.5.4")
    print("=" * 60)

    os.environ.setdefault("PRISMATEAMS_SKIP_BACKGROUND_JOBS", "1")
    os.environ["PRISMATEAMS_RUNNING_MIGRATIONS"] = "1"

    report = MigrationReport()

    try:
        from app import create_app, db

        app = create_app(os.getenv("FLASK_ENV", "development"))
        with app.app_context():
            from app.utils.auto_migrate import _ensure_schema_migrations_table

            _ensure_schema_migrations_table(db)
            if not force and _marker_applied(db, _SYNC_MARKER):
                print(
                    "[OK] Vollständiger Schema-Sync bereits angewendet "
                    f"({_SYNC_MARKER}). Erneut mit --force."
                )
                return True

            _run_step("01 Modelle laden", step_import_models, report)
            _run_step("02 Tabellen synchronisieren", step_sync_tables, report, db)
            _run_step(
                "02b Users Onboarding-Spalte",
                step_3_3_1_users_onboarding,
                report,
                db,
            )
            _run_step("03 Spalten synchronisieren", step_sync_columns, report, db)
            _run_step(
                "04 public_shares Constraint",
                step_fix_public_shares_constraint,
                report,
                db,
            )
            _run_step("05 BIGINT Dateigrößen", step_ensure_bigint_file_sizes, report, db)
            _run_step(
                "06 email_attachments Repair",
                step_repair_email_attachments,
                report,
                db,
            )
            _run_step(
                "07 Spalten Nachzug (2. Pass)",
                step_sync_columns,
                report,
                db,
            )
            _run_step("08 Google-Login Index", step_google_login_index, report, db)
            _run_step(
                "09 Multi-Mailbox Indexes",
                step_multi_mailbox_indexes,
                report,
                db,
            )
            _run_step("10 SystemSettings", step_seed_settings, report, db)
            _run_step(
                "11 Private-Files space",
                step_backfill_private_files_space,
                report,
                db,
            )
            _run_step(
                "12 contacts.sort_name",
                step_backfill_contacts_sort_name,
                report,
                db,
            )
            _run_step(
                "13 Multi-Kalender Backfill",
                step_backfill_multi_calendars,
                report,
                db,
            )
            _run_step(
                "14 Veranstaltungen-Kalender",
                step_backfill_events_calendar,
                report,
                db,
            )
            _run_step(
                "15 Credential-Favoriten",
                step_backfill_credential_favorites,
                report,
                db,
            )
            _run_step(
                "15b Modul-Visibility Backfill",
                step_backfill_module_visibility,
                report,
                db,
            )
            _run_step("16 Dropbox -> Shares", step_migrate_dropboxes, report, db)
            _run_step("17 Assessment", step_assessment_defaults, report, db)
            _run_step("18 Kanban Custom Fields Backfill", step_3_2_0_kanban_backfill, report, db)
            _run_step("19 Nullable-Spalten", step_3_3_5_3_3_6_3_4_6_nullable_columns, report, db)
            _run_step("20 Hot-Column-Indizes", step_3_3_8_hot_indexes, report, db)
            _run_step("21 Meetings-Setting", step_3_3_9_meetings_setting, report, db)
            _run_step("22 Token-Spalten erweitern", step_3_4_0_3_4_4_widen_user_tokens, report, db)
            _run_step("23 API-Tokens hashen", step_3_4_1_hash_api_tokens, report, db)
            _run_step("24 Mailbox Fernet-Key", step_3_4_2_mailbox_fernet_key, report, db)
            _run_step("25 ass_users Spalten", step_3_4_3_3_4_8_3_4_14_ass_users_columns, report, db)
            _run_step("26 Products Owner-Index", step_3_4_5_products_owner_index, report, db)
            _run_step("27 App-Passwort Usernames", step_3_4_12_app_passwords_username, report, db)
            _run_step("28 Teams & Kalender deduplizieren", step_3_4_13_deduplicate_teams_and_calendars, report, db)
            _run_step("29 Booking/Personal Vorlage", step_3_4_16_booking_personal_default_template, report, db)
            _run_step("30 Booking/Personal apply_token", step_3_4_17_booking_personal_apply_tokens, report, db)
            _run_step("31 Events EventDays Backfill", step_3_5_1_events_multiday_backfill, report, db)
            _run_step("32 Event-Räume Backfill", step_3_5_3_event_rooms_backfill, report, db)

            print("")
            print("=" * 60)
            print(
                f"Zusammenfassung: {len(report.ok)} OK, "
                f"{len(report.skipped)} uebersprungen, "
                f"{len(report.warnings)} Warnungen, "
                f"{len(report.errors)} Fehler"
            )
            print("=" * 60)

            critical = [
                e
                for e in report.errors
                if "fehlen weiterhin" in e or "Repair fehlgeschlagen" in e
            ]
            if critical:
                print("[FEHLER] Migration mit kritischen Fehlern beendet")
                for err in critical:
                    print(f"  - {err}")
                return False

            # Marker erst nach erfolgreichem Lauf setzen
            _run_step("33 Legacy-Marker", step_mark_legacy_applied, report, db)

            if report.errors:
                print("[WARNUNG] Nicht-kritische Fehler - Schema sollte nutzbar sein")
                for err in report.errors:
                    print(f"  - {err}")

            print("[OK] Upgrade-Migration 3.5.4 abgeschlossen")
            return True
    except Exception as exc:
        print(f"[FEHLER] Migration abgebrochen: {exc}")
        traceback.print_exc()
        return False
    finally:
        os.environ.pop("PRISMATEAMS_RUNNING_MIGRATIONS", None)


def run(db=None, report=None):
    """Kompatibilitäts-Einstiegspunkt für direkten Aufruf."""
    if db is None:
        ok = migrate()
        if not ok:
            raise RuntimeError("migrate_to_3_5_4 fehlgeschlagen")
        return
    rep = report or MigrationReport()
    step_import_models(rep)
    step_sync_tables(db, rep)
    step_3_3_1_users_onboarding(db, rep)
    step_sync_columns(db, rep)
    step_3_2_0_kanban_backfill(db, rep)
    step_3_3_5_3_3_6_3_4_6_nullable_columns(db, rep)
    step_3_3_8_hot_indexes(db, rep)
    step_3_3_9_meetings_setting(db, rep)
    step_3_4_0_3_4_4_widen_user_tokens(db, rep)
    step_3_4_1_hash_api_tokens(db, rep)
    step_3_4_2_mailbox_fernet_key(db, rep)
    step_3_4_3_3_4_8_3_4_14_ass_users_columns(db, rep)
    step_3_4_5_products_owner_index(db, rep)
    step_3_4_12_app_passwords_username(db, rep)
    step_3_4_13_deduplicate_teams_and_calendars(db, rep)
    step_3_4_16_booking_personal_default_template(db, rep)
    step_3_4_17_booking_personal_apply_tokens(db, rep)
    step_3_5_1_events_multiday_backfill(db, rep)
    step_3_5_3_event_rooms_backfill(db, rep)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Konsolidierter Schema-/Daten-Upgrade auf 3.5.4 (alles vor 3.5.5)"
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Auch wenn der Sync-Marker schon gesetzt ist, erneut ausführen",
    )
    args = parser.parse_args()
    ok = migrate(force=args.force)
    sys.exit(0 if ok else 1)
