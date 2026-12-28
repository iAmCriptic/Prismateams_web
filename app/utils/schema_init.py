"""
Zuverlässige DB-Schema-Initialisierung (First-Boot, Installer, App-Start).

Problemlage:
- create_all() bricht bei einem Fehler ab → viele Tabellen fehlen
- DEBUG/Reloader-Logik kann Init überspringen
- Multi-Worker-Starts brauchen eine Sperre

Dieses Modul importiert alle Modelle, legt fehlende Tabellen an und prüft
kritische Tabellen explizit nach.
"""

from __future__ import annotations

import os
import sys
import logging
from typing import Iterable

from sqlalchemy import inspect, text

logger = logging.getLogger(__name__)

# Kritische Tabellen, die nach Fresh-Install existieren müssen
CRITICAL_TABLES = (
    "users",
    "user_sessions",
    "chats",
    "chat_messages",
    "chat_members",
    "files",
    "file_versions",
    "folders",
    "calendar_events",
    "event_participants",
    "calendars",
    "email_messages",
    "email_attachments",
    "email_permissions",
    "mailboxes",
    "mailbox_memberships",
    "mailbox_user_prefs",
    "mailbox_auto_replies",
    "mailbox_auto_reply_logs",
    "teams",
    "team_members",
    "credentials",
    "manuals",
    "manual_folders",
    "system_settings",
    "cookie_consent_logs",
    "whitelist_entries",
    "products",
    "checkouts",
    "checkout_items",
    "wiki_pages",
    "wiki_favorites",
    "events",
    "event_appointments",
    "event_assignments",
    "event_inventory_needs",
    "event_contacts",
    "event_timeline_items",
    "contacts",
    "contact_folders",
    "public_shares",
    "booking_forms",
    "booking_requests",
    "surveys",
    "survey_pages",
    "survey_questions",
    "survey_logic_rules",
    "survey_responses",
    "survey_answers",
    "survey_email_verifications",
    "survey_response_locks",
    "protocols",
    "protocol_agenda_items",
    "protocol_templates",
    "protocol_template_agenda_items",
    "meetings",
    "meeting_invites",
    "duty_rosters",
    "duty_roster_days",
    "duty_roster_columns",
    "duty_roster_entries",
    "duty_person_configs",
    "duty_team_vacation_years",
    "duty_person_vacation_years",
    "duty_external_persons",
    "duty_roster_planners",
    "duty_time_entries",
    "conversion_jobs",
    "schema_migrations",
)


def import_all_models() -> None:
    """Lädt alle Modelle in SQLAlchemy-Metadata (auch Module außerhalb von app.models)."""
    import app.models  # noqa: F401

    from app.models.booking import (  # noqa: F401
        BookingForm,
        BookingFormField,
        BookingFormImage,
        BookingFormRole,
        BookingFormRoleUser,
        BookingRequest,
        BookingRequestApproval,
        BookingRequestField,
        BookingRequestFile,
        BookingRequestMessage,
    )
    from app.models.calendar import Calendar  # noqa: F401
    from app.models.contact import Contact, ContactFavorite, ContactFolder  # noqa: F401
    from app.models.email import EmailFolder, MailboxAutoReply, MailboxAutoReplyLog  # noqa: F401
    from app.models.event import (  # noqa: F401
        Event,
        EventAppointment,
        EventAssignment,
        EventContact,
        EventInventoryNeed,
        EventTimelineItem,
    )
    from app.models.guest import GuestShareAccess  # noqa: F401
    from app.models.inventory import Checkout, CheckoutItem  # noqa: F401
    from app.models.manual import Manual, ManualFolder  # noqa: F401
    from app.models.public_share import PublicShare, ShareAccessLog  # noqa: F401
    from app.models.team import Team, TeamMember, TeamModuleSetting, TeamInviteCode  # noqa: F401
    from app.models.wiki import WikiFavorite  # noqa: F401
    from app.models.survey import (  # noqa: F401
        Survey,
        SurveyPage,
        SurveyQuestion,
        SurveyLogicRule,
        SurveyResponse,
        SurveyAnswer,
        SurveyEmailVerification,
        SurveyResponseLock,
    )
    from app.models.protocol import (  # noqa: F401
        Protocol,
        ProtocolAgendaItem,
        ProtocolTemplate,
        ProtocolTemplateAgendaItem,
    )
    from app.models.meetings import Meeting, MeetingInvite  # noqa: F401


def should_run_startup_schema(*, debug: bool = False) -> bool:
    """
    True außer im Flask-Debug-Reloader-Parent (Child initialisiert).

    Gunicorn / One-Shot / CLI: immer True.
    """
    if os.environ.get("PRISMATEAMS_SKIP_SCHEMA_INIT", "").lower() in ("1", "true", "yes"):
        return False
    if os.environ.get("PRISMATEAMS_FORCE_SCHEMA_INIT", "").lower() in ("1", "true", "yes"):
        return True
    if debug and os.environ.get("WERKZEUG_SERVER_FD") and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return False
    return True


class _SchemaLock:
    """Prozessübergreifende Sperre (MySQL GET_LOCK oder Datei-Fallback)."""

    def __init__(self, db, lock_name: str = "prismateams_schema_init", timeout: int = 120):
        self.db = db
        self.lock_name = lock_name
        self.timeout = timeout
        self._conn = None
        self._file = None
        self._mode = None

    def __enter__(self):
        dialect = self.db.engine.dialect.name
        if dialect in ("mysql", "mariadb"):
            try:
                # Connection offen halten – GET_LOCK gilt pro Session
                self._conn = self.db.engine.connect()
                row = self._conn.execute(
                    text("SELECT GET_LOCK(:name, :timeout)"),
                    {"name": self.lock_name, "timeout": self.timeout},
                ).fetchone()
                if row and row[0] == 1:
                    self._mode = "mysql"
                    return self
                logger.warning("Schema-Lock Timeout – fahre ohne exklusiven Lock fort")
                self._conn.close()
                self._conn = None
            except Exception as exc:
                logger.warning("MySQL Schema-Lock fehlgeschlagen: %s", exc)
                if self._conn is not None:
                    try:
                        self._conn.close()
                    except Exception:
                        pass
                    self._conn = None

        # Datei-Lock (Linux Installer / Fallback)
        lock_path = os.environ.get(
            "PRISMATEAMS_SCHEMA_LOCK_FILE",
            os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), ".schema_init.lock"),
        )
        try:
            self._file = open(lock_path, "a+", encoding="utf-8")
            if sys.platform == "win32":
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX)
            self._mode = "file"
        except Exception as exc:
            logger.warning("Datei-Schema-Lock fehlgeschlagen: %s", exc)
            if self._file is not None:
                try:
                    self._file.close()
                except Exception:
                    pass
                self._file = None
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._mode == "mysql" and self._conn is not None:
            try:
                self._conn.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": self.lock_name})
            except Exception:
                pass
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None
        if self._file is not None:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    self._file.seek(0)
                    msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                self._file.close()
            except Exception:
                pass
            self._file = None
        return False


def _is_mysql_orphan_error(exc: BaseException) -> bool:
    """MySQL 1932 (Dictionary ohne Engine) / 1813 (orphan Tablespace)."""
    msg = str(exc).lower()
    return any(
        needle in msg
        for needle in (
            "1932",
            "doesn't exist in engine",
            "1813",
            "tablespace for table",
            "please discard the tablespace",
        )
    )


def _quote_ident(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def _drop_mysql_table(db, table_name: str) -> bool:
    """Droppt eine Tabelle mit deaktivierten FK-Checks (MySQL/MariaDB)."""
    try:
        with db.engine.begin() as conn:
            conn.execute(text("SET FOREIGN_KEY_CHECKS=0"))
            conn.execute(text(f"DROP TABLE IF EXISTS {_quote_ident(table_name)}"))
            conn.execute(text("SET FOREIGN_KEY_CHECKS=1"))
        return True
    except Exception as exc:
        logger.warning("Drop von '%s' fehlgeschlagen: %s", table_name, exc)
        return False


def _repair_unreadable_mysql_tables(db, *, table_names: Iterable[str] | None = None) -> list[str]:
    """
    Erkennt unlesbare MySQL-Tabellen (1932) und droppt sie, damit create_all sie neu anlegen kann.
    Prüft nur die angegebenen Namen (kritische), sonst alle sichtbaren Tabellen.
    """
    if db.engine.dialect.name not in ("mysql", "mariadb"):
        return []

    inspector = inspect(db.engine)
    existing = set(inspector.get_table_names())
    if table_names is None:
        candidates = sorted(existing)
    else:
        candidates = [n for n in table_names if n in existing]

    repaired: list[str] = []
    for name in candidates:
        try:
            with db.engine.connect() as conn:
                conn.execute(text(f"SELECT 1 FROM {_quote_ident(name)} LIMIT 1"))
        except Exception as exc:
            if not _is_mysql_orphan_error(exc):
                logger.warning("Tabelle '%s' unlesbar (kein Orphan): %s", name, exc)
                continue
            if _drop_mysql_table(db, name):
                repaired.append(name)
                logger.warning("Orphan-Tabelle '%s' gedroppt (MySQL 1932/1813) – wird neu angelegt", name)
    return repaired


def _create_missing_tables(db, table_names: Iterable[str]) -> list[str]:
    """Erstellt fehlende Tabellen einzeln; gibt weiterhin fehlende Namen zurück."""
    still_missing: list[str] = []
    for name in table_names:
        table = db.metadata.tables.get(name)
        if table is None:
            still_missing.append(name)
            logger.warning("Tabelle '%s' nicht in Metadata – Modell fehlt?", name)
            continue
        try:
            table.create(db.engine, checkfirst=True)
            logger.info("Tabelle '%s' sichergestellt", name)
        except Exception as exc:
            if _is_mysql_orphan_error(exc) and _drop_mysql_table(db, name):
                try:
                    table.create(db.engine, checkfirst=True)
                    logger.info("Tabelle '%s' nach Orphan-Repair neu angelegt", name)
                    continue
                except Exception as retry_exc:
                    logger.warning("Tabelle '%s' nach Repair weiterhin fehlgeschlagen: %s", name, retry_exc)
                    still_missing.append(name)
                    continue
            logger.warning("Tabelle '%s' konnte nicht erstellt werden: %s", name, exc)
            still_missing.append(name)
    return still_missing


def ensure_critical_columns(db) -> None:
    """
    Stellt sicher, dass neu hinzugekommene Spalten an existierenden Kern-Tabellen
    (wie users, team_invite_codes) vorhanden sind.

    create_all() legt nur nicht-existente Tabellen an, fügt aber an bestehenden
    Tabellen keine Spalten hinzu. Diese Funktion verhindert 1054-Fehler
    ("Unknown column in 'field list'") auf bestehenden Installationen, selbst wenn
    eine Migration übersprungen wurde oder fehlschlug.
    """
    try:
        inspector = inspect(db.engine)
        table_names = set(inspector.get_table_names())
        dialect = db.engine.dialect.name
        is_mysql = dialect in ("mysql", "mariadb")
        is_pg = dialect == "postgresql"

        bool_true = (
            "TINYINT(1) NOT NULL DEFAULT 1"
            if is_mysql
            else ("BOOLEAN NOT NULL DEFAULT TRUE" if is_pg else "BOOLEAN NOT NULL DEFAULT 1")
        )
        bool_false = (
            "TINYINT(1) NOT NULL DEFAULT 0"
            if is_mysql
            else ("BOOLEAN NOT NULL DEFAULT FALSE" if is_pg else "BOOLEAN NOT NULL DEFAULT 0")
        )

        users_table = "users" if "users" in table_names else ("ass_users" if "ass_users" in table_names else None)
        if users_table:
            user_cols = {c["name"] for c in inspector.get_columns(users_table)}
            user_column_defs = [
                ("can_access_team", bool_true),
                ("can_access_public", bool_true),
                ("can_access_private", bool_true),
                ("has_full_access", bool_false),
                ("files_folder_restricted", bool_false),
                ("dguv_signature_confirmed_until", "TIMESTAMP NULL" if is_pg else "DATETIME NULL"),
                ("account_active_until", "DATE NULL"),
                ("auto_deactivated_at", "TIMESTAMP NULL" if is_pg else "DATETIME NULL"),
                ("totp_last_used_step", "INTEGER NULL"),
            ]
            for col_name, ddl in user_column_defs:
                if col_name not in user_cols:
                    try:
                        logger.info("Ergänze fehlende Spalte %s.%s ...", users_table, col_name)
                        with db.engine.begin() as conn:
                            conn.execute(text(f"ALTER TABLE {users_table} ADD COLUMN {col_name} {ddl}"))
                        logger.info("[OK] %s.%s ergänzt", users_table, col_name)
                    except Exception as col_err:
                        logger.warning("Konnte %s.%s nicht ergänzen: %s", users_table, col_name, col_err)

        if "team_invite_codes" in table_names:
            invite_cols = {c["name"] for c in inspector.get_columns("team_invite_codes")}
            if "role" not in invite_cols:
                try:
                    logger.info("Ergänze team_invite_codes.role ...")
                    with db.engine.begin() as conn:
                        conn.execute(
                            text("ALTER TABLE team_invite_codes ADD COLUMN role VARCHAR(32) NOT NULL DEFAULT 'team_only'")
                        )
                    logger.info("[OK] team_invite_codes.role ergänzt")
                except Exception as role_err:
                    logger.warning("Konnte team_invite_codes.role nicht ergänzen: %s", role_err)
            if "account_active_until" not in invite_cols:
                try:
                    logger.info("Ergänze team_invite_codes.account_active_until ...")
                    with db.engine.begin() as conn:
                        conn.execute(
                            text("ALTER TABLE team_invite_codes ADD COLUMN account_active_until DATE NULL")
                        )
                    logger.info("[OK] team_invite_codes.account_active_until ergänzt")
                except Exception as aau_err:
                    logger.warning("Konnte team_invite_codes.account_active_until nicht ergänzen: %s", aau_err)

        if "contacts" in table_names:
            contact_cols = {c["name"] for c in inspector.get_columns("contacts")}
            if "folder_id" not in contact_cols:
                try:
                    logger.info("Ergänze contacts.folder_id ...")
                    with db.engine.begin() as conn:
                        conn.execute(text("ALTER TABLE contacts ADD COLUMN folder_id INTEGER NULL"))
                    logger.info("[OK] contacts.folder_id ergänzt")
                except Exception as contact_err:
                    logger.warning("Konnte contacts.folder_id nicht ergänzen: %s", contact_err)

        if "contact_folders" in table_names:
            cf_cols = {c["name"] for c in inspector.get_columns("contact_folders")}
            if "parent_id" not in cf_cols:
                try:
                    logger.info("Ergänze contact_folders.parent_id ...")
                    with db.engine.begin() as conn:
                        conn.execute(text("ALTER TABLE contact_folders ADD COLUMN parent_id INTEGER NULL"))
                    logger.info("[OK] contact_folders.parent_id ergänzt")
                except Exception as cf_err:
                    logger.warning("Konnte contact_folders.parent_id nicht ergänzen: %s", cf_err)

        if "protocols" in table_names:
            proto_cols = {c["name"] for c in inspector.get_columns("protocols")}
            if "public_agenda_token" not in proto_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(text("ALTER TABLE protocols ADD COLUMN public_agenda_token VARCHAR(64) NULL"))
                        try:
                            conn.execute(
                                text("CREATE UNIQUE INDEX ix_protocols_public_agenda_token ON protocols (public_agenda_token)")
                            )
                        except Exception:
                            pass
                except Exception as proto_err:
                    logger.warning("Konnte protocols.public_agenda_token nicht ergänzen: %s", proto_err)
            if "public_agenda_enabled" not in proto_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(text(f"ALTER TABLE protocols ADD COLUMN public_agenda_enabled {bool_false}"))
                except Exception as proto_err:
                    logger.warning("Konnte protocols.public_agenda_enabled nicht ergänzen: %s", proto_err)
            if "folder_id" not in proto_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(text("ALTER TABLE protocols ADD COLUMN folder_id INTEGER NULL"))
                except Exception as proto_err:
                    logger.warning("Konnte protocols.folder_id nicht ergänzen: %s", proto_err)
            if "calendar_event_id" not in proto_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(text("ALTER TABLE protocols ADD COLUMN calendar_event_id INTEGER NULL"))
                except Exception as proto_err:
                    logger.warning("Konnte protocols.calendar_event_id nicht ergänzen: %s", proto_err)

        if "protocol_agenda_items" in table_names:
            pai_cols = {c["name"] for c in inspector.get_columns("protocol_agenda_items")}
            if "added_by_name" not in pai_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(text("ALTER TABLE protocol_agenda_items ADD COLUMN added_by_name VARCHAR(120) NULL"))
                except Exception as pai_err:
                    logger.warning("Konnte protocol_agenda_items.added_by_name nicht ergänzen: %s", pai_err)

        if "booking_personal_events" in table_names:
            bpe_cols = {c["name"] for c in inspector.get_columns("booking_personal_events")}
            if "apply_token" not in bpe_cols:
                try:
                    logger.info("Ergänze booking_personal_events.apply_token ...")
                    with db.engine.begin() as conn:
                        conn.execute(
                            text("ALTER TABLE booking_personal_events ADD COLUMN apply_token VARCHAR(64) NULL")
                        )
                        try:
                            conn.execute(
                                text("CREATE UNIQUE INDEX ix_booking_personal_events_apply_token ON booking_personal_events (apply_token)")
                            )
                        except Exception:
                            pass
                    logger.info("[OK] booking_personal_events.apply_token ergänzt")
                except Exception as bpe_err:
                    logger.warning("Konnte booking_personal_events.apply_token nicht ergänzen: %s", bpe_err)

            if "apply_enabled" not in bpe_cols:
                try:
                    logger.info("Ergänze booking_personal_events.apply_enabled ...")
                    with db.engine.begin() as conn:
                        conn.execute(
                            text(f"ALTER TABLE booking_personal_events ADD COLUMN apply_enabled {bool_true}")
                        )
                    logger.info("[OK] booking_personal_events.apply_enabled ergänzt")
                except Exception as bpe_err:
                    logger.warning("Konnte booking_personal_events.apply_enabled nicht ergänzen: %s", bpe_err)

            event_text_cols = [
                ("header_image_path", "VARCHAR(255) NULL"),
                ("apply_intro_text", "TEXT NULL"),
                ("apply_intro_text_en", "TEXT NULL"),
                ("form_intro_text", "TEXT NULL"),
                ("form_intro_text_en", "TEXT NULL"),
                ("overview_intro_text", "TEXT NULL"),
                ("overview_intro_text_en", "TEXT NULL"),
                ("total_budget", "FLOAT NULL"),
            ]
            for col_name, col_type in event_text_cols:
                if col_name not in bpe_cols:
                    try:
                        with db.engine.begin() as conn:
                            conn.execute(text(f"ALTER TABLE booking_personal_events ADD COLUMN {col_name} {col_type}"))
                        logger.info("[OK] booking_personal_events.%s ergänzt", col_name)
                    except Exception as col_err:
                        logger.warning("Konnte booking_personal_events.%s nicht ergänzen: %s", col_name, col_err)

            try:
                import secrets
                with db.engine.connect() as conn:
                    rows = conn.execute(
                        text("SELECT id FROM booking_personal_events WHERE apply_token IS NULL OR apply_token = ''")
                    ).fetchall()
                if rows:
                    with db.engine.begin() as conn:
                        for row in rows:
                            conn.execute(
                                text("UPDATE booking_personal_events SET apply_token = :token WHERE id = :id"),
                                {"token": secrets.token_urlsafe(32), "id": row[0]},
                            )
                    logger.info("[OK] apply_token für %s bestehende booking_personal_events generiert", len(rows))
            except Exception as tok_err:
                logger.warning("Konnte apply_token für bestehende booking_personal_events nicht generieren: %s", tok_err)

        if "booking_personal_fields" in table_names:
            bpf_cols = {c["name"] for c in inspector.get_columns("booking_personal_fields")}
            if "category" not in bpf_cols:
                try:
                    logger.info("Ergänze booking_personal_fields.category ...")
                    with db.engine.begin() as conn:
                        conn.execute(
                            text("ALTER TABLE booking_personal_fields ADD COLUMN category VARCHAR(100) DEFAULT 'Allgemein'")
                        )
                    logger.info("[OK] booking_personal_fields.category ergänzt")
                except Exception as bpf_err:
                    logger.warning("Konnte booking_personal_fields.category nicht ergänzen: %s", bpf_err)

        if "booking_personal_templates" in table_names:
            bpt_cols = {c["name"] for c in inspector.get_columns("booking_personal_templates")}
            if "total_budget" not in bpt_cols:
                try:
                    logger.info("Ergänze booking_personal_templates.total_budget ...")
                    with db.engine.begin() as conn:
                        conn.execute(
                            text("ALTER TABLE booking_personal_templates ADD COLUMN total_budget FLOAT NULL")
                        )
                    logger.info("[OK] booking_personal_templates.total_budget ergänzt")
                except Exception as bpt_err:
                    logger.warning("Konnte booking_personal_templates.total_budget nicht ergänzen: %s", bpt_err)

        if "booking_personal_stages" in table_names:
            bps_cols = {c["name"] for c in inspector.get_columns("booking_personal_stages")}
            if "schedule_hours_json" not in bps_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(
                            text("ALTER TABLE booking_personal_stages ADD COLUMN schedule_hours_json TEXT NULL")
                        )
                    logger.info("[OK] booking_personal_stages.schedule_hours_json ergänzt")
                except Exception as bps_err:
                    logger.warning("Konnte booking_personal_stages.schedule_hours_json nicht ergänzen: %s", bps_err)

        if "helper_events" in table_names:
            he_cols = {c["name"] for c in inspector.get_columns("helper_events")}
            he_col_defs = [
                ("mailbox_id", "INTEGER NULL"),
                ("mail_template_subject", "VARCHAR(255) NULL"),
                ("mail_template_body", "TEXT NULL"),
            ]
            for col_name, col_type in he_col_defs:
                if col_name not in he_cols:
                    try:
                        with db.engine.begin() as conn:
                            conn.execute(text(f"ALTER TABLE helper_events ADD COLUMN {col_name} {col_type}"))
                        logger.info("[OK] helper_events.%s ergänzt", col_name)
                    except Exception as he_err:
                        logger.warning("Konnte helper_events.%s nicht ergänzen: %s", col_name, he_err)

        # Raumbuchungssystem: booking_forms, booking_requests, approvals, events
        if "booking_forms" in table_names:
            bf_cols = {col["name"] for col in inspector.get_columns("booking_forms")}
            form_col_defs = [
                ("room_id", "INTEGER NULL"),
                ("allow_room_selection", bool_false),
                ("allowed_room_ids", "TEXT NULL"),
            ]
            for col_name, ddl in form_col_defs:
                if col_name not in bf_cols:
                    try:
                        with db.engine.begin() as conn:
                            conn.execute(text(f"ALTER TABLE booking_forms ADD COLUMN {col_name} {ddl}"))
                        logger.info("[OK] booking_forms.%s ergänzt", col_name)
                    except Exception as err:
                        logger.warning("Konnte booking_forms.%s nicht ergänzen: %s", col_name, err)

        if "booking_requests" in table_names:
            br_cols = {col["name"] for col in inspector.get_columns("booking_requests")}
            req_col_defs = [
                ("room_id", "INTEGER NULL"),
                ("booking_type", "VARCHAR(20) NOT NULL DEFAULT 'external'"),
                ("booked_by_user_id", "INTEGER NULL"),
                ("event_id", "INTEGER NULL"),
                ("has_conflict", bool_false),
                ("conflict_notes", "TEXT NULL"),
                ("issue_reported", bool_false),
                ("issue_comment", "TEXT NULL"),
                ("issue_reported_by", "INTEGER NULL"),
                ("issue_reported_at", "TIMESTAMP NULL" if is_pg else "DATETIME NULL"),
            ]
            for col_name, ddl in req_col_defs:
                if col_name not in br_cols:
                    try:
                        with db.engine.begin() as conn:
                            conn.execute(text(f"ALTER TABLE booking_requests ADD COLUMN {col_name} {ddl}"))
                        logger.info("[OK] booking_requests.%s ergänzt", col_name)
                    except Exception as err:
                        logger.warning("Konnte booking_requests.%s nicht ergänzen: %s", col_name, err)

        if "booking_request_approvals" in table_names:
            bra_cols = {col["name"] for col in inspector.get_columns("booking_request_approvals")}
            appr_col_defs = [
                ("acknowledged_at", "TIMESTAMP NULL" if is_pg else "DATETIME NULL"),
                ("reported_at", "TIMESTAMP NULL" if is_pg else "DATETIME NULL"),
            ]
            for col_name, ddl in appr_col_defs:
                if col_name not in bra_cols:
                    try:
                        with db.engine.begin() as conn:
                            conn.execute(text(f"ALTER TABLE booking_request_approvals ADD COLUMN {col_name} {ddl}"))
                        logger.info("[OK] booking_request_approvals.%s ergänzt", col_name)
                    except Exception as err:
                        logger.warning("Konnte booking_request_approvals.%s nicht ergänzen: %s", col_name, err)

        if "events" in table_names:
            ev_cols = {col["name"] for col in inspector.get_columns("events")}
            for col_name, ddl in [("room_id", "INTEGER NULL"), ("notes", "TEXT NULL")]:
                if col_name not in ev_cols:
                    try:
                        with db.engine.begin() as conn:
                            conn.execute(text(f"ALTER TABLE events ADD COLUMN {col_name} {ddl}"))
                        logger.info("[OK] events.%s ergänzt", col_name)
                    except Exception as err:
                        logger.warning("Konnte events.%s nicht ergänzen: %s", col_name, err)

        if "event_appointments" in table_names:
            ea_cols = {col["name"] for col in inspector.get_columns("event_appointments")}
            ea_col_defs = [
                ("room_id", "INTEGER NULL"),
                ("booking_request_id", "INTEGER NULL"),
            ]
            for col_name, ddl in ea_col_defs:
                if col_name not in ea_cols:
                    try:
                        with db.engine.begin() as conn:
                            conn.execute(text(f"ALTER TABLE event_appointments ADD COLUMN {col_name} {ddl}"))
                        logger.info("[OK] event_appointments.%s ergänzt", col_name)
                    except Exception as err:
                        logger.warning("Konnte event_appointments.%s nicht ergänzen: %s", col_name, err)

        if "event_timeline_items" in table_names:
            eti_cols = {col["name"] for col in inspector.get_columns("event_timeline_items")}
            eti_col_defs = [
                ("day_id", "INTEGER NULL"),
                ("stage_name", "VARCHAR(120) NULL"),
                ("source_type", "VARCHAR(30) NULL"),
                ("booking_slot_id", "INTEGER NULL"),
            ]
            for col_name, ddl in eti_col_defs:
                if col_name not in eti_cols:
                    try:
                        with db.engine.begin() as conn:
                            conn.execute(text(f"ALTER TABLE event_timeline_items ADD COLUMN {col_name} {ddl}"))
                        logger.info("[OK] event_timeline_items.%s ergänzt", col_name)
                    except Exception as err:
                        logger.warning("Konnte event_timeline_items.%s nicht ergänzen: %s", col_name, err)

        if "event_todo_lists" in table_names:
            etl_cols = {col["name"] for col in inspector.get_columns("event_todo_lists")}
            if "kanban_board_id" not in etl_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(text("ALTER TABLE event_todo_lists ADD COLUMN kanban_board_id INTEGER NULL"))
                    logger.info("[OK] event_todo_lists.kanban_board_id ergänzt")
                except Exception as err:
                    logger.warning("Konnte event_todo_lists.kanban_board_id nicht ergänzen: %s", err)

        if "event_todo_items" in table_names:
            etitem_cols = {col["name"] for col in inspector.get_columns("event_todo_items")}
            if "kanban_card_id" not in etitem_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(text("ALTER TABLE event_todo_items ADD COLUMN kanban_card_id INTEGER NULL"))
                    logger.info("[OK] event_todo_items.kanban_card_id ergänzt")
                except Exception as err:
                    logger.warning("Konnte event_todo_items.kanban_card_id nicht ergänzen: %s", err)

        if "notification_settings" in table_names:
            ns_cols = {col["name"] for col in inspector.get_columns("notification_settings")}
            dt_null = "TIMESTAMP NULL" if is_pg else "DATETIME NULL"
            notif_col_defs = [
                ("notifications_paused_until", dt_null),
                ("chat_portal_enabled", bool_true),
                ("kanban_portal_enabled", bool_true),
                ("email_portal_enabled", bool_true),
                ("comment_portal_enabled", bool_true),
                ("inventory_portal_enabled", bool_true),
                ("booking_portal_enabled", bool_true),
                ("room_booking_portal_enabled", bool_true),
                ("survey_portal_enabled", bool_true),
                ("calendar_portal_enabled", bool_true),
                ("file_portal_enabled", bool_true),
                ("chat_push_enabled", bool_true),
                ("kanban_push_enabled", bool_true),
                ("email_push_enabled", bool_true),
                ("comment_push_enabled", bool_true),
                ("inventory_push_enabled", bool_true),
                ("booking_push_enabled", bool_true),
                ("room_booking_push_enabled", bool_true),
                ("survey_push_enabled", bool_true),
                ("calendar_push_enabled", bool_true),
                ("file_push_enabled", bool_true),
                ("comment_mention_notifications", bool_true),
                ("comment_reply_notifications", bool_true),
                ("survey_new_notifications", bool_true),
                ("survey_response_notifications", bool_true),
                ("room_booking_new_notifications", bool_true),
                ("room_booking_status_notifications", bool_true),
                ("inventory_dguv_notifications", bool_true),
            ]
            for col_name, ddl in notif_col_defs:
                if col_name not in ns_cols:
                    try:
                        with db.engine.begin() as conn:
                            conn.execute(text(f"ALTER TABLE notification_settings ADD COLUMN {col_name} {ddl}"))
                        logger.info("[OK] notification_settings.%s ergänzt", col_name)
                    except Exception as err:
                        logger.warning("Konnte notification_settings.%s nicht ergänzen: %s", col_name, err)

        if inspector.has_table("kanban_lists"):
            kl_cols = {col["name"] for col in inspector.get_columns("kanban_lists")}
            if "default_custom_field_ids" not in kl_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(text("ALTER TABLE kanban_lists ADD COLUMN default_custom_field_ids TEXT"))
                    logger.info("[OK] kanban_lists.default_custom_field_ids ergänzt")
                except Exception as err:
                    logger.warning("Konnte kanban_lists.default_custom_field_ids nicht ergänzen: %s", err)
            if "new_cards_position" not in kl_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(text("ALTER TABLE kanban_lists ADD COLUMN new_cards_position VARCHAR(10) NOT NULL DEFAULT 'bottom'"))
                    logger.info("[OK] kanban_lists.new_cards_position ergänzt")
                except Exception as err:
                    logger.warning("Konnte kanban_lists.new_cards_position nicht ergänzen: %s", err)

        if inspector.has_table("kanban_cards"):
            kc_cols = {col["name"] for col in inspector.get_columns("kanban_cards")}
            if "is_template" not in kc_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(text(f"ALTER TABLE kanban_cards ADD COLUMN is_template {bool_false}"))
                    logger.info("[OK] kanban_cards.is_template ergänzt")
                except Exception as err:
                    logger.warning("Konnte kanban_cards.is_template nicht ergänzen: %s", err)
            if "group_id" not in kc_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(text("ALTER TABLE kanban_cards ADD COLUMN group_id INTEGER NULL"))
                    logger.info("[OK] kanban_cards.group_id ergänzt")
                except Exception as err:
                    logger.warning("Konnte kanban_cards.group_id nicht ergänzen: %s", err)

        if inspector.has_table("folders"):
            folder_cols = {col["name"] for col in inspector.get_columns("folders")}
            for col_name, ddl in (
                ("storage_backend", "VARCHAR(20) NOT NULL DEFAULT 'local'"),
                ("remote_path", "VARCHAR(1024) NULL"),
                ("remote_etag", "VARCHAR(128) NULL"),
                ("remote_owner", "VARCHAR(255) NULL"),
            ):
                if col_name not in folder_cols:
                    try:
                        with db.engine.begin() as conn:
                            conn.execute(text(f"ALTER TABLE folders ADD COLUMN {col_name} {ddl}"))
                        logger.info("[OK] folders.%s ergänzt", col_name)
                    except Exception as err:
                        logger.warning("Konnte folders.%s nicht ergänzen: %s", col_name, err)

        if inspector.has_table("files"):
            file_cols = {col["name"] for col in inspector.get_columns("files")}
            for col_name, ddl in (
                ("storage_backend", "VARCHAR(20) NOT NULL DEFAULT 'local'"),
                ("remote_path", "VARCHAR(1024) NULL"),
                ("remote_etag", "VARCHAR(128) NULL"),
                ("remote_owner", "VARCHAR(255) NULL"),
                ("remote_lock_token", "VARCHAR(255) NULL"),
                ("remote_lock_expires_at", "DATETIME NULL"),
            ):
                if col_name not in file_cols:
                    try:
                        with db.engine.begin() as conn:
                            conn.execute(text(f"ALTER TABLE files ADD COLUMN {col_name} {ddl}"))
                        logger.info("[OK] files.%s ergänzt", col_name)
                    except Exception as err:
                        logger.warning("Konnte files.%s nicht ergänzen: %s", col_name, err)

        if inspector.has_table("calendars"):
            cal_cols = {col["name"] for col in inspector.get_columns("calendars")}
            for col_name, ddl in (
                ("storage_backend", "VARCHAR(20) NOT NULL DEFAULT 'local'"),
                ("remote_url", "VARCHAR(1024) NULL"),
                ("remote_ctag", "VARCHAR(255) NULL"),
                ("remote_read_only", bool_false),
            ):
                if col_name not in cal_cols:
                    try:
                        with db.engine.begin() as conn:
                            conn.execute(text(f"ALTER TABLE calendars ADD COLUMN {col_name} {ddl}"))
                        logger.info("[OK] calendars.%s ergänzt", col_name)
                    except Exception as err:
                        logger.warning("Konnte calendars.%s nicht ergänzen: %s", col_name, err)

        if inspector.has_table("calendar_events"):
            ce_cols = {col["name"] for col in inspector.get_columns("calendar_events")}
            for col_name, ddl in (
                ("remote_href", "VARCHAR(1024) NULL"),
                ("remote_etag", "VARCHAR(255) NULL"),
                ("remote_attendees_json", "TEXT NULL"),
            ):
                if col_name not in ce_cols:
                    try:
                        with db.engine.begin() as conn:
                            conn.execute(text(f"ALTER TABLE calendar_events ADD COLUMN {col_name} {ddl}"))
                        logger.info("[OK] calendar_events.%s ergänzt", col_name)
                    except Exception as err:
                        logger.warning("Konnte calendar_events.%s nicht ergänzen: %s", col_name, err)

        if inspector.has_table("credentials"):
            cred_cols = {col["name"] for col in inspector.get_columns("credentials")}
            if "entry_type" not in cred_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(text("ALTER TABLE credentials ADD COLUMN entry_type VARCHAR(20) NOT NULL DEFAULT 'website'"))
                    logger.info("[OK] credentials.entry_type ergänzt")
                except Exception as err:
                    logger.warning("Konnte credentials.entry_type nicht ergänzen: %s", err)

        if inspector.has_table("mailboxes"):
            mb_cols = {col["name"] for col in inspector.get_columns("mailboxes")}
            if "rspamd_enabled" not in mb_cols:
                try:
                    with db.engine.begin() as conn:
                        conn.execute(text(f"ALTER TABLE mailboxes ADD COLUMN rspamd_enabled {bool_false}"))
                    logger.info("[OK] mailboxes.rspamd_enabled ergänzt")
                except Exception as err:
                    logger.warning("Konnte mailboxes.rspamd_enabled nicht ergänzen: %s", err)

        if inspector.has_table("email_messages"):
            em_cols = {col["name"] for col in inspector.get_columns("email_messages")}
            for col_name, ddl in (
                ("ai_trust_score", "INTEGER NULL"),
                ("ai_trust_result_json", "TEXT NULL"),
                ("rspamd_scanned", bool_false),
            ):
                if col_name not in em_cols:
                    try:
                        with db.engine.begin() as conn:
                            conn.execute(text(f"ALTER TABLE email_messages ADD COLUMN {col_name} {ddl}"))
                        logger.info("[OK] email_messages.%s ergänzt", col_name)
                    except Exception as err:
                        logger.warning("Konnte email_messages.%s nicht ergänzen: %s", col_name, err)

        if inspector.has_table("email_attachments") and db.engine.dialect.name in ("mysql", "mariadb"):
            try:
                ea_cols = {col["name"]: col for col in inspector.get_columns("email_attachments")}
                content_col = ea_cols.get("content")
                if content_col is not None:
                    type_name = str(content_col.get("type") or "").lower()
                    if "blob" in type_name and "longblob" not in type_name:
                        with db.engine.begin() as conn:
                            conn.execute(text("ALTER TABLE email_attachments MODIFY COLUMN content LONGBLOB NULL"))
                        logger.info("[OK] email_attachments.content auf LONGBLOB erweitert")
            except Exception as err:
                logger.warning("Konnte email_attachments.content nicht auf LONGBLOB erweitern: %s", err)

        if "surveys" in table_names:
            survey_cols = {col["name"] for col in inspector.get_columns("surveys")}
            if "is_anonymous" not in survey_cols:
                try:
                    logger.info("Ergänze fehlende Spalte surveys.is_anonymous ...")
                    with db.engine.begin() as conn:
                        conn.execute(text(f"ALTER TABLE surveys ADD COLUMN is_anonymous {bool_false}"))
                    logger.info("[OK] surveys.is_anonymous ergänzt")
                except Exception as err:
                    logger.warning("Konnte surveys.is_anonymous nicht ergänzen: %s", err)

    except Exception as exc:
        logger.warning("ensure_critical_columns fehlgeschlagen: %s", exc)


def ensure_all_tables(db=None, *, critical_tables: Iterable[str] | None = None) -> tuple[bool, list[str]]:
    """
    Stellt sicher, dass das Schema (create_all + kritische Tabellen) steht.

    Returns:
        (ok, still_missing)
    """
    if db is None:
        from app import db as _db

        db = _db

    critical = tuple(critical_tables) if critical_tables is not None else CRITICAL_TABLES
    import_all_models()

    with _SchemaLock(db):
        # Vor create_all: unlesbare kritische Tabellen (MySQL 1932) droppen
        try:
            repaired = _repair_unreadable_mysql_tables(db, table_names=critical)
            if repaired:
                logger.warning("Orphan-Repair: %s Tabelle(n) neu anzulegen: %s", len(repaired), ", ".join(repaired))
        except Exception as repair_err:
            logger.warning("Orphan-Repair übersprungen: %s", repair_err)

        try:
            db.create_all()
            logger.info("db.create_all() ausgeführt")
        except Exception as create_error:
            logger.warning("db.create_all() fehlgeschlagen: %s", create_error)
            if _is_mysql_orphan_error(create_error):
                # create_all bricht oft an der ersten kaputten Tabelle ab – breiter Repair
                try:
                    repaired = _repair_unreadable_mysql_tables(db)
                    if repaired:
                        logger.warning("Breiter Orphan-Repair: %s Tabelle(n)", len(repaired))
                        try:
                            db.create_all()
                            logger.info("db.create_all() nach Orphan-Repair ausgeführt")
                            create_error = None
                        except Exception as retry_err:
                            create_error = retry_err
                            logger.warning("db.create_all() nach Repair weiterhin fehlgeschlagen: %s", retry_err)
                except Exception as broad_err:
                    logger.warning("Breiter Orphan-Repair fehlgeschlagen: %s", broad_err)
            if create_error is not None:
                logger.info("Versuche fehlende Tabellen einzeln zu erstellen...")

        inspector = inspect(db.engine)
        existing = set(inspector.get_table_names())
        missing = [name for name in critical if name not in existing]

        if missing:
            logger.info("%s kritische Tabelle(n) fehlen: %s", len(missing), ', '.join(missing))
            pending = list(missing)
            for attempt in range(1, 4):
                if not pending:
                    break
                logger.info("Tabellen-Erstellung Durchlauf %s/3 ...", attempt)
                pending = _create_missing_tables(db, pending)
                try:
                    db.create_all()
                except Exception:
                    pass
                existing = set(inspect(db.engine).get_table_names())
                pending = [name for name in pending if name not in existing]

            missing = pending

        if "schema_migrations" not in set(inspect(db.engine).get_table_names()):
            try:
                from app.utils.auto_migrate import _ensure_schema_migrations_table

                _ensure_schema_migrations_table(db)
            except Exception as mig_tbl_err:
                logger.warning("schema_migrations konnte nicht angelegt werden: %s", mig_tbl_err)

        existing = set(inspect(db.engine).get_table_names())
        still_missing = [name for name in critical if name not in existing]
        if still_missing:
            logger.error("Nach Schema-Init fehlen noch: %s", ', '.join(still_missing))
            return False, still_missing

        # Lesbarkeit kritischer Tabellen final prüfen
        unreadables = _repair_unreadable_mysql_tables(db, table_names=critical)
        if unreadables:
            pending = _create_missing_tables(db, unreadables)
            if pending:
                logger.error("Nach Orphan-Repair weiterhin unlesbar/fehlend: %s", ", ".join(pending))
                return False, pending
            try:
                db.create_all()
            except Exception:
                pass

        # Kritische Spalten an existierenden Kern-Tabellen sicherstellen (verhindert 1054 Unknown Column)
        try:
            ensure_critical_columns(db)
        except Exception as col_err:
            logger.warning("ensure_critical_columns fehlgeschlagen: %s", col_err)

        logger.info("Schema vollständig (%s Tabellen, kritische geprüft)", len(inspect(db.engine).get_table_names()))
        return True, []
