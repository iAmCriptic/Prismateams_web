"""Regression tests for upload_scanner integration in email compose, draft, and IMAP sync."""

import io
import os
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from unittest.mock import MagicMock, patch

os.environ['PRISMATEAMS_SKIP_BACKGROUND_JOBS'] = '1'
os.environ['PRISMATEAMS_SKIP_SCHEMA_INIT'] = '1'
os.environ['PRISMATEAMS_RUNNING_MIGRATIONS'] = '1'
os.environ['FLASK_ENV'] = 'testing'

import pytest

from app import create_app, db
from app.models.email import EmailAttachment, EmailMessage, EmailPermission
from app.models.settings import SystemSettings
from app.models.user import User
from app.utils.upload_scanner import EICAR_SIGNATURE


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
def client_ctx(app_instance):
    with app_instance.app_context():
        db.create_all()
        db.session.add_all([
            SystemSettings(key='module_email', value='true'),
            SystemSettings(key='global_private_enabled', value='false'),
            SystemSettings(key='global_team_enabled', value='false'),
        ])
        from app.utils.system_settings_cache import invalidate_system_settings_cache
        invalidate_system_settings_cache()

        user = User(
            email='sender@example.com',
            first_name='Max',
            last_name='Sender',
            has_full_access=True,
            is_active=True,
            is_admin=True,
            is_email_confirmed=True,
        )
        user.set_password('Secret123!@#')
        db.session.add(user)
        db.session.flush()
        db.session.add(EmailPermission(user_id=user.id, can_read=True, can_send=True))
        db.session.commit()

        client = app_instance.test_client()
        login_res = client.post(
            '/login',
            data={'email': 'sender@example.com', 'password': 'Secret123!@#'},
            follow_redirects=False,
        )
        assert login_res.status_code in (200, 302)

        yield client, app_instance, user

        db.session.remove()
        db.drop_all()


def test_compose_blocks_eicar_attachment(client_ctx):
    client, _app, _user = client_ctx
    with patch('app.blueprints.email.compose.send_email_with_lock') as mock_send:
        res = client.post(
            '/email/compose',
            data={
                'to': 'recipient@example.com',
                'subject': 'Test Mail',
                'body': '<p>Hallo</p>',
                'attachments': (io.BytesIO(EICAR_SIGNATURE), 'eicar.txt'),
            },
            headers={'X-Requested-With': 'XMLHttpRequest'},
            content_type='multipart/form-data',
        )
    assert res.status_code == 400
    payload = res.get_json()
    assert payload['success'] is False
    assert payload['threat'] == 'EICAR-Test-Signature'
    mock_send.assert_not_called()


def test_save_draft_blocks_eicar_attachment(client_ctx):
    client, _app, _user = client_ctx
    res = client.post(
        '/email/save_draft',
        data={
            'to': 'recipient@example.com',
            'subject': 'Draft Mail',
            'body': '<p>Entwurf</p>',
            'attachments': (io.BytesIO(EICAR_SIGNATURE), 'eicar.txt'),
        },
        content_type='multipart/form-data',
    )
    assert res.status_code == 400
    payload = res.get_json()
    assert payload['success'] is False
    assert payload['threat'] == 'EICAR-Test-Signature'
    assert EmailMessage.query.filter_by(folder='Drafts').count() == 0
    assert EmailAttachment.query.count() == 0


def _build_raw_email(message_id: str, attachments: list[tuple[str, bytes]]) -> bytes:
    msg = MIMEMultipart()
    msg['From'] = 'attacker@example.com'
    msg['To'] = 'victim@example.com'
    msg['Subject'] = 'Incoming Scan Test'
    msg['Message-ID'] = message_id
    msg.attach(MIMEText('Body text', 'plain', 'utf-8'))
    for fname, data in attachments:
        part = MIMEApplication(data, Name=fname)
        part['Content-Disposition'] = f'attachment; filename="{fname}"'
        msg.attach(part)
    return msg.as_bytes()


def test_incoming_imap_sync_blocks_eicar_and_keeps_clean_attachment(client_ctx):
    _client, _app, _user = client_ctx
    from app.blueprints.email.folder_sync import FolderFetch, _empty_stats, upsert_folder_emails

    raw_mixed = _build_raw_email(
        '<scan-mixed@example.com>',
        [('evil.txt', EICAR_SIGNATURE), ('clean.txt', b'Harmloser Inhalt')],
    )
    raw_only_evil = _build_raw_email(
        '<scan-only-evil@example.com>',
        [('evil_only.txt', EICAR_SIGNATURE)],
    )

    def _fake_fetch(seq, query):
        seq_key = seq.decode() if isinstance(seq, bytes) else str(seq)
        if 'FLAGS' in query:
            return ('OK', [b'1 (FLAGS ())'])
        raw = raw_mixed if seq_key == '1' else raw_only_evil
        return ('OK', [(f'{seq_key} (RFC822 {{100}})'.encode(), raw)])

    mock_conn = MagicMock()
    mock_conn.fetch.side_effect = _fake_fetch

    sync_index = MagicMock()
    sync_index.get_by_uid.return_value = None
    sync_index.get_by_mid.return_value = None

    fetched = FolderFetch(
        all_seq_numbers=[b'1', b'2'],
        seq_to_uid={'1': '101', '2': '102'},
        highest_uid=100,
        emails_to_process=[b'1', b'2'],
        sync_index=sync_index,
        seq_to_seen={'1': False, '2': False},
    )
    stats = _empty_stats()
    upsert_folder_emails(mock_conn, 'INBOX', None, fetched, stats)

    mixed_msg = EmailMessage.query.filter_by(imap_uid='101', folder='INBOX').first()
    assert mixed_msg is not None
    assert mixed_msg.has_attachments is True
    assert [(a.filename, a.is_blocked_malware) for a in mixed_msg.attachments] == [
        ('evil.txt', True),
        ('clean.txt', False),
    ]
    blocked_att = next(a for a in mixed_msg.attachments if a.is_blocked_malware)
    assert blocked_att.content is None
    assert blocked_att.file_path is None

    only_evil_msg = EmailMessage.query.filter_by(imap_uid='102', folder='INBOX').first()
    assert only_evil_msg is not None
    assert only_evil_msg.has_attachments is True
    assert len(only_evil_msg.attachments) == 1
    assert only_evil_msg.attachments[0].is_blocked_malware is True
    assert only_evil_msg.attachments[0].content is None

    view_res = _client.get(f'/email/view/{only_evil_msg.id}')
    assert view_res.status_code == 200
    html = view_res.get_data(as_text=True)
    assert 'Virenverdacht' in html
    assert f'/email/attachment/{only_evil_msg.attachments[0].id}' not in html

    dl_res = _client.get(f'/email/attachment/{only_evil_msg.attachments[0].id}', follow_redirects=False)
    assert dl_res.status_code == 302
