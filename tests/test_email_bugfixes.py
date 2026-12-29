"""Tests for email notification deduplication/filtering and INBOX.* folder tree loading."""

import os
os.environ['PRISMATEAMS_SKIP_BACKGROUND_JOBS'] = '1'
os.environ['PRISMATEAMS_SKIP_SCHEMA_INIT'] = '1'
os.environ['PRISMATEAMS_RUNNING_MIGRATIONS'] = '1'
os.environ['FLASK_ENV'] = 'testing'

from datetime import datetime
from unittest.mock import patch

import pytest

from app import create_app, db
from app.blueprints.email.folder_sync import (
    _empty_stats,
    _is_inbox_folder,
    sync_emails_from_folder,
)
from app.blueprints.email.imap_client import is_standard_mail_folder, strip_inbox_prefix
from app.blueprints.email.mailbox import _build_folder_tree
from app.models.email import EmailFolder, EmailMessage
from app.models.notification import NotificationSettings
from app.models.user import User
from app.utils.notifications import send_email_notification


@pytest.fixture(scope='module')
def app_instance():
    app = create_app('testing')
    app.config.update({
        'TESTING': True,
        'WTF_CSRF_ENABLED': False,
        'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
        'RATELIMIT_ENABLED': False,
    })
    return app


@pytest.fixture
def db_ctx(app_instance):
    with app_instance.app_context():
        db.create_all()
        yield db
        db.session.remove()
        db.drop_all()


def test_inbox_prefixed_standard_folders_and_display_names():
    assert strip_inbox_prefix('INBOX.Drafts') == 'Drafts'
    assert strip_inbox_prefix('INBOX/Trash') == 'Trash'
    assert strip_inbox_prefix('Drafts') == 'Drafts'

    for name in ('INBOX', 'INBOX.Drafts', 'INBOX.Sent', 'INBOX.Trash', 'INBOX.Spam', 'INBOX/Archive'):
        assert is_standard_mail_folder(name) is True

    assert is_standard_mail_folder('INBOX.Kunden') is False

    assert EmailFolder.get_folder_display_name('INBOX') == 'Posteingang'
    assert EmailFolder.get_folder_display_name('INBOX.Drafts') == 'Entwürfe'
    assert EmailFolder.get_folder_display_name('INBOX.Sent') == 'Gesendet'
    assert EmailFolder.get_folder_display_name('INBOX.Trash') == 'Papierkorb'
    assert EmailFolder.get_folder_display_name('INBOX.Spam') == 'Spam'


def test_build_folder_tree_includes_inbox_children_and_standard_order(db_ctx):
    folders = [
        EmailFolder(name='INBOX', display_name='Posteingang', folder_type='standard', is_system=True, separator='.'),
        EmailFolder(name='INBOX.Spam', display_name='Spam', folder_type='standard', is_system=True, parent_folder='INBOX', separator='.'),
        EmailFolder(name='INBOX.Trash', display_name='Papierkorb', folder_type='standard', is_system=True, parent_folder='INBOX', separator='.'),
        EmailFolder(name='INBOX.Sent', display_name='Gesendet', folder_type='standard', is_system=True, parent_folder='INBOX', separator='.'),
        EmailFolder(name='INBOX.Drafts', display_name='Entwürfe', folder_type='standard', is_system=True, parent_folder='INBOX', separator='.'),
        EmailFolder(name='INBOX.Kunden', display_name='Kunden', folder_type='custom', is_system=False, parent_folder='INBOX', separator='.'),
        EmailFolder(name='INBOX.Kunden.VIP', display_name='VIP', folder_type='custom', is_system=False, parent_folder='INBOX.Kunden', separator='.'),
    ]
    tree = _build_folder_tree(folders)
    names = [entry['folder'].name for entry in tree]
    assert names == [
        'INBOX',
        'INBOX.Drafts',
        'INBOX.Sent',
        'INBOX.Trash',
        'INBOX.Spam',
        'INBOX.Kunden',
        'INBOX.Kunden.VIP',
    ]
    depths = {entry['folder'].name: entry['depth'] for entry in tree}
    assert depths['INBOX.Kunden'] == 0
    assert depths['INBOX.Kunden.VIP'] == 1


def test_send_email_notification_ignores_read_sent_deleted_and_non_inbox(db_ctx):
    user = User(
        first_name='Mail',
        last_name='User',
        email='mailuser@example.com',
        is_active=True,
        is_admin=True,
        has_full_access=True,
        is_email_confirmed=True,
        notifications_enabled=True,
        email_notifications=True,
    )
    user.set_password('Secret123!')
    db_ctx.session.add(user)
    db_ctx.session.flush()
    db_ctx.session.add(NotificationSettings(
        user_id=user.id,
        email_notifications_enabled=True,
        email_portal_enabled=True,
        email_push_enabled=False,
    ))

    # Even with an existing unread email in INBOX, notifying for a read/spam/sent/deleted email must return 0.
    unread_inbox = EmailMessage(
        message_id='<unread-inbox@example.com>',
        sender='a@example.com',
        subject='Unread',
        recipients='mailuser@example.com',
        folder='INBOX',
        is_read=False,
        is_sent=False,
        is_deleted_imap=False,
        received_at=datetime.utcnow(),
    )
    read_inbox = EmailMessage(
        message_id='<read-inbox@example.com>',
        sender='a@example.com',
        subject='Read',
        recipients='mailuser@example.com',
        folder='INBOX',
        is_read=True,
        is_sent=False,
        is_deleted_imap=False,
        received_at=datetime.utcnow(),
    )
    spam_unread = EmailMessage(
        message_id='<spam@example.com>',
        sender='spam@example.com',
        subject='Spam',
        recipients='mailuser@example.com',
        folder='INBOX.Spam',
        is_read=False,
        is_sent=False,
        is_deleted_imap=False,
        received_at=datetime.utcnow(),
    )
    deleted_unread = EmailMessage(
        message_id='<deleted@example.com>',
        sender='a@example.com',
        subject='Deleted',
        recipients='mailuser@example.com',
        folder='INBOX',
        is_read=False,
        is_sent=False,
        is_deleted_imap=True,
        received_at=datetime.utcnow(),
    )
    db_ctx.session.add_all([unread_inbox, read_inbox, spam_unread, deleted_unread])
    db_ctx.session.commit()

    with patch('app.utils.notifications.notify_user', return_value=True) as mock_notify:
        assert send_email_notification(read_inbox.id) == 0
        assert send_email_notification(spam_unread.id) == 0
        assert send_email_notification(deleted_unread.id) == 0
        mock_notify.assert_not_called()

        assert send_email_notification(unread_inbox.id) == 1
        mock_notify.assert_called_once()


def test_sync_emails_from_folder_only_notifies_on_new_unread_inbox(db_ctx):
    assert _is_inbox_folder('INBOX') is True
    assert _is_inbox_folder('INBOX.Trash') is False
    assert 'new_unread_inbox_ids' in _empty_stats()

    def _fake_upsert_no_unread(_conn, folder_name, _mb_id, _fetched, stats):
        stats['new_emails'] += 1  # e.g. already-read or non-INBOX email

    with (
        patch('app.blueprints.email.folder_sync.connect_folder_for_sync', return_value=(True, None, (object(), False, None))),
        patch('app.blueprints.email.folder_sync.fetch_folder_messages', return_value=(True, None, object())),
        patch('app.blueprints.email.folder_sync.apply_folder_flags'),
        patch('app.blueprints.email.folder_sync.upsert_folder_emails', side_effect=_fake_upsert_no_unread),
        patch('app.blueprints.email.folder_sync.send_email_notification') as mock_send,
    ):
        ok, _ = sync_emails_from_folder('INBOX.Trash')
        assert ok is True
        mock_send.assert_not_called()

    def _fake_upsert_unread(_conn, folder_name, _mb_id, _fetched, stats):
        stats['new_emails'] += 1
        stats['new_unread_inbox_ids'].append(999)

    with (
        patch('app.blueprints.email.folder_sync.connect_folder_for_sync', return_value=(True, None, (object(), False, None))),
        patch('app.blueprints.email.folder_sync.fetch_folder_messages', return_value=(True, None, object())),
        patch('app.blueprints.email.folder_sync.apply_folder_flags'),
        patch('app.blueprints.email.folder_sync.upsert_folder_emails', side_effect=_fake_upsert_unread),
        patch('app.blueprints.email.folder_sync.send_email_notification') as mock_send,
    ):
        ok, _ = sync_emails_from_folder('INBOX')
        assert ok is True
        mock_send.assert_called_once_with(999)


def test_parse_imap_list_entry_and_utf7_select():
    from app.blueprints.email.imap_client import (
        _encode_imap_utf7,
        _parse_imap_list_entry,
        _select_imap_folder,
    )

    assert _parse_imap_list_entry(b'(\\HasNoChildren) "." INBOX.Trash') == ('INBOX.Trash', '.', False)
    assert _parse_imap_list_entry(b'(\\Noselect \\HasChildren) "/" "[Gmail]"') == ('[Gmail]', '/', True)
    assert _parse_imap_list_entry(b'(\\HasNoChildren) NIL INBOX') == ('INBOX', '/', False)
    assert _parse_imap_list_entry((b'(\\HasNoChildren) "." {11}', b'INBOX.B\xc3\xbcro')) == ('INBOX.Büro', '.', False)

    assert _encode_imap_utf7('Entwürfe') == 'Entw&APw-rfe'

    class FakeImap:
        def __init__(self):
            self.tried = []

        def select(self, name):
            self.tried.append(name)
            if name == 'Entw&APw-rfe':
                return ('OK', [b'1'])
            return ('NO', [b'Mailbox does not exist'])

    conn = FakeImap()
    ok, _ = _select_imap_folder(conn, 'Entwürfe')
    assert ok is True
    assert 'Entw&APw-rfe' in conn.tried


def test_build_folder_tree_prefers_synced_inbox_prefixed_over_bootstrap(db_ctx):
    now = datetime.utcnow()
    bootstrap_trash = EmailFolder(
        name='Trash',
        display_name='Papierkorb',
        folder_type='standard',
        is_system=True,
        last_synced=None,
    )
    imap_trash = EmailFolder(
        name='INBOX.Trash',
        display_name='Papierkorb',
        folder_type='standard',
        is_system=True,
        last_synced=now,
    )
    tree = _build_folder_tree([bootstrap_trash, imap_trash])
    names = [entry['folder'].name for entry in tree]
    assert 'INBOX.Trash' in names
    assert 'Trash' not in names


def test_sync_imap_folders_removes_stale_bootstrap_folders_and_resolves_alias(db_ctx):
    from app.blueprints.email.mailbox import _resolve_mailbox_folder
    from app.blueprints.email.sync import sync_imap_folders

    # Simulate bootstrap folders created before IMAP sync
    for name, disp in [('INBOX', 'Posteingang'), ('Trash', 'Papierkorb'), ('Sent', 'Gesendet')]:
        db.session.add(EmailFolder(name=name, display_name=disp, folder_type='standard', is_system=True))
    db.session.commit()

    class FakeConn:
        def list(self, directory='""', pattern='*'):
            if directory == '"[Gmail]"' or directory == '"[Google Mail]"':
                return ('NO', [])
            return ('OK', [
                b'(\\HasChildren) "." INBOX',
                b'(\\HasNoChildren) "." INBOX.Drafts',
                b'(\\HasNoChildren) "." INBOX.Sent',
                b'(\\HasNoChildren) "." INBOX.Trash',
                b'(\\HasNoChildren) "." INBOX.Spam',
                b'(\\Noselect \\HasChildren) "." Public',
            ])

        def namespace(self):
            return ('OK', [b'(("INBOX." ".")) NIL NIL'])

        def close(self):
            pass

        def logout(self):
            pass

    with patch('app.blueprints.email.sync.connect_imap', return_value=FakeConn()):
        ok, _ = sync_imap_folders(mailbox=None)
        assert ok is True

    db_names = {f.name for f in EmailFolder.query.filter(EmailFolder.mailbox_id.is_(None)).all()}
    assert 'INBOX' in db_names
    assert 'INBOX.Trash' in db_names
    assert 'INBOX.Sent' in db_names
    assert 'Trash' not in db_names
    assert 'Sent' not in db_names
    assert 'Public' not in db_names

    resolved = _resolve_mailbox_folder('Trash', mailbox_id=None)
    assert resolved is not None
    assert resolved.name == 'INBOX.Trash'


def test_discover_folders_plesk_courier_and_lsub_fallback(db_ctx):
    from app.blueprints.email.sync import sync_imap_folders

    class PleskNoNamespaceConn:
        def list(self, directory='""', pattern='*'):
            if pattern == 'INBOX.*':
                return ('OK', [
                    b'(\\HasNoChildren) "." "INBOX.Drafts"',
                    b'(\\HasNoChildren) "." "INBOX.Sent"',
                    b'(\\HasNoChildren) "." "INBOX.Trash"',
                    b'(\\HasNoChildren) "." "INBOX.Gel&APY-schte Elemente"',
                    b'(\\HasNoChildren) "." "INBOX.Kunden"',
                ])
            if directory == '""' and pattern == '*':
                return ('OK', [b'(\\HasChildren) "." INBOX'])
            return ('OK', [])

        def namespace(self):
            return ('NO', [])

        def lsub(self):
            return ('OK', [b'(\\HasNoChildren) "." "INBOX.Archiv_Extra"'])

        def close(self):
            pass

        def logout(self):
            pass

    with patch('app.blueprints.email.sync.connect_imap', return_value=PleskNoNamespaceConn()):
        ok, _ = sync_imap_folders(mailbox=None)
        assert ok is True

    db_names = {f.name for f in EmailFolder.query.filter(EmailFolder.mailbox_id.is_(None)).all()}
    assert {
        'INBOX',
        'INBOX.Drafts',
        'INBOX.Sent',
        'INBOX.Trash',
        'INBOX.Gel&APY-schte Elemente',
        'INBOX.Kunden',
        'INBOX.Archiv_Extra',
    }.issubset(db_names)


def test_folder_sync_handles_flags_before_uid_and_missing_lower_uids(db_ctx):
    # Pre-seed DB with a high UID (50) in INBOX.Trash, while server has UIDs 5 and 6
    existing_high = EmailMessage(
        message_id='<old-high@example.com>',
        sender='old@example.com',
        subject='Old High',
        recipients='enrico@alleins.de',
        folder='INBOX.Trash',
        imap_uid='50',
        is_read=True,
        received_at=datetime.utcnow(),
    )
    db.session.add(existing_high)
    db.session.commit()

    raw_msg_5 = (
        b'From: sender5@example.com\r\n'
        b'To: enrico@alleins.de\r\n'
        b'Subject: Trash Mail 5\r\n'
        b'Message-ID: <trash-5@example.com>\r\n'
        b'Date: Sun, 29 Nov 2026 20:00:00 +0100\r\n\r\nHello 5'
    )
    raw_msg_6 = (
        b'From: sender6@example.com\r\n'
        b'To: enrico@alleins.de\r\n'
        b'Subject: Trash Mail 6\r\n'
        b'Message-ID: <trash-6@example.com>\r\n'
        b'Date: Sun, 29 Nov 2026 20:05:00 +0100\r\n\r\nHello 6'
    )

    class FakeTrashConn:
        def select(self, folder):
            if folder in ('INBOX.Trash', '"INBOX.Trash"'):
                return ('OK', [b'2'])
            return ('NO', [b'NONEXISTENT'])

        def search(self, charset, criterion):
            return ('OK', [b'1 2'])

        def fetch(self, seq, parts):
            if parts == '(UID FLAGS)':
                return ('OK', [
                    b'1 (FLAGS (\\Seen) UID 5)',
                    b'2 (FLAGS () UID 6)',
                ])
            if parts == '(BODY.PEEK[])':
                if str(seq) == '1':
                    return ('OK', [b'1 (FLAGS (\\Seen))', (b'1 (BODY[] {100}', raw_msg_5), b')'])
                if str(seq) == '2':
                    return ('OK', [(b'2 (BODY[] {100}', raw_msg_6), b')'])
            if parts == '(FLAGS)':
                return ('OK', [b'1 (FLAGS (\\Seen))'] if str(seq) == '1' else [b'2 (FLAGS ())'])
            return ('NO', [])

        def close(self):
            pass

        def logout(self):
            pass

    with (
        patch('app.blueprints.email.folder_sync.connect_imap', return_value=FakeTrashConn()),
        patch('app.utils.email_counts.emit_email_unread_update'),
    ):
        ok, msg = sync_emails_from_folder('INBOX.Trash', mailbox=None)
        assert ok is True, msg

    trash_msgs = EmailMessage.query.filter_by(folder='INBOX.Trash').all()
    subjects = {m.subject for m in trash_msgs}
    assert 'Trash Mail 5' in subjects
    assert 'Trash Mail 6' in subjects


def test_cleanup_does_not_delete_valid_alias_or_high_uid_emails(db_ctx):
    from app.blueprints.email.mailbox import _cleanup_main_mailbox_folder_pollution

    msgs = []
    for i in range(1, 10):
        msgs.append(EmailMessage(
            message_id=f'<low-{i}@example.com>',
            sender='a@example.com',
            subject=f'Low {i}',
            recipients='enrico@alleins.de',
            folder='INBOX',
            imap_uid=str(i),
            received_at=datetime.utcnow(),
        ))
    # High UID + alias recipient (should NOT be purged!)
    msgs.append(EmailMessage(
        message_id='<alias-high@example.com>',
        sender='customer@example.com',
        subject='Alias Mail',
        recipients='info@alleins.de',
        folder='INBOX',
        imap_uid='5000',
        received_at=datetime.utcnow(),
    ))
    db.session.add_all(msgs)
    db.session.commit()

    with patch('app.utils.multi_mailboxes.is_email_multi_enabled', return_value=True), \
         patch('app.utils.multi_mailboxes.cleanup_orphaned_multi_mailbox_rows', return_value={}):
        _cleanup_main_mailbox_folder_pollution()

    assert EmailMessage.query.filter_by(message_id='<alias-high@example.com>').first() is not None


def test_decode_email_payload_utf8_umlauts_and_emojis():
    from email.mime.text import MIMEText
    from app.blueprints.email.imap_client import decode_email_payload

    text = 'fyi 🙂\nPädagogische Projektleitung — möchten durchgeführt für Unterstützung 🎉'
    part = MIMEText(text, 'plain', 'utf-8')
    payload = part.get_payload(decode=True)
    assert decode_email_payload(part, payload) == text

    # Without explicit charset header (payload is raw UTF-8 bytes)
    raw_bytes = text.encode('utf-8')
    assert decode_email_payload(None, raw_bytes) == text

    # Mislabeled charset=iso-8859-1 carrying UTF-8 bytes
    mislabeled = MIMEText('', 'plain', 'iso-8859-1')
    assert decode_email_payload(mislabeled, raw_bytes) == text


def test_decode_email_payload_true_cp1252_and_latin1():
    from email.mime.text import MIMEText
    from app.blueprints.email.imap_client import decode_email_payload

    cp1252_text = 'Preis: 10 € für Prüfungen – Grüße'
    cp1252_bytes = cp1252_text.encode('cp1252')
    part_cp1252 = MIMEText('', 'plain', 'windows-1252')
    assert decode_email_payload(part_cp1252, cp1252_bytes) == cp1252_text

    # Without charset header, valid cp1252 (not valid UTF-8) falls back cleanly
    assert decode_email_payload(None, cp1252_bytes) == cp1252_text


def test_repair_mojibake_fixes_corrupted_text_and_preserves_valid_unicode():
    from app.blueprints.email.imap_client import repair_mojibake

    broken = (
        'fyi ðŸ™‚\n'
        'PÃ¤dagogische Projektleitung\n'
        'mÃ¶chten wir Euch eine Schulung anbieten.\n'
        'durchgefÃ¼hrt, prÃ¼fen, beigefÃ¼gte, sorgfÃ¤ltig, darÃ¼ber, pÃ¼nktlich, fÃ¼r Ihre UnterstÃ¼tzung!'
    )
    expected = (
        'fyi 🙂\n'
        'Pädagogische Projektleitung\n'
        'möchten wir Euch eine Schulung anbieten.\n'
        'durchgeführt, prüfen, beigefügte, sorgfältig, darüber, pünktlich, für Ihre Unterstützung!'
    )
    assert repair_mojibake(broken) == expected

    # Clean German, French, Portuguese and emojis must never be altered
    clean = 'Pädagogische Grüße 🙂 São Paulo, château, naïve, MÃE, 10 €'
    assert repair_mojibake(clean) == clean


def test_decode_header_field_handles_utf8_emojis_and_cp1252():
    from email.header import Header
    from app.blueprints.email.imap_client import decode_header_field

    encoded_utf8 = str(Header('Einladung 🎉 für Pädagogik', 'utf-8'))
    assert decode_header_field(encoded_utf8) == 'Einladung 🎉 für Pädagogik'

    # Raw cp1252 encoded-word
    encoded_cp1252 = '=?windows-1252?Q?Pr=FCfung_10_=80?='
    assert decode_header_field(encoded_cp1252) == 'Prüfung 10 €'


def test_parse_imap_list_entry_with_flags_special_use_providers():
    from app.blueprints.email.imap_client import _parse_imap_list_entry_with_flags

    # Apple iCloud
    assert _parse_imap_list_entry_with_flags(b'(\\HasNoChildren \\Sent) "/" "Sent Messages"') == (
        'Sent Messages', '/', False, 'Sent'
    )
    assert _parse_imap_list_entry_with_flags(b'(\\HasNoChildren \\Trash) "/" "Deleted Messages"') == (
        'Deleted Messages', '/', False, 'Trash'
    )
    # GMX / Web.de
    assert _parse_imap_list_entry_with_flags(b'(\\HasNoChildren \\Trash) "/" "Gel&APY-scht"') == (
        'Gel&APY-scht', '/', False, 'Trash'
    )
    assert _parse_imap_list_entry_with_flags(b'(\\HasNoChildren \\Junk) "/" "Spamverdacht"') == (
        'Spamverdacht', '/', False, 'Spam'
    )
    # Microsoft / Exchange
    assert _parse_imap_list_entry_with_flags(b'(\\HasNoChildren \\Sent) "/" "Sent Items"') == (
        'Sent Items', '/', False, 'Sent'
    )
    # Infomaniak / Roundcube / Dovecot
    assert _parse_imap_list_entry_with_flags(b'(\\HasNoChildren \\Drafts) "." "INBOX.Drafts"') == (
        'INBOX.Drafts', '.', False, 'Drafts'
    )
    # Google / Gmail localized
    assert _parse_imap_list_entry_with_flags(b'(\\HasNoChildren \\All) "/" "[Gmail]/All Mail"') == (
        '[Gmail]/All Mail', '/', False, 'All Mail'
    )
    assert _parse_imap_list_entry_with_flags(b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Enviados"') == (
        '[Gmail]/Enviados', '/', False, 'Sent'
    )


def test_provider_folder_display_names_and_find_sent_folder():
    from app.blueprints.email.imap_client import find_sent_folder, is_standard_mail_folder

    assert EmailFolder.get_folder_display_name('Gel&APY-scht') == 'Papierkorb'
    assert EmailFolder.get_folder_display_name('Spamverdacht') == 'Spam'
    assert EmailFolder.get_folder_display_name('INBOX.Corbeille') == 'Papierkorb'
    assert EmailFolder.get_folder_display_name('INBOX.Brouillons') == 'Entwürfe'
    assert EmailFolder.get_folder_display_name('Sent Items') == 'Gesendet'
    assert EmailFolder.get_folder_display_name('Deleted Items') == 'Papierkorb'
    assert EmailFolder.get_folder_display_name('Junk Email') == 'Spam'
    assert is_standard_mail_folder('Spamverdacht') is True
    assert is_standard_mail_folder('Gel&APY-scht') is True

    class FakeConn:
        def list(self):
            return 'OK', [
                b'(\\HasNoChildren) "/" "INBOX"',
                b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Enviados"',
                b'(\\HasNoChildren \\Trash) "/" "[Gmail]/Papelera"',
            ]

    assert find_sent_folder(FakeConn()) == '[Gmail]/Enviados'


def test_connect_folder_for_sync_returns_false_on_connection_drop(db_ctx):
    from app.blueprints.email.folder_sync import connect_folder_for_sync

    class DroppingConn:
        def select(self, folder):
            raise OSError('socket error: EOF')

    ok, msg, state = connect_folder_for_sync('INBOX', mail_conn=DroppingConn(), mailbox=None)
    assert ok is False
    assert state is None
    assert 'EOF' in msg


def test_folder_view_renders_without_name_error(app_instance, db_ctx):
    from app.models.email import EmailPermission
    from app.models.settings import SystemSettings
    from app.utils.system_settings_cache import invalidate_system_settings_cache

    db_ctx.session.add_all([
        SystemSettings(key='module_email', value='true'),
        SystemSettings(key='global_team_enabled', value='true'),
    ])
    invalidate_system_settings_cache()

    user = User(
        first_name='Folder',
        last_name='Viewer',
        email='folderviewer@example.com',
        is_active=True,
        is_admin=True,
        has_full_access=True,
        is_email_confirmed=True,
    )
    user.set_password('Secret123!@#')
    db_ctx.session.add(user)
    db_ctx.session.flush()
    db_ctx.session.add(EmailPermission(user_id=user.id, can_read=True, can_send=True))
    db_ctx.session.add(
        EmailFolder(
            name='INBOX.Trash',
            display_name='Papierkorb',
            folder_type='standard',
            is_system=True,
            separator='.',
        )
    )
    db_ctx.session.commit()

    client = app_instance.test_client()
    login_resp = client.post(
        '/login',
        data={'email': 'folderviewer@example.com', 'password': 'Secret123!@#'},
        follow_redirects=False,
    )
    assert login_resp.status_code in (200, 302)

    resp = client.get('/email/folder/INBOX.Trash?mailbox=main')
    assert resp.status_code == 200
    invalidate_system_settings_cache()


def test_gmail_slash_folder_url_and_mobile_offcanvas_multi_mailboxes(app_instance, db_ctx):
    from app.models.email import EmailPermission, Mailbox
    from app.models.settings import SystemSettings
    from app.utils.system_settings_cache import invalidate_system_settings_cache

    db_ctx.session.add_all([
        SystemSettings(key='module_email', value='true'),
        SystemSettings(key='global_team_enabled', value='true'),
        SystemSettings(key='email_multi_enabled', value='true'),
    ])
    invalidate_system_settings_cache()

    user = User(
        first_name='Gmail',
        last_name='Tester',
        email='gmailtester@example.com',
        is_active=True,
        is_admin=True,
        has_full_access=True,
        is_email_confirmed=True,
    )
    user.set_password('Secret123!@#')
    db_ctx.session.add(user)
    db_ctx.session.flush()
    db_ctx.session.add(EmailPermission(user_id=user.id, can_read=True, can_send=True))

    mb = Mailbox(
        name='Gmail',
        display_name='Gmail',
        mailbox_type='private',
        provider='google',
        auth_type='oauth',
        imap_server='imap.gmail.com',
        imap_port=993,
        imap_username='tester@gmail.com',
        smtp_server='smtp.gmail.com',
        smtp_port=587,
        smtp_username='tester@gmail.com',
        owner_id=user.id,
        is_active=True,
    )
    db_ctx.session.add(mb)
    db_ctx.session.flush()

    db_ctx.session.add_all([
        EmailFolder(
            name='INBOX',
            display_name='Posteingang',
            folder_type='standard',
            is_system=True,
            separator='/',
            mailbox_id=mb.id,
        ),
        EmailFolder(
            name='[Gmail]/Papierkorb',
            display_name='Papierkorb',
            folder_type='standard',
            is_system=True,
            separator='/',
            mailbox_id=mb.id,
        ),
    ])
    db_ctx.session.commit()

    client = app_instance.test_client()
    login_resp = client.post(
        '/login',
        data={'email': 'gmailtester@example.com', 'password': 'Secret123!@#'},
        follow_redirects=False,
    )
    assert login_resp.status_code in (200, 302)

    # Both decoded slash and percent-encoded %2F must route to folder_view (not 404)
    resp_decoded = client.get(f'/email/folder/[Gmail]/Papierkorb?mailbox={mb.id}')
    assert resp_decoded.status_code == 200
    resp_encoded = client.get(f'/email/folder/%5BGmail%5D%2FPapierkorb?mailbox={mb.id}')
    assert resp_encoded.status_code == 200

    # Mobile offcanvas must include both Hauptpostfach and private Gmail mailbox
    html = resp_decoded.get_data(as_text=True)
    offcanvas_start = html.find('id="mobileFolderMenu"')
    offcanvas_end = html.find('class="email-layout-desktop', offcanvas_start)
    assert offcanvas_start != -1 and offcanvas_end != -1
    mobile_menu_html = html[offcanvas_start:offcanvas_end]
    assert f'mailbox={mb.id}' in mobile_menu_html
    assert 'mailbox=main' in mobile_menu_html
    assert 'Gmail' in mobile_menu_html

    invalidate_system_settings_cache()


def test_gmail_sync_does_not_steal_inbox_emails_to_virtual_or_label_folders(db_ctx):
    from app.blueprints.email.folder_sync import sync_emails_from_folder
    from app.models.email import Mailbox

    user = User(
        first_name='Sync',
        last_name='Gmail',
        email='syncgmail@example.com',
        is_active=True,
        is_email_confirmed=True,
    )
    user.set_password('Secret123!@#')
    db_ctx.session.add(user)
    db_ctx.session.flush()

    mb = Mailbox(
        name='Gmail',
        display_name='Gmail',
        mailbox_type='private',
        provider='google',
        auth_type='oauth',
        imap_server='imap.gmail.com',
        imap_port=993,
        imap_username='sync@gmail.com',
        smtp_server='smtp.gmail.com',
        smtp_port=587,
        smtp_username='sync@gmail.com',
        owner_id=user.id,
        is_active=True,
    )
    db_ctx.session.add(mb)
    db_ctx.session.flush()

    raw_inbox = (
        b'From: sender@example.com\r\n'
        b'To: sync@gmail.com\r\n'
        b'Subject: Inbox Mail\r\n'
        b'Message-ID: <gmail-inbox-1@example.com>\r\n'
        b'Date: Sun, 29 Nov 2026 20:00:00 +0100\r\n\r\nBody'
    )

    class FakeGmailConn:
        def __init__(self):
            self.current_folder = None

        def select(self, folder):
            self.current_folder = folder.strip('"')
            return ('OK', [b'1'])

        def search(self, charset, criterion):
            return ('OK', [b'1'])

        def fetch(self, seq, parts):
            uid = '10' if self.current_folder == 'INBOX' else '200'
            if parts == '(UID FLAGS)':
                return ('OK', [f'1 (FLAGS () UID {uid})'.encode()])
            if parts == '(BODY.PEEK[])':
                return ('OK', [(b'1 (BODY[] {100}', raw_inbox), b')'])
            if parts == '(FLAGS)':
                return ('OK', [b'1 (FLAGS ())'])
            return ('NO', [])

        def close(self):
            pass

        def logout(self):
            pass

    conn = FakeGmailConn()
    with (
        patch('app.blueprints.email.folder_sync.connect_imap', return_value=conn),
        patch('app.utils.email_counts.emit_email_unread_update'),
    ):
        ok, _ = sync_emails_from_folder('INBOX', mail_conn=conn, mailbox=mb)
        assert ok is True
        ok, _ = sync_emails_from_folder('[Gmail]/Important', mail_conn=conn, mailbox=mb)
        assert ok is True
        ok, _ = sync_emails_from_folder('[Gmail]/All Mail', mail_conn=conn, mailbox=mb)
        assert ok is True
        ok, _ = sync_emails_from_folder('Games', mail_conn=conn, mailbox=mb)
        assert ok is True

    msg = EmailMessage.query.filter_by(message_id='<gmail-inbox-1@example.com>', mailbox_id=mb.id).first()
    assert msg is not None
    assert msg.folder == 'INBOX'
