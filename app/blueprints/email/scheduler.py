"""Leader-elected background IMAP sync thread."""

from flask import (
    Response,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import current_user, login_required
from uuid import uuid4
from app import db, mail
from app.blueprints.sse import emit_email_sync_status
from app.models.email import EmailAttachment, EmailFolder, EmailMessage, EmailPermission
from app.models.settings import SystemSettings
from app.utils.notifications import send_email_notification
from app.utils.access_control import check_module_access
from app.utils.i18n import translate
from flask_mail import Message
from datetime import datetime, timedelta
from html import unescape
from urllib.parse import unquote
import imaplib
import email as email_module
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import smtplib
import threading
import time
import logging
import io
import hashlib
from markupsafe import Markup
from sqlalchemy.exc import IntegrityError
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy import func, cast, Integer, or_
from sqlalchemy.orm import defer
import re

from app.utils.email_sender import get_logo_base64, get_logo_data, send_email_with_lock
from app.utils.lock_manager import (
    acquire_email_sync_lock,
    heartbeat_email_sync_lock,
    try_acquire_email_sync_leader,
)
from app.utils.common import format_datetime
from app.blueprints.email._bp import EMAIL_LIST_PER_PAGE, email_bp, logger

from app.blueprints.email.sync import cleanup_old_emails, sync_all_configured_mailboxes

DEFAULT_EMAIL_SYNC_INTERVAL_MINUTES = 30
MIN_EMAIL_SYNC_INTERVAL_MINUTES = 15
MAX_EMAIL_SYNC_INTERVAL_MINUTES = 60
LOCK_WAIT_SECONDS = 30
LOCK_BUSY_RETRY_SECONDS = 60
WAKEUP_POLL_SECONDS = 15

sync_thread = None
_sync_started = False
_sync_lock = threading.Lock()
_email_sync_leader = None
_leader_heartbeat_stop = threading.Event()
_sync_wakeup_event = threading.Event()


def _wakeup_marker_path(app=None):
    """Pfad zur Cross-Worker-Wakeup-Markerdatei im instance/locks-Verzeichnis."""
    from pathlib import Path
    instance_path = None
    if app is not None:
        instance_path = getattr(app, 'instance_path', None)
    if not instance_path:
        try:
            from flask import has_app_context
            if has_app_context() and current_app:
                instance_path = current_app.instance_path
        except Exception:
            pass
    if not instance_path:
        return None
    return Path(instance_path) / 'locks' / 'email_sync.wakeup'


def _read_wakeup_token(marker_path) -> int:
    """Liest den aktuellen Wakeup-Token (mtime_ns) oder 0 falls nicht vorhanden."""
    if marker_path is None:
        return 0
    try:
        return marker_path.stat().st_mtime_ns
    except OSError:
        return 0


def wake_email_sync_scheduler(app=None):
    """Weckt den Scheduler sofort über Worker-Grenzen hinweg (z. B. nach Intervall-Änderung)."""
    marker_path = _wakeup_marker_path(app)
    if marker_path is not None:
        try:
            marker_path.parent.mkdir(parents=True, exist_ok=True)
            marker_path.write_text(str(time.time()), encoding='utf-8')
        except OSError as exc:
            logger.debug("Konnte Wakeup-Marker nicht schreiben: %s", exc)
    _sync_wakeup_event.set()


def _wait_for_next_cycle(app, sleep_seconds: int) -> None:
    """Wartet bis zum nächsten Zyklus; reagiert auf Cross-Worker-Wakeups."""
    # Test-Kompatibilität: Wenn _sync_wakeup_event durch einen Fake ersetzt wurde,
    # direkt einen einzelnen wait()-Aufruf ausführen.
    if not isinstance(_sync_wakeup_event, threading.Event):
        _sync_wakeup_event.wait(timeout=sleep_seconds)
        _sync_wakeup_event.clear()
        return

    marker_path = _wakeup_marker_path(app)
    initial_token = _read_wakeup_token(marker_path)
    remaining = max(0, float(sleep_seconds))
    while remaining > 0:
        step = min(float(WAKEUP_POLL_SECONDS), remaining)
        if _sync_wakeup_event.wait(timeout=step):
            _sync_wakeup_event.clear()
            return
        if _read_wakeup_token(marker_path) != initial_token:
            return
        remaining -= step


def _email_sync_interval_seconds():
    """Admin-Einstellung email_sync_interval_minutes (Default 30, Clamp 15–60)."""
    try:
        sync_setting = SystemSettings.query.filter_by(key='email_sync_interval_minutes').first()
        if sync_setting and sync_setting.value:
            minutes = int(sync_setting.value)
            minutes = max(
                MIN_EMAIL_SYNC_INTERVAL_MINUTES,
                min(MAX_EMAIL_SYNC_INTERVAL_MINUTES, minutes),
            )
            return minutes * 60
    except Exception as exc:
        logger.warning("Fehler beim Lesen des Synchronisationsintervalls: %s", exc)
    return DEFAULT_EMAIL_SYNC_INTERVAL_MINUTES * 60


def email_sync_scheduler(app):
    """Background thread: IMAP-Sync im Admin-Intervall (Default 30 Min)."""
    global _sync_started, _email_sync_leader
    logger.info("E-Mail-Sync-Scheduler Thread gestartet, warte 30 Sekunden vor erster Synchronisation...")
    try:
        _sync_wakeup_event.wait(timeout=30)
        _sync_wakeup_event.clear()

        while True:
            lock_acquired = False
            module_disabled = False
            wait_seconds = DEFAULT_EMAIL_SYNC_INTERVAL_MINUTES * 60
            cycle_started = time.monotonic()
            try:
                with app.app_context():
                    from app.utils.common import is_module_enabled

                    wait_seconds = _email_sync_interval_seconds()

                    # PERF-01: Admin hat Modul abgeschaltet → keine IMAP-Arbeit
                    if not is_module_enabled('module_email'):
                        module_disabled = True
                        logger.debug("module_email deaktiviert — Auto-Sync idle")
                    else:
                        # Kurz warten falls manueller Sync gerade läuft, statt ganzes Intervall zu überspringen
                        with acquire_email_sync_lock(timeout=LOCK_WAIT_SECONDS) as acquired:
                            lock_acquired = acquired
                            if acquired:
                                try:
                                    success, message = sync_all_configured_mailboxes()
                                    if success:
                                        logger.info("Auto-sync: %s", message)
                                    else:
                                        logger.error("Auto-sync failed: %s", message)
                                except Exception as sync_error:
                                    logger.error(f"Fehler während der Synchronisation: {sync_error}", exc_info=True)
                                try:
                                    deleted_count = cleanup_old_emails()
                                    if deleted_count > 0:
                                        logger.info("E-Mail-Bereinigung: %s E-Mails gelöscht", deleted_count)
                                except Exception as cleanup_error:
                                    logger.error(f"Fehler bei E-Mail-Bereinigung: {cleanup_error}", exc_info=True)
                            else:
                                logger.debug("E-Mail-Synchronisation läuft bereits in anderem Worker, erneuter Versuch in %ss...", LOCK_BUSY_RETRY_SECONDS)
            except Exception as e:
                logger.error(f"E-Mail-Sync-Scheduler Fehler: {e}", exc_info=True)
            finally:
                if lock_acquired:
                    logger.debug(
                        "E-Mail-Synchronisation abgeschlossen, warte %s Minuten bis zur nächsten...",
                        max(1, int(wait_seconds // 60)),
                    )

            if lock_acquired:
                elapsed = max(0, int(time.monotonic() - cycle_started))
                sleep_seconds = max(LOCK_BUSY_RETRY_SECONDS, wait_seconds - elapsed)
            elif module_disabled:
                sleep_seconds = wait_seconds
            else:
                sleep_seconds = LOCK_BUSY_RETRY_SECONDS
            _wait_for_next_cycle(app, sleep_seconds)
    finally:
        _sync_started = False
        _leader_heartbeat_stop.set()
        held = _email_sync_leader
        _email_sync_leader = None
        if held is not None:
            try:
                held.release()
            except Exception:
                pass


def _leader_heartbeat_loop():
    """Hält email_sync_leader-Lock frisch (Stale-Detection)."""
    while not _leader_heartbeat_stop.wait(30):
        held = _email_sync_leader
        if held is None:
            break
        try:
            held.heartbeat()
        except Exception as e:
            logging.debug("Leader-Heartbeat fehlgeschlagen: %s", e)


def start_email_sync(app):
    """Start the background email synchronization thread (nur ein Worker = Leader)."""
    global sync_thread, _sync_started, _email_sync_leader

    # Prüfe zuerst, ob bereits ein Thread mit diesem Namen läuft (auch nach Reload)
    existing_threads = [t for t in threading.enumerate() if t.name == "email-sync-scheduler" and t.is_alive()]
    if existing_threads:
        logger.debug(
            "E-Mail-Sync-Thread läuft bereits (gefunden %s Thread(s)), überspringe Neustart",
            len(existing_threads),
        )
        return
    
    from pathlib import Path
    lock_dir = str(Path(app.instance_path) / 'locks')
    
    # Verwende Lock, um Thread-Erstellung zu synchronisieren
    with _sync_lock:
        # Doppelte Prüfung innerhalb des Locks
        existing_threads = [t for t in threading.enumerate() if t.name == "email-sync-scheduler" and t.is_alive()]
        if existing_threads:
            logger.debug(
                "E-Mail-Sync-Thread läuft bereits (zweite Prüfung, %s Thread(s)), überspringe Neustart",
                len(existing_threads),
            )
            return
        
        if _sync_started:
            logger.debug("E-Mail-Sync-Thread wird bereits gestartet, überspringe Neustart")
            return

        leader = try_acquire_email_sync_leader(lock_dir=lock_dir)
        if leader is None:
            logger.info("E-Mail-Sync-Leader bereits aktiv — dieser Worker startet keinen Scheduler")
            return

        _email_sync_leader = leader
        _leader_heartbeat_stop.clear()
        hb_thread = threading.Thread(
            target=_leader_heartbeat_loop,
            daemon=True,
            name="email-sync-leader-hb",
        )
        hb_thread.start()
        
        _sync_started = True
        sync_thread = threading.Thread(target=email_sync_scheduler, args=(app,), daemon=True, name="email-sync-scheduler")
        sync_thread.start()
        with app.app_context():
            interval_min = max(1, int(_email_sync_interval_seconds() // 60))
        logger.info("E-Mail Auto-Sync gestartet (Leader, Intervall %s Minuten)", interval_min)
