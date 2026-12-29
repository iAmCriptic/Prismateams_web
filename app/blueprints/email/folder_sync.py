"""Per-folder IMAP sync pipeline: connect → fetch → upsert → flags."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import email as email_module
import hashlib
import logging
import re

from flask import current_app
from sqlalchemy import Integer, cast, func
from sqlalchemy.exc import IntegrityError

from app import db
from app.models.email import EmailAttachment, EmailMessage
from app.utils.notifications import send_email_notification
from app.blueprints.email.imap_client import (
    _imap_logout,
    _select_imap_folder,
    build_safe_attachment_disk_path,
    connect_imap,
    decode_email_payload,
    decode_header_field,
    gmail_folder_role,
    is_sent_folder,
    is_standard_mail_folder,
    sanitize_attachment_content_type,
    strip_inbox_prefix,
    truncate_filename,
)


def _empty_stats():
    return {
        "new_emails": 0,
        "new_unread_inbox_ids": [],
        "updated_emails": 0,
        "moved_emails": 0,
        "deleted_emails": 0,
        "skipped_emails": 0,
        "errors": 0,
    }


def _is_inbox_folder(folder_name: str) -> bool:
    name = (folder_name or '').strip().strip('"').upper()
    return name == 'INBOX' or name.endswith('/INBOX') or name.endswith('.INBOX')


def _is_gmail_virtual_folder(folder_name: str) -> bool:
    """True für Gmail-Sammel-/Label-Ansichten, die Mails aus INBOX/Sent spiegeln."""
    return gmail_folder_role(folder_name) in ('All Mail', 'Important', 'Starred')


def _is_trash_or_spam_folder(folder_name: str) -> bool:
    role = gmail_folder_role(folder_name)
    if role in ('Trash', 'Spam'):
        return True
    stripped = strip_inbox_prefix(folder_name).strip().lower()
    return stripped in {
        'trash', 'deleted messages', 'deleted items', 'papierkorb',
        'gelöschte elemente', 'gelöschte objekte', 'gelöscht', 'corbeille',
        'spam', 'spamverdacht', 'junk', 'junk e-mail', 'junk-e-mail', 'junk email',
    }


@dataclass
class FolderFetch:
    all_seq_numbers: list
    seq_to_uid: dict
    highest_uid: int | None
    emails_to_process: list
    sync_index: object
    seq_to_seen: dict | None = None



def connect_folder_for_sync(folder_name, mail_conn=None, mailbox=None):
    """Step 1 — IMAP connect + SELECT. Returns (ok, msg, state|None)."""
    from app.blueprints.email.imap_client import strip_inbox_prefix

    mailbox_id = mailbox.id if mailbox is not None else None
    owns_connection = mail_conn is None
    try:
        if owns_connection:
            mail_conn = connect_imap('INBOX', mailbox=mailbox)
            if not mail_conn:
                logging.error(f"IMAP-Verbindung fehlgeschlagen für Ordner '{folder_name}'")
                return False, f"IMAP-Verbindung fehlgeschlagen für Ordner '{folder_name}'", None
    except Exception as conn_error:
        logging.error(f"Fehler beim Verbinden mit IMAP für Ordner '{folder_name}': {conn_error}")
        if owns_connection:
            _imap_logout(mail_conn)
        return False, f"IMAP-Verbindungsfehler: {str(conn_error)}", None

    try:
        ok, messages = _select_imap_folder(mail_conn, folder_name)
        if not ok:
            error_msg = ''
            try:
                if messages and len(messages) > 0:
                    if isinstance(messages[0], bytes):
                        error_msg = messages[0].decode('utf-8', errors='ignore')
                    else:
                        error_msg = str(messages[0])
            except Exception:
                error_msg = 'Unbekannter Fehler'

            is_archive_folder = strip_inbox_prefix(folder_name) in ['Archive', 'Archives']
            if "doesn't exist" in error_msg or "Mailbox doesn't exist" in error_msg or "NONEXISTENT" in error_msg:
                if is_archive_folder:
                    logging.debug(
                        "IMAP folder '%s' does not exist on server, skipping sync: %s",
                        folder_name, error_msg,
                    )
                else:
                    logging.info(
                        "IMAP folder '%s' does not exist on server, skipping sync: %s",
                        folder_name, error_msg,
                    )
                if owns_connection:
                    _imap_logout(mail_conn)
                return True, f"Ordner '{folder_name}' existiert nicht auf dem Server, übersprungen", None

            logging.warning("IMAP folder selection failed for '%s': %s", folder_name, error_msg)
            if owns_connection:
                _imap_logout(mail_conn)
            upper_err = (error_msg or '').upper()
            if any(m in upper_err for m in ('ABORT', 'EOF', 'BROKEN PIPE', 'RESET', 'SOCKET', 'TIMEOUT', 'TIMED OUT', 'CLOSED')):
                return False, error_msg, None
            return True, f"Ordner '{folder_name}' konnte nicht geöffnet werden, übersprungen: {error_msg}", None
    except Exception as e:
        logging.error(f"Exception while selecting folder '{folder_name}': {e}")
        import traceback
        logging.error(f"Traceback: {traceback.format_exc()}")
        if owns_connection:
            _imap_logout(mail_conn)
        upper_err = str(e).upper()
        if any(m in upper_err for m in ('ABORT', 'EOF', 'BROKEN PIPE', 'RESET', 'SOCKET', 'TIMEOUT', 'TIMED OUT', 'CLOSED')):
            return False, str(e), None
        return True, f"Ordner '{folder_name}' konnte nicht geöffnet werden, übersprungen: {str(e)}", None

    return True, None, (mail_conn, owns_connection, mailbox_id)



def fetch_folder_messages(mail_conn, folder_name, mailbox_id):
    """Step 2 — SEARCH + UID-Map + welche Mails neu sind. Returns (ok, msg, FolderFetch|None)."""

    # Ermittle die höchste bereits synchronisierte UID für diesen Ordner + Postfach
    highest_uid = None
    try:
        highest_uid_result = db.session.query(
            func.max(cast(EmailMessage.imap_uid, Integer))
        ).filter_by(folder=folder_name, mailbox_id=mailbox_id).scalar()
        if highest_uid_result:
            highest_uid = int(highest_uid_result)
            logging.debug(f"Highest UID for folder '{folder_name}' mailbox={mailbox_id}: {highest_uid}")
    except Exception as e:
        logging.debug(f"Could not determine highest UID for folder '{folder_name}': {e}")
    
    # Initialisiere Variablen
    all_seq_numbers = []
    seq_to_uid = {}
    
    # Verwende search() für Sequenznummern (zuverlässiger als uid_search)
    status, messages = mail_conn.search(None, 'ALL')
    if status != 'OK':
        logging.error(f"IMAP search failed for folder '{folder_name}': {messages}")
        return False, f"E-Mail-Suche in Ordner '{folder_name}' fehlgeschlagen: {messages[0].decode() if messages else 'Unbekannter Fehler'}", None
    
    all_seq_numbers = messages[0].split() if messages[0] else []
    logging.info(f"Found {len(all_seq_numbers)} total emails in folder '{folder_name}'")
    
    if len(all_seq_numbers) == 0:
        logging.info(f"No emails found in folder '{folder_name}' on server")
        return True, f"Ordner '{folder_name}': Keine E-Mails vorhanden", None
    
    # Hole UIDs (+ FLAGS) für alle E-Mails in Batches
    seq_to_seen = {}
    if len(all_seq_numbers) > 0:
        try:
            seq_strs = [
                s.decode() if isinstance(s, bytes) else str(s)
                for s in all_seq_numbers
            ]
            batch_size = 500
            for start in range(0, len(seq_strs), batch_size):
                chunk = seq_strs[start:start + batch_size]
                seq_range = f"{chunk[0]}:{chunk[-1]}" if len(chunk) > 1 else chunk[0]
                status, uid_data = mail_conn.fetch(seq_range, '(UID FLAGS)')
                if status != 'OK' or not uid_data:
                    status, uid_data = mail_conn.fetch(seq_range, '(UID)')
                if status == 'OK' and uid_data:
                    for item in uid_data:
                        uid_info = None
                        if isinstance(item, tuple) and len(item) > 0:
                            uid_info = item[0].decode('utf-8', errors='ignore') if isinstance(item[0], bytes) else str(item[0])
                        elif isinstance(item, bytes):
                            uid_info = item.decode('utf-8', errors='ignore')
                        elif isinstance(item, str):
                            uid_info = item

                        if uid_info:
                            seq_match = re.match(r'^\s*(\d+)\s+\(', uid_info)
                            uid_match = re.search(r'\bUID\s+(\d+)', uid_info, re.IGNORECASE)
                            if seq_match and uid_match:
                                seq_num = seq_match.group(1)
                                uid_num = uid_match.group(1)
                                seq_to_uid[seq_num] = uid_num
                                if re.search(r'\bFLAGS\b', uid_info, re.IGNORECASE):
                                    seq_to_seen[seq_num] = '\\seen' in uid_info.lower()

            # Falls Batch-Abfrage nicht alle UIDs zurückgegeben hat, hole sie einzeln
            if len(seq_to_uid) < len(seq_strs):
                logging.debug(f"Batch UID fetch returned {len(seq_to_uid)} UIDs, but {len(seq_strs)} emails exist. Fetching remaining UIDs individually...")
                for seq_str in seq_strs:
                    if seq_str not in seq_to_uid:
                        try:
                            status_single, uid_data_single = mail_conn.fetch(seq_str, '(UID)')
                            if status_single == 'OK' and uid_data_single:
                                for item in uid_data_single:
                                    uid_info = None
                                    if isinstance(item, tuple) and len(item) > 0:
                                        uid_info = item[0].decode('utf-8', errors='ignore') if isinstance(item[0], bytes) else str(item[0])
                                    elif isinstance(item, bytes):
                                        uid_info = item.decode('utf-8', errors='ignore')
                                    elif isinstance(item, str):
                                        uid_info = item

                                    if uid_info:
                                        match = re.search(r'\bUID\s+(\d+)', uid_info, re.IGNORECASE)
                                        if match:
                                            seq_to_uid[seq_str] = match.group(1)
                                            break
                        except Exception as single_fetch_error:
                            logging.debug(f"Failed to fetch UID for sequence {seq_str}: {single_fetch_error}")
                            seq_to_uid[seq_str] = seq_str

            logging.debug(f"Created UID mapping for {len(seq_to_uid)} emails in folder '{folder_name}'")
        except Exception as uid_fetch_error:
            logging.warning(f"Failed to fetch UIDs for folder '{folder_name}': {uid_fetch_error}")
            for seq_bytes in all_seq_numbers:
                seq_str = seq_bytes.decode() if isinstance(seq_bytes, bytes) else str(seq_bytes)
                seq_to_uid[seq_str] = seq_str
            logging.debug(f"Using sequence numbers as UID fallback for {len(seq_to_uid)} emails")
    
    from app.utils.email_sync_index import FolderSyncIndex
    sync_index = FolderSyncIndex(folder_name, mailbox_id)

    # Aktualisiere Gelesen-Status für bereits synchronisierte Mails aus Batch-FLAGS
    if seq_to_seen and sync_index.by_uid:
        is_sent_f = is_sent_folder(folder_name)
        flags_changed = False
        for seq_bytes in all_seq_numbers:
            seq_str = seq_bytes.decode() if isinstance(seq_bytes, bytes) else str(seq_bytes)
            if seq_str not in seq_to_seen:
                continue
            uid_str = seq_to_uid.get(seq_str)
            if not uid_str:
                continue
            existing_row = sync_index.get_by_uid(uid_str)
            if existing_row is not None:
                target_read = True if is_sent_f else bool(seq_to_seen[seq_str])
                if existing_row.is_read != target_read:
                    existing_row.is_read = target_read
                    flags_changed = True
                if existing_row.is_deleted_imap:
                    existing_row.is_deleted_imap = False
                    flags_changed = True
        if flags_changed:
            try:
                db.session.commit()
            except Exception as flag_err:
                logging.debug("Batch flag update commit failed for '%s': %s", folder_name, flag_err)
                db.session.rollback()

    # Filtere nach neuen oder lokal fehlenden E-Mails
    logging.info(f"Filtering emails for folder '{folder_name}': highest_uid={highest_uid}, seq_to_uid mapping has {len(seq_to_uid)} entries")
    
    if highest_uid:
        parsed_server_uids = []
        for u in seq_to_uid.values():
            try:
                parsed_server_uids.append(int(u))
            except (TypeError, ValueError):
                pass
        max_server_uid = max(parsed_server_uids) if parsed_server_uids else 0

        # UIDVALIDITY-Reset oder Postfach neu aufgebaut: alle Server-UIDs sind kleiner als DB-highest_uid
        if max_server_uid > 0 and max_server_uid < highest_uid and len(all_seq_numbers) > 200:
            logging.warning(
                "UID reset detected in folder '%s' (max_server_uid=%s < highest_uid=%s); syncing recent emails",
                folder_name, max_server_uid, highest_uid,
            )
            email_ids = all_seq_numbers[-100:]
        else:
            existing_uids_int = []
            for k in sync_index.by_uid.keys():
                try:
                    existing_uids_int.append(int(k))
                except (TypeError, ValueError):
                    pass
            min_uid_in_db = min(existing_uids_int) if existing_uids_int else 0
            small_or_medium_folder = len(all_seq_numbers) <= 200

            email_seqs = []
            emails_without_uid = []
            
            for seq_bytes in all_seq_numbers:
                seq_str = seq_bytes.decode() if isinstance(seq_bytes, bytes) else str(seq_bytes)
                uid_str = seq_to_uid.get(seq_str)
                if uid_str:
                    try:
                        email_uid = int(uid_str)
                        existing_row = sync_index.get_by_uid(uid_str)
                        if email_uid > highest_uid:
                            email_seqs.append(seq_bytes)
                        elif existing_row is None and (small_or_medium_folder or email_uid >= min_uid_in_db):
                            email_seqs.append(seq_bytes)
                        elif existing_row is not None and existing_row.is_deleted_imap:
                            email_seqs.append(seq_bytes)
                    except (ValueError, AttributeError):
                        emails_without_uid.append(seq_bytes)
                else:
                    emails_without_uid.append(seq_bytes)
            
            if emails_without_uid:
                logging.info(f"Checking {len(emails_without_uid)} emails without UID mapping in folder '{folder_name}'")
                for seq_bytes in emails_without_uid:
                    seq_str = seq_bytes.decode() if isinstance(seq_bytes, bytes) else str(seq_bytes)
                    try:
                        status_test, msg_data_test = mail_conn.fetch(seq_str, '(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])')
                        if status_test != 'OK' or not msg_data_test:
                            status_test, msg_data_test = mail_conn.fetch(seq_str, '(RFC822)')
                        if status_test == 'OK' and msg_data_test:
                            raw_test = None
                            for item in msg_data_test:
                                if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
                                    raw_test = bytes(item[1])
                                    break
                            if raw_test:
                                email_msg_test = email_module.message_from_bytes(raw_test)
                                message_id_test = email_msg_test.get('Message-ID', '')
                                if message_id_test:
                                    existing = sync_index.get_by_mid(message_id_test)
                                    if not existing:
                                        email_seqs.append(seq_bytes)
                                else:
                                    email_seqs.append(seq_bytes)
                            else:
                                email_seqs.append(seq_bytes)
                    except Exception as e:
                        logging.debug(f"Error checking email with sequence {seq_str}: {e}")
                        email_seqs.append(seq_bytes)
            
            logging.info(f"Found {len(email_seqs)} new/missing emails in folder '{folder_name}' (highest_uid={highest_uid})")
            email_ids = email_seqs
    else:
        # Erste Synchronisation: Verwende alle Sequenznummern
        email_ids = all_seq_numbers
        logging.info(f"First sync for folder '{folder_name}', processing all {len(email_ids)} emails")


    if len(email_ids) == 0:
        logging.info(f"No new emails to sync in folder '{folder_name}' (all {len(all_seq_numbers)} emails already in database or filtered out)")
        emails_to_process = []
    else:
        # Bei erster Synchronisation: Nur die letzten N E-Mails verarbeiten
        if not highest_uid:
            max_emails = 100
            emails_to_process = email_ids[-max_emails:] if len(email_ids) > max_emails else email_ids
            logging.debug(f"First sync: Processing {len(emails_to_process)} emails from folder '{folder_name}' (max: {max_emails})")
        else:
            emails_to_process = email_ids
            logging.debug(f"Processing {len(emails_to_process)} new emails from folder '{folder_name}'")

    return True, None, FolderFetch(
        all_seq_numbers=all_seq_numbers,
        seq_to_uid=seq_to_uid,
        highest_uid=highest_uid,
        emails_to_process=emails_to_process,
        sync_index=sync_index,
        seq_to_seen=seq_to_seen,
    )



def upsert_folder_emails(mail_conn, folder_name, mailbox_id, fetched: FolderFetch, stats: dict) -> None:
    """Step 3 — RFC822 parsen und in der DB anlegen/aktualisieren/verschieben."""
    seq_to_uid = fetched.seq_to_uid
    emails_to_process = fetched.emails_to_process
    sync_index = fetched.sync_index


    for idx, email_id in enumerate(emails_to_process, 1):
        # Initialisiere Variablen für Exception-Handler
        subject = "Unknown"
        sender = "Unknown"
        imap_uid_str = None
        
        try:
            # Konvertiere email_id zu String (Sequenznummer)
            email_id_str = email_id.decode() if isinstance(email_id, bytes) else str(email_id)
            
            # Hole UID aus dem Mapping
            imap_uid_str = seq_to_uid.get(email_id_str)
            if not imap_uid_str:
                # Falls UID nicht im Mapping, versuche sie direkt abzurufen
                try:
                    status_uid, uid_data = mail_conn.fetch(email_id_str, '(UID)')
                    if status_uid == 'OK' and uid_data:
                        for item in uid_data:
                            uid_info = None
                            # Handle both tuple and bytes formats
                            if isinstance(item, tuple) and len(item) > 0:
                                uid_info = item[0].decode('utf-8', errors='ignore') if isinstance(item[0], bytes) else str(item[0])
                            elif isinstance(item, bytes):
                                uid_info = item.decode('utf-8', errors='ignore')
                            elif isinstance(item, str):
                                uid_info = item
                            
                            if uid_info:
                                import re
                                match = re.search(r'\(UID\s+(\d+)\)', uid_info)
                                if match:
                                    imap_uid_str = match.group(1)
                                    break
                except:
                    pass
            
            if not imap_uid_str:
                logging.debug(f"Could not determine UID for sequence {email_id_str}, skipping")
                stats['errors'] += 1
                continue
            
            # FLAGS abrufen um Gelesen-Status zu bestimmen
            is_read_imap = False
            try:
                flags_status, flags_result = mail_conn.fetch(email_id_str, '(FLAGS)')
                
                if flags_status == 'OK' and flags_result and len(flags_result) > 0:
                    flags_entry = flags_result[0]
                    # FLAGS können als Tuple oder Bytes kommen
                    if isinstance(flags_entry, tuple) and len(flags_entry) > 1:
                        # Format: (b'1 (FLAGS (\\Seen))', b'...')
                        flags_str = flags_entry[0].decode('utf-8', errors='ignore') if isinstance(flags_entry[0], bytes) else str(flags_entry[0])
                    elif isinstance(flags_entry, tuple):
                        flags_str = flags_entry[0].decode('utf-8', errors='ignore') if isinstance(flags_entry[0], bytes) else str(flags_entry[0])
                    else:
                        flags_str = flags_entry.decode('utf-8', errors='ignore') if isinstance(flags_entry, bytes) else str(flags_entry)
                    
                    # Prüfe ob \Seen Flag vorhanden ist
                    is_read_imap = '\\Seen' in flags_str or '\\SEEN' in flags_str
            except Exception as flags_error:
                logging.debug(f"Failed to fetch FLAGS for email {imap_uid_str} from folder '{folder_name}': {flags_error}")
                # Weiter mit is_read_imap = False
            
            # RFC822 (E-Mail-Inhalt) abrufen — BODY.PEEK[] verändert \Seen-Flag auf Server nicht
            status, msg_data = mail_conn.fetch(email_id_str, '(BODY.PEEK[])')
            if status != 'OK' or not msg_data:
                status, msg_data = mail_conn.fetch(email_id_str, '(RFC822)')

            raw_email = None
            if status == 'OK' and msg_data:
                for item in msg_data:
                    if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
                        raw_email = bytes(item[1])
                        break

            if not raw_email:
                logging.debug(f"Failed to fetch email {imap_uid_str} from folder '{folder_name}': {msg_data}")
                stats['errors'] += 1
                continue

            email_msg = email_module.message_from_bytes(raw_email)
            
            sender_raw = email_msg.get('From', '')
            sender = decode_header_field(sender_raw)
            if not sender:
                sender = "Unknown Sender"
            
            subject_raw = email_msg.get('Subject', '')
            subject = decode_header_field(subject_raw)
            if not subject:
                subject = "(No Subject)"
            
            date_str = email_msg.get('Date', '')
            message_id = email_msg.get('Message-ID', '')
            
            recipients_raw = email_msg.get('To', '')
            recipients = decode_header_field(recipients_raw)
            
            cc_raw = email_msg.get('Cc', '')
            cc = decode_header_field(cc_raw)
            
            bcc_raw = email_msg.get('Bcc', '')
            bcc = decode_header_field(bcc_raw)
            
            # imap_uid_str wurde bereits oben bestimmt
            
            if not message_id:
                # Wichtig für Move-Sync: Fallback-ID muss über Ordner hinweg stabil sein.
                # Sonst wird dieselbe Mail nach Verschieben als neue Mail erkannt.
                try:
                    stable_fingerprint = '|'.join([
                        (sender or '').strip().lower(),
                        (recipients or '').strip().lower(),
                        (subject or '').strip().lower(),
                        (date_str or '').strip().lower(),
                    ])
                    digest = hashlib.sha1(stable_fingerprint.encode('utf-8', errors='ignore')).hexdigest()
                    message_id = f"<generated-{digest}@local>"
                except Exception:
                    message_id = f"<generated-{datetime.utcnow().strftime('%Y%m%d%H%M%S%f')}@local>"
                logging.debug(f"Generated stable message_id for email without Message-ID: {message_id}")
            elif len(message_id) > 240:
                digest = hashlib.sha1(message_id.encode('utf-8', errors='ignore')).hexdigest()
                message_id = f"<sha1-{digest}@local>"
            
            received_at = datetime.utcnow()
            if date_str:
                try:
                    from email.utils import parsedate_to_datetime
                    parsed_dt = parsedate_to_datetime(date_str)
                    if parsed_dt is not None:
                        if parsed_dt.tzinfo is not None:
                            parsed_dt = parsed_dt.astimezone(timezone.utc).replace(tzinfo=None)
                        received_at = parsed_dt
                except Exception:
                    pass
            
            # Bestimme is_read Status für Updates:
            # 1. E-Mails im "Sent"-Ordner sind immer als gelesen markiert
            # 2. Andere Ordner: basierend auf IMAP FLAGS (\Seen)
            is_sent_folder_flag = is_sent_folder(folder_name)
            if is_sent_folder_flag:
                is_read_status = True
            else:
                is_read_status = is_read_imap
            
            existing_in_folder = sync_index.get_by_uid(imap_uid_str)
            
            if existing_in_folder:
                try:
                    existing_in_folder.last_imap_sync = datetime.utcnow()
                    # Stelle sicher, dass E-Mail nicht als gelöscht markiert ist (wiederherstellen falls nötig)
                    if existing_in_folder.is_deleted_imap:
                        existing_in_folder.is_deleted_imap = False
                        logging.debug(f"Restoring email {imap_uid_str} in folder '{folder_name}' - was marked as deleted but found on server")
                    existing_in_folder.last_imap_sync = datetime.utcnow()
                    existing_in_folder.is_read = is_read_status  # Synchronisiere Gelesen-Status von IMAP
                    existing_in_folder.is_sent = is_sent_folder_flag  # Aktualisiere is_sent Status
                    stats['updated_emails'] += 1
                    db.session.commit()
                    continue
                except Exception as update_error:
                    if "MySQL server has gone away" in str(update_error) or "ConnectionResetError" in str(update_error):
                        logging.debug("Database connection lost during update, attempting to reconnect...")
                        db.session.rollback()
                        db.session.close()
                        db.session = db.create_scoped_session()
                        sync_index.reload()
                        existing_in_folder = sync_index.get_by_uid(imap_uid_str)
                        if existing_in_folder:
                            existing_in_folder.last_imap_sync = datetime.utcnow()
                            existing_in_folder.is_deleted_imap = False
                            existing_in_folder.is_read = is_read_status  # Synchronisiere Gelesen-Status von IMAP
                            existing_in_folder.is_sent = is_sent_folder_flag  # Aktualisiere is_sent Status
                            stats['updated_emails'] += 1
                            db.session.commit()
                            logging.debug("Database reconnection successful for update")
                        continue
                    else:
                        raise update_error
            
            existing_by_message_id = sync_index.get_by_mid(message_id)
            if existing_by_message_id:
                if existing_by_message_id.folder == folder_name:
                    try:
                        existing_by_message_id.last_imap_sync = datetime.utcnow()
                        existing_by_message_id.is_deleted_imap = False
                        existing_by_message_id.imap_uid = imap_uid_str
                        existing_by_message_id.is_read = is_read_status  # Synchronisiere Gelesen-Status von IMAP
                        existing_by_message_id.is_sent = is_sent_folder_flag  # Aktualisiere is_sent Status
                        stats['updated_emails'] += 1
                        db.session.commit()
                        continue
                    except Exception as update_error:
                        if "MySQL server has gone away" in str(update_error) or "ConnectionResetError" in str(update_error):
                            logging.debug("Database connection lost during update, attempting to reconnect...")
                            db.session.rollback()
                            db.session.close()
                            db.session = db.create_scoped_session()
                            sync_index.reload()
                            existing_by_message_id = sync_index.get_by_mid(message_id)
                            if existing_by_message_id and existing_by_message_id.folder == folder_name:
                                existing_by_message_id.last_imap_sync = datetime.utcnow()
                                existing_by_message_id.is_deleted_imap = False
                                existing_by_message_id.imap_uid = imap_uid_str
                                existing_by_message_id.is_read = is_read_status  # Synchronisiere Gelesen-Status von IMAP
                                existing_by_message_id.is_sent = is_sent_folder_flag  # Aktualisiere is_sent Status
                                stats['updated_emails'] += 1
                                db.session.commit()
                                logging.debug("Database reconnection successful for update")
                            continue
                        else:
                            raise update_error
                else:
                    if not existing_by_message_id.is_deleted_imap:
                        if _is_gmail_virtual_folder(folder_name):
                            # Gmail-Sammelordner (All Mail / Important / Starred) dürfen Mails
                            # nicht aus ihrem primären Ordner (z. B. INBOX) abziehen.
                            continue
                        if _is_inbox_folder(existing_by_message_id.folder) and not _is_trash_or_spam_folder(folder_name):
                            # Solange die Mail noch in INBOX liegt, darf ein zusätzliches Label
                            # (z. B. Custom-Ordner) sie nicht aus INBOX verschieben.
                            continue
                    try:
                        existing_by_message_id.folder = folder_name
                        existing_by_message_id.imap_uid = imap_uid_str
                        existing_by_message_id.last_imap_sync = datetime.utcnow()
                        existing_by_message_id.is_deleted_imap = False
                        existing_by_message_id.is_read = is_read_status  # Synchronisiere Gelesen-Status von IMAP beim Ordnerwechsel
                        existing_by_message_id.is_sent = is_sent_folder_flag  # Aktualisiere is_sent Status
                        stats['moved_emails'] += 1
                        db.session.commit()
                        continue
                    except Exception as move_error:
                        if "MySQL server has gone away" in str(move_error) or "ConnectionResetError" in str(move_error):
                            logging.debug("Database connection lost during move, attempting to reconnect...")
                            db.session.rollback()
                            db.session.close()
                            db.session = db.create_scoped_session()
                            sync_index.reload()
                            existing_by_message_id = sync_index.get_by_mid(message_id)
                            if existing_by_message_id:
                                existing_by_message_id.folder = folder_name
                                existing_by_message_id.imap_uid = imap_uid_str
                                existing_by_message_id.last_imap_sync = datetime.utcnow()
                                existing_by_message_id.is_deleted_imap = False
                                existing_by_message_id.is_read = is_read_status  # Synchronisiere Gelesen-Status von IMAP beim Ordnerwechsel
                                existing_by_message_id.is_sent = is_sent_folder_flag  # Aktualisiere is_sent Status
                                stats['moved_emails'] += 1
                                db.session.commit()
                                logging.debug("Database reconnection successful for move")
                            continue
                        else:
                            raise move_error
            
            # Globale Message-ID existiert evtl. in anderem Postfach – für dieses Postfach neu anlegen.
            # Unique auf message_id: Suffix nur wenn Kollision mit anderem mailbox_id.
            insert_message_id = message_id
            owner_mailbox = sync_index.global_owner_mailbox(message_id)
            if owner_mailbox is not None and owner_mailbox != mailbox_id:
                suffix = f"mb{mailbox_id if mailbox_id is not None else 0}"
                insert_message_id = f"{message_id}#{suffix}"
                existing_suffixed = sync_index.get_by_mid(insert_message_id)
                if existing_suffixed:
                    existing_suffixed.folder = folder_name
                    existing_suffixed.imap_uid = imap_uid_str
                    existing_suffixed.last_imap_sync = datetime.utcnow()
                    existing_suffixed.is_deleted_imap = False
                    existing_suffixed.is_read = is_read_status
                    existing_suffixed.is_sent = is_sent_folder_flag
                    stats['updated_emails'] += 1
                    db.session.commit()
                    continue
            message_id = insert_message_id

            body_text = ""
            body_html = ""
            has_attachments = False
            attachments_data = []
            
            if email_msg.is_multipart():
                for part in email_msg.walk():
                    content_type = part.get_content_type()
                    content_disposition = part.get('Content-Disposition', '')
                    content_id_header = (part.get('Content-ID', '') or '').strip()

                    # Inline-Bilder aus multipart/related haben oft KEIN Content-Disposition,
                    # nur einen Content-ID-Header. Diese Parts müssen trotzdem als Attachment
                    # gespeichert werden, sonst können cid:-Referenzen im HTML nie aufgelöst werden.
                    is_related_inline = (
                        bool(content_id_header)
                        and not content_type.startswith('text/')
                        and not content_type.startswith('multipart/')
                        and 'attachment' not in content_disposition
                        and 'inline' not in content_disposition
                    )

                    if (
                        ('attachment' in content_disposition or 'inline' in content_disposition)
                        and not content_type.startswith('text/')
                    ) or is_related_inline:
                        has_attachments = True
                        if is_related_inline:
                            content_disposition = (content_disposition or '') + '; inline'
                        
                        try:
                            filename = part.get_filename()
                            if not filename:
                                extension = content_type.split('/')[-1] if '/' in content_type else 'bin'
                                filename = f"attachment_{len(attachments_data)}.{extension}"
                            
                            if filename:
                                filename = decode_header_field(filename)
                                # Kürze Dateinamen auf maximal 500 Zeichen (Datenbanklimit)
                                filename = truncate_filename(filename, max_length=500)
                            
                            try:
                                payload = None
                                try:
                                    payload = part.get_payload(decode=True)
                                except Exception as decode_error:
                                    logging.error(f"Failed to decode attachment '{filename}': {decode_error}")
                                    has_attachments = True
                                    continue
                                
                                if payload:
                                    from io import BytesIO
                                    from app.utils.upload_scanner import scan_uploaded_file

                                    scan_res = scan_uploaded_file(
                                        BytesIO(payload),
                                        filename,
                                        strict_content_match=False,
                                    )
                                    if not scan_res.clean:
                                        logging.warning(
                                            f"Eingehender E-Mail-Anhang '{filename}' durch Virenscanner blockiert "
                                            f"({scan_res.threat or 'MALWARE'}): {scan_res.reason or ''}"
                                        )
                                        attachments_data.append({
                                            'filename': filename,
                                            'content_type': EmailAttachment.BLOCKED_MALWARE_CONTENT_TYPE,
                                            'content': None,
                                            'file_path': None,
                                            'size': len(payload),
                                            'is_inline': False,
                                            'content_id': None,
                                            'is_large_file': False,
                                        })
                                        continue

                                    attachment_size = len(payload)
                                    
                                    max_db_size = 1 * 1024 * 1024
                                    
                                    content_type = sanitize_attachment_content_type(content_type)
                                    if attachment_size > max_db_size:
                                        import os
                                        
                                        attachments_dir = os.path.join(current_app.config['UPLOAD_FOLDER'], 'attachments')
                                        file_path = build_safe_attachment_disk_path(attachments_dir, filename)
                                        
                                        try:
                                            with open(file_path, 'wb') as f:
                                                f.write(payload)
                                            logging.debug(f"Large attachment saved to disk: {file_path}")
                                            
                                            attachments_data.append({
                                                'filename': filename,
                                                'content_type': content_type,
                                                'content': None,
                                                'file_path': file_path,
                                                'size': attachment_size,
                                                'is_inline': 'inline' in content_disposition,
                                                'content_id': part.get('Content-ID', '').strip('<>'),
                                                'is_large_file': True
                                            })
                                        except Exception as file_error:
                                            logging.error(f"Error saving large file to disk: {file_error}")
                                            attachments_data.append({
                                                'filename': filename,
                                                'content_type': content_type,
                                                'content': payload,
                                                'file_path': None,
                                                'size': attachment_size,
                                                'is_inline': 'inline' in content_disposition,
                                                'content_id': part.get('Content-ID', '').strip('<>'),
                                                'is_large_file': False
                                            })
                                    else:
                                        attachments_data.append({
                                            'filename': filename,
                                            'content_type': content_type,
                                            'content': payload,
                                            'file_path': None,
                                            'size': attachment_size,
                                            'is_inline': 'inline' in content_disposition,
                                            'content_id': part.get('Content-ID', '').strip('<>'),
                                            'is_large_file': False
                                        })
                                    
                                    logging.debug(f"Added attachment: '{filename}' ({attachment_size / (1024*1024):.2f} MB) - {'disk' if attachment_size > max_db_size else 'database'}")
                            except MemoryError as mem_error:
                                logging.error(f"Memory error processing attachment '{filename}': {mem_error}. Email will be saved without this attachment.")
                                has_attachments = True
                                continue
                            except Exception as payload_error:
                                logging.error(f"Error getting payload for attachment '{filename}': {payload_error}. Email will be saved without this attachment.")
                                has_attachments = True
                                continue
                        except Exception as e:
                            logging.error(f"Error processing attachment '{filename if 'filename' in locals() else 'unknown'}': {e}. Email will be saved without this attachment.")
                            has_attachments = True
                            continue
                    
                    if content_type == "text/plain":
                        try:
                            payload = part.get_payload(decode=True)
                            if payload:
                                decoded_text = decode_email_payload(part, payload)
                                if decoded_text.strip():
                                    body_text = decoded_text
                        except Exception as e:
                            logging.error(f"Error processing plain text part: {e}")
                    elif content_type == "text/html":
                        try:
                            payload = part.get_payload(decode=True)
                            if payload:
                                decoded_html = decode_email_payload(part, payload)
                                if decoded_html.strip():
                                    if body_html:
                                        body_html += "\n" + decoded_html
                                    else:
                                        body_html = decoded_html
                        except Exception as e:
                            logging.error(f"Error processing HTML part: {e}")
            else:
                content_type = email_msg.get_content_type()
                try:
                    payload = email_msg.get_payload(decode=True)
                    if payload:
                        decoded_content = decode_email_payload(email_msg, payload)
                        
                        if content_type == "text/html":
                            if decoded_content.strip():
                                body_html = decoded_content
                        else:
                            if decoded_content.strip():
                                body_text = decoded_content
                except Exception as e:
                    logging.error(f"Error processing single part email: {e}")
            
            
            html_max_length = current_app.config.get('EMAIL_HTML_MAX_LENGTH', 0)
            text_max_length = current_app.config.get('EMAIL_TEXT_MAX_LENGTH', 10000)
            
            if html_max_length > 0 and body_html and len(body_html) > html_max_length:
                body_html = body_html[:html_max_length]
            
            if text_max_length > 0 and body_text and len(body_text) > text_max_length:
                body_text = body_text[:text_max_length]

            # Bestimme is_read Status:
            # 1. E-Mails im "Sent"-Ordner sind immer als gelesen markiert (man hat sie selbst versendet)
            # 2. Andere Ordner: basierend auf IMAP FLAGS (\Seen)
            is_sent_folder_flag = is_sent_folder(folder_name)
            if is_sent_folder_flag:
                is_read_status = True
            else:
                is_read_status = is_read_imap

            # Booking-Thread: Antworten auf Buchungsmails zusätzlich im Buchungs-Thread speichern,
            # aber weiterhin im Mail-Modul synchronisieren.
            if not is_sent_folder_flag:
                try:
                    from app.utils.booking_messages import try_route_inbound_email
                    routed = try_route_inbound_email(
                        email_msg,
                        message_id=message_id,
                        sender=sender,
                        subject=subject,
                        recipients=recipients or '',
                        body_text=body_text or '',
                        body_html=body_html or '',
                    )
                    if routed:
                        logging.info(
                            f"Email {message_id} routed to booking thread and kept for mail sync "
                            f"(folder={folder_name})"
                        )
                except Exception as booking_route_error:
                    logging.error(f"Booking email routing failed: {booking_route_error}")
            
            email_entry = EmailMessage(
                message_id=message_id,
                sender=sender,
                subject=subject,
                recipients=recipients or 'Unknown',
                cc=cc,
                bcc=bcc,
                body_text=body_text if body_text else '',
                body_html=body_html if body_html else '',
                has_attachments=has_attachments,
                folder=folder_name,
                imap_uid=imap_uid_str,
                last_imap_sync=datetime.utcnow(),
                is_deleted_imap=False,
                received_at=received_at,
                is_read=is_read_status,
                is_sent=is_sent_folder_flag,
                mailbox_id=mailbox_id,
            )
            
            try:
                db.session.add(email_entry)
                db.session.flush()
                sync_index.remember(email_entry)
            except IntegrityError as integrity_error:
                if "Duplicate entry" in str(integrity_error) or "1062" in str(integrity_error):
                    logging.debug(f"Email with message_id '{message_id}' already exists in another folder, skipping")
                    stats['skipped_emails'] += 1
                    db.session.rollback()
                    continue
                else:
                    raise
            
            for attachment_data in attachments_data:
                try:
                    attachment_size = attachment_data['size']
                    filename = truncate_filename(attachment_data['filename'], max_length=500)
                    
                    if attachment_size > 1 * 1024 * 1024:
                        logging.info(f"Processing large attachment: '{filename}' ({attachment_size / (1024*1024):.2f} MB) - from disk")
                    
                    attachment = EmailAttachment(
                        email_id=email_entry.id,
                        filename=filename,
                        content_type=attachment_data['content_type'],
                        size=attachment_size,
                        content=attachment_data.get('content'),
                        file_path=attachment_data.get('file_path'),
                        is_inline=attachment_data['is_inline'],
                        content_id=attachment_data['content_id'] if attachment_data['content_id'] else None,
                        is_large_file=attachment_data.get('is_large_file', False)
                    )
                    
                    db.session.add(attachment)
                    
                    if attachment_size > 1 * 1024 * 1024:
                        try:
                            db.session.flush()
                            logging.debug(f"Successfully flushed attachment '{filename}' ({attachment_size / (1024*1024):.2f} MB) to database")
                        except Exception as flush_error:
                            logging.debug(f"Flush failed for '{filename}', will commit with email: {flush_error}")
                except Exception as e:
                    logging.error(f"Error saving attachment '{attachment_data['filename']}' ({attachment_data['size'] / (1024*1024):.2f} MB): {e}")
                    import traceback
                    logging.error(f"Traceback: {traceback.format_exc()}")
                    continue
            
            try:
                db.session.commit()
                stats['new_emails'] += 1
                moved_by_rspamd = False
                if _is_inbox_folder(folder_name) and not is_sent_folder_flag:
                    try:
                        from app.utils.rspamd import (
                            check_email_with_rspamd,
                            get_rspamd_config,
                            is_rspamd_enabled_for_mailbox,
                            mark_email_spam_state,
                        )
                        if is_rspamd_enabled_for_mailbox(mailbox_id):
                            rspamd_res = check_email_with_rspamd(email_entry, raw_bytes=raw_email)
                            if rspamd_res.get('ok'):
                                email_entry.rspamd_scanned = True
                                db.session.commit()
                                if rspamd_res.get('is_spam') and get_rspamd_config().get('auto_move', True):
                                    move_res = mark_email_spam_state(email_entry, is_spam=True, learn=False)
                                    if move_res.get('success'):
                                        moved_by_rspamd = True
                                        stats['moved_emails'] += 1
                    except Exception as rspamd_err:
                        logging.warning(f"Rspamd sync check skipped: {rspamd_err}")
                if not moved_by_rspamd:
                    if _is_inbox_folder(folder_name) and not is_sent_folder_flag and not is_read_status:
                        stats['new_unread_inbox_ids'].append(email_entry.id)
                    try:
                        from app.blueprints.email.auto_reply import maybe_send_auto_reply
                        maybe_send_auto_reply(
                            email_entry,
                            email_msg,
                            folder_name=folder_name,
                            mailbox_id=mailbox_id,
                        )
                    except Exception as auto_reply_err:
                        logging.error(f"Auto-reply hook failed: {auto_reply_err}")
            except Exception as commit_error:
                if "Duplicate entry" in str(commit_error) or "1062" in str(commit_error):
                    logging.debug(f"Email with message_id '{message_id}' already exists, skipping duplicate")
                    stats['skipped_emails'] += 1
                    db.session.rollback()
                    continue
                if "MySQL server has gone away" in str(commit_error) or "ConnectionResetError" in str(commit_error):
                    logging.debug("Database connection lost, attempting to reconnect...")
                    db.session.rollback()
                    db.session.close()
                    db.session = db.create_scoped_session()
                    db.session.add(email_entry)
                    db.session.flush()
                    for attachment_data in attachments_data:
                        try:
                            attachment = EmailAttachment(
                                email_id=email_entry.id,
                                filename=attachment_data['filename'],
                                content_type=attachment_data['content_type'],
                                size=attachment_data['size'],
                                content=attachment_data.get('content'),
                                file_path=attachment_data.get('file_path'),
                                is_inline=attachment_data['is_inline'],
                                content_id=attachment_data['content_id'] if attachment_data['content_id'] else None,
                                is_large_file=attachment_data.get('is_large_file', False)
                            )
                            db.session.add(attachment)
                        except Exception as e:
                            logging.error(f"Error saving attachment {attachment_data['filename']}: {e}")
                            continue
                    db.session.commit()
                    stats['new_emails'] += 1
                    if _is_inbox_folder(folder_name) and not is_sent_folder_flag and not is_read_status:
                        stats['new_unread_inbox_ids'].append(email_entry.id)
                    logging.debug("Database reconnection successful")
                    try:
                        from app.blueprints.email.auto_reply import maybe_send_auto_reply
                        maybe_send_auto_reply(
                            email_entry,
                            email_msg,
                            folder_name=folder_name,
                            mailbox_id=mailbox_id,
                        )
                    except Exception as auto_reply_err:
                        logging.error(f"Auto-reply hook failed: {auto_reply_err}")
                else:
                    raise commit_error
        except Exception as e:
            stats['errors'] += 1
            subject_display = subject if 'subject' in locals() and subject else "Unknown"
            logging.error(f"Error saving email '{subject_display}': {e}")
            import traceback
            logging.error(f"Traceback: {traceback.format_exc()}")
            db.session.rollback()
            continue
            
        except MemoryError as mem_error:
            stats['errors'] += 1
            logging.error(f"Memory error syncing email from folder '{folder_name}': {mem_error}")
            db.session.rollback()
            continue
        except Exception as e:
            stats['errors'] += 1
            logging.error(f"Error syncing email from folder '{folder_name}': {e}")
            import traceback
            logging.error(f"Traceback: {traceback.format_exc()}")
            db.session.rollback()
            continue




def apply_folder_flags(fetched: FolderFetch, stats: dict) -> None:
    """Step 4 — lokale Zeilen markieren, deren UID auf dem Server fehlt."""
    from app.utils.email_sync_index import mark_missing_server_uids

    highest_uid = fetched.highest_uid
    seq_to_uid = fetched.seq_to_uid
    all_seq_numbers = fetched.all_seq_numbers
    folder_name = fetched.sync_index.folder_name
    sync_index = fetched.sync_index

    # Für die Prüfung gelöschter E-Mails: Hole alle UIDs vom Server (nur wenn nicht erste Sync)
    # WICHTIG: Nur prüfen, wenn seq_to_uid vollständig ist (alle E-Mails haben UIDs)
    if highest_uid and len(seq_to_uid) > 0 and len(seq_to_uid) == len(all_seq_numbers):
        # Nur wenn wir schon E-Mails haben UND das UID-Mapping vollständig ist, prüfen wir auf gelöschte
        current_imap_uids = set(seq_to_uid.values())
        mark_missing_server_uids(sync_index, current_imap_uids, stats)
    else:
        # UID-Mapping ist nicht vollständig - keine Prüfung auf gelöschte E-Mails
        # (verhindert, dass E-Mails fälschlicherweise gelöscht werden)
        if highest_uid:
            logging.debug(f"Skipping deleted email check for folder '{folder_name}' - UID mapping incomplete ({len(seq_to_uid)}/{len(all_seq_numbers)})")



def sync_emails_from_folder(folder_name, mail_conn=None, mailbox=None):
    """Sync emails from a specific IMAP folder with bidirectional support.

    Args:
        folder_name: IMAP-Ordnername
        mail_conn: Optionale bestehende IMAP-Verbindung (wird nicht geschlossen).
                   Wenn None, wird eine neue Verbindung geöffnet und am Ende geschlossen.
        mailbox: Optional Mailbox model (None = Hauptpostfach)
    """
    ok, message, conn = connect_folder_for_sync(folder_name, mail_conn, mailbox)
    if conn is None:
        return ok, message
    mail_conn, owns_connection, mailbox_id = conn
    stats = _empty_stats()
    closed = False
    try:
        ok, message, fetched = fetch_folder_messages(mail_conn, folder_name, mailbox_id)
        if fetched is None:
            return ok, message
        apply_folder_flags(fetched, stats)
        upsert_folder_emails(mail_conn, folder_name, mailbox_id, fetched, stats)

        db.session.commit()

        if _is_inbox_folder(folder_name):
            try:
                from app.utils.rspamd import scan_unscanned_emails_for_mailbox
                backfill_res = scan_unscanned_emails_for_mailbox(
                    mailbox_id=mailbox_id,
                    folder_name=folder_name,
                    limit=100,
                )
                stats['moved_emails'] += backfill_res.get('moved', 0)
            except Exception as rspamd_backfill_err:
                logging.warning(f"Rspamd backfill scan skipped: {rspamd_backfill_err}")
        
        # Schließe IMAP-Verbindung sicher
        try:
            if owns_connection:
                _imap_logout(mail_conn)
                closed = True
        except Exception as close_error:
            logging.debug(f"Fehler beim Schließen der IMAP-Verbindung: {close_error}")
        
        # Navbar-/Dashboard-Badge: immer aktuellen Unread-Stand pushen
        try:
            from app.utils.email_counts import emit_email_unread_update
            emit_email_unread_update()
        except Exception as e:
            logging.error(f"Fehler beim Senden der Dashboard-Updates für E-Mails: {e}")

        if stats['new_unread_inbox_ids']:
            try:
                send_email_notification(stats['new_unread_inbox_ids'][-1])
            except Exception as e:
                logging.error(f"Fehler beim Senden der E-Mail-Benachrichtigung: {e}")

        sync_details = []
        if stats['new_emails'] > 0:
            sync_details.append(f"{stats['new_emails']} neu")
        if stats['updated_emails'] > 0:
            sync_details.append(f"{stats['updated_emails']} übersprungen")
        if stats['moved_emails'] > 0:
            sync_details.append(f"{stats['moved_emails']} verschoben")
        if stats['deleted_emails'] > 0:
            sync_details.append(f"{stats['deleted_emails']} gelöscht")
        
        if sync_details:
            result_msg = f"Ordner '{folder_name}': {', '.join(sync_details)}"
        else:
            result_msg = f"Ordner '{folder_name}': Keine Änderungen"
        
        return True, result_msg

    except Exception as e:
        logging.error(f"Email sync from folder failed: {str(e)}")
        import traceback
        logging.error(f"Traceback: {traceback.format_exc()}")
        return False, f"E-Mail-Sync-Fehler für Ordner '{folder_name}': {str(e)}"
    finally:
        if owns_connection and not closed:
            _imap_logout(mail_conn)
