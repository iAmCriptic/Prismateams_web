"""Tests for Rspamd spam filtering, per-mailbox toggles, Picture-in-Picture portal, and Spam/Not-Spam UI."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app import db
from app.models.email import EmailFolder, EmailMessage, EmailPermission, Mailbox, MailboxMembership
from app.models.settings import SystemSettings
from app.models.user import User
from app.utils.rspamd import (
    check_email_with_rspamd,
    get_rspamd_config,
    is_rspamd_enabled_for_mailbox,
)
from app.utils.system_settings_cache import invalidate_system_settings_cache


def _create_user(username='rspamduser', email='rspamd@example.org', is_admin=False):
    user = User(
        email=email,
        first_name=username,
        last_name='User',
        is_active=True,
        is_email_confirmed=True,
        is_admin=is_admin,
        has_full_access=True,
    )
    user.set_password('Secret123!')
    db.session.add(user)
    db.session.commit()
    return user


def _login(client, user):
    res = client.post(
        '/login',
        data={'email': user.email, 'password': 'Secret123!'},
        follow_redirects=True,
    )
    assert res.status_code == 200


def _enable_email_module():
    row = SystemSettings.query.filter_by(key='module_email').first()
    if row:
        row.value = 'True'
    else:
        db.session.add(SystemSettings(key='module_email', value='True'))
    db.session.commit()
    invalidate_system_settings_cache()


def test_rspamd_admin_settings_pip_modal_and_connection_test(app, client):
    admin = _create_user(username='radmin', email='radmin@example.org', is_admin=True)
    _enable_email_module()
    _login(client, admin)

    res = client.post(
        '/settings/admin/email-settings',
        data={
            'storage_days': '0',
            'sync_interval': '30',
            'save_rspamd': '1',
            'rspamd_enabled': 'on',
            'rspamd_main_mailbox_enabled': 'on',
            'rspamd_auto_move': 'on',
            'rspamd_url': 'http://rspamd:11334',
            'rspamd_web_url': '/rspamd/',
            'rspamd_password': 'super_rspamd_secret',
            'rspamd_spam_threshold': '5.5',
        },
        follow_redirects=True,
    )
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert 'rspamdPipModal' in html
    assert 'btnOpenRspamdPip' in html
    assert 'super_rspamd_secret' not in html

    cfg = get_rspamd_config(include_secrets=True)
    assert cfg['enabled'] is True
    assert cfg['url'] == 'http://rspamd:11334'
    assert cfg['web_url'] == '/rspamd/'
    assert cfg['password'] == 'super_rspamd_secret'
    assert cfg['threshold'] == 5.5
    assert cfg['main_mailbox_enabled'] is True
    assert is_rspamd_enabled_for_mailbox(None) is True

    fake_resp = MagicMock(status_code=200, text='pong\r\n')
    with patch('app.utils.rspamd.requests.get', return_value=fake_resp) as mock_get:
        test_res = client.post('/settings/admin/email-module/test-rspamd', json={})
    assert test_res.status_code == 200
    assert test_res.get_json()['success'] is True
    mock_get.assert_called_once()

    # Autodiscover probes common endpoints and returns first reachable one
    def _fake_probe(url, **kwargs):
        if url.startswith('http://127.0.0.1:11334'):
            return MagicMock(status_code=200, text='pong\r\n')
        raise ConnectionError('refused')

    with patch('app.utils.rspamd.requests.get', side_effect=_fake_probe):
        auto_res = client.post('/settings/admin/email-module/autodiscover-rspamd', json={})
    assert auto_res.status_code == 200
    auto_data = auto_res.get_json()
    assert auto_data['success'] is True
    assert auto_data['url'] == 'http://127.0.0.1:11334'
    assert auto_data['web_url'] == '/rspamd/'


def test_rspamd_per_mailbox_toggle_and_checkv2_fail_open(app):
    admin = _create_user(username='mbadmin', email='mbadmin@example.org', is_admin=True)
    _enable_email_module()

    mb_on = Mailbox(
        name='team_on',
        display_name='Team On',
        mailbox_type='team',
        rspamd_enabled=True,
        is_active=True,
    )
    mb_off = Mailbox(
        name='team_off',
        display_name='Team Off',
        mailbox_type='team',
        rspamd_enabled=False,
        is_active=True,
    )
    db.session.add_all([mb_on, mb_off])
    db.session.add(SystemSettings(key='rspamd_enabled', value='True'))
    db.session.add(SystemSettings(key='rspamd_url', value='http://rspamd:11334'))
    db.session.commit()

    assert is_rspamd_enabled_for_mailbox(mb_on) is True
    assert is_rspamd_enabled_for_mailbox(mb_off) is False

    msg = EmailMessage(
        subject='Win $$$ Now',
        sender='spammer@bad.example',
        recipients='team@example.org',
        body_text='Buy cheap meds now',
        folder='INBOX',
        mailbox_id=mb_on.id,
        received_at=datetime.utcnow(),
    )

    fake_rspamd_resp = MagicMock(status_code=200, content=b'{"score":8.5,"required_score":6.0,"action":"add header"}')
    fake_rspamd_resp.json.return_value = {'score': 8.5, 'required_score': 6.0, 'action': 'add header'}
    with patch('app.utils.rspamd.requests.post', return_value=fake_rspamd_resp):
        res = check_email_with_rspamd(msg)
    assert res['ok'] is True
    assert res['is_spam'] is True
    assert res['score'] == 8.5

    # Fail-open if Rspamd is unreachable
    with patch('app.utils.rspamd.requests.post', side_effect=ConnectionError('unreachable')):
        res_down = check_email_with_rspamd(msg)
    assert res_down['ok'] is False
    assert res_down['is_spam'] is False


def test_mark_as_spam_and_not_spam_routes_learn_and_move(app, client):
    user = _create_user(username='spamtoggle', email='spamtoggle@example.org')
    _enable_email_module()
    db.session.add(EmailPermission(user_id=user.id, can_read=True, can_send=True))
    db.session.add(SystemSettings(key='rspamd_enabled', value='True'))
    db.session.add(SystemSettings(key='rspamd_main_mailbox_enabled', value='True'))
    db.session.add(SystemSettings(key='rspamd_url', value='http://rspamd:11334'))

    for name, disp in (('INBOX', 'Posteingang'), ('Spam', 'Spam')):
        db.session.add(EmailFolder(name=name, display_name=disp, folder_type='standard', is_system=True))

    msg = EmailMessage(
        subject='Suspicious Invoice',
        sender='billing@unknown.example',
        recipients='spamtoggle@example.org',
        body_text='Please pay immediately',
        folder='INBOX',
        received_at=datetime.utcnow(),
    )
    db.session.add(msg)
    db.session.commit()

    _login(client, user)

    # View page renders Mark as Spam button when in INBOX
    view_res = client.get(f'/email/view/{msg.id}')
    assert view_res.status_code == 200
    assert 'mark_email_spam' in view_res.get_data(as_text=True) or '/email/spam/' in view_res.get_data(as_text=True)

    with patch('app.utils.rspamd.requests.post', return_value=SimpleNamespace(status_code=200)) as mock_learn:
        spam_res = client.post(
            f'/email/spam/{msg.id}',
            headers={'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json'},
            json={},
        )
    assert spam_res.status_code == 200
    assert spam_res.get_json()['success'] is True
    assert spam_res.get_json()['folder'] == 'Spam'
    assert db.session.get(EmailMessage, msg.id).folder == 'Spam'
    assert '/learnspam' in mock_learn.call_args.args[0]

    # View page now renders Not Spam button when in Spam
    view_spam = client.get(f'/email/view/{msg.id}')
    assert view_spam.status_code == 200
    assert '/email/not-spam/' in view_spam.get_data(as_text=True)

    with patch('app.utils.rspamd.requests.post', return_value=SimpleNamespace(status_code=200)) as mock_ham:
        ham_res = client.post(
            f'/email/not-spam/{msg.id}',
            headers={'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json'},
            json={},
        )
    assert ham_res.status_code == 200
    assert ham_res.get_json()['success'] is True
    assert ham_res.get_json()['folder'] == 'INBOX'
    assert db.session.get(EmailMessage, msg.id).folder == 'INBOX'
    assert '/learnham' in mock_ham.call_args.args[0]


def test_rspamd_fallback_proxy_requires_admin_and_forwards_ui(app, client):
    user = _create_user('plain_rspamd@example.com', 'plain_rspamd@example.org', is_admin=False)
    admin = _create_user('admin_rspamd_proxy@example.com', 'admin_rspamd_proxy@example.org', is_admin=True)
    db.session.add(SystemSettings(key='rspamd_url', value='http://127.0.0.1:11334'))
    db.session.commit()

    _login(client, user)
    assert client.get('/rspamd/').status_code == 403

    client.post('/logout', follow_redirects=True)
    _login(client, admin)
    fake_upstream = SimpleNamespace(
        status_code=200,
        content=b'<html><title>Rspamd</title></html>',
        headers={'Content-Type': 'text/html', 'X-Frame-Options': 'DENY'},
    )
    with patch('requests.request', return_value=fake_upstream) as mock_req:
        resp = client.get('/rspamd/')
    assert resp.status_code == 200
    assert b'Rspamd' in resp.data
    assert resp.headers.get('X-Frame-Options') != 'DENY'
    assert mock_req.call_args.kwargs['url'] == 'http://127.0.0.1:11334/'


def test_sync_and_backfill_scan_all_inbox_emails_with_rspamd(app):
    from app.blueprints.email.folder_sync import FolderFetch, upsert_folder_emails
    from app.utils.email_sync_index import FolderSyncIndex
    from app.utils.rspamd import scan_unscanned_emails_for_mailbox

    _enable_email_module()
    db.session.add_all([
        SystemSettings(key='rspamd_enabled', value='True'),
        SystemSettings(key='rspamd_main_mailbox_enabled', value='True'),
        SystemSettings(key='rspamd_auto_move', value='True'),
        SystemSettings(key='rspamd_url', value='http://127.0.0.1:11334'),
        EmailFolder(name='INBOX', display_name='Posteingang', folder_type='standard', is_system=True),
        EmailFolder(name='Spam', display_name='Spam', folder_type='standard', is_system=True),
    ])

    mb_on = Mailbox(name='mb_on', display_name='MB On', mailbox_type='team', rspamd_enabled=True, is_active=True)
    mb_off = Mailbox(name='mb_off', display_name='MB Off', mailbox_type='team', rspamd_enabled=False, is_active=True)
    db.session.add_all([mb_on, mb_off])
    db.session.flush()

    # is_rspamd_enabled_for_mailbox supports None, Mailbox instance, and int mailbox_id
    assert is_rspamd_enabled_for_mailbox(None) is True
    assert is_rspamd_enabled_for_mailbox(mb_on.id) is True
    assert is_rspamd_enabled_for_mailbox(mb_off.id) is False

    # Existing unscanned email in main mailbox INBOX
    existing_ham = EmailMessage(
        message_id='<existing-ham@example.org>',
        subject='Existing Ham',
        sender='friend@example.org',
        recipients='me@example.org',
        body_text='Hello there',
        folder='INBOX',
        mailbox_id=None,
        rspamd_scanned=False,
        received_at=datetime.utcnow(),
    )
    db.session.add(existing_ham)
    db.session.commit()

    # 1. New email synced via upsert_folder_emails (main mailbox, mailbox_id=None)
    raw_spam = (
        b'From: spammer@bad.example\r\n'
        b'To: me@example.org\r\n'
        b'Subject: Free Prize\r\n'
        b'Message-ID: <new-spam@bad.example>\r\n'
        b'\r\n'
        b'Click here to claim!'
    )

    class FakeConn:
        def uid(self, cmd, seq, *args):
            return 'OK', [(b'1 (UID 101)',)]

        def fetch(self, seq, what):
            if 'FLAGS' in what:
                return 'OK', [b'1 (FLAGS ())']
            return 'OK', [(b'1 (BODY[] {100})', raw_spam)]

    fetched = FolderFetch(
        all_seq_numbers=[b'1'],
        seq_to_uid={'1': '101'},
        highest_uid=101,
        emails_to_process=[b'1'],
        sync_index=FolderSyncIndex('INBOX', None),
        seq_to_seen={b'1': False},
    )
    stats = {
        'new_emails': 0,
        'updated_emails': 0,
        'moved_emails': 0,
        'deleted_emails': 0,
        'skipped_emails': 0,
        'errors': 0,
        'new_unread_inbox_ids': [],
    }

    spam_resp = MagicMock(status_code=200, content=b'{"score":9.2,"required_score":6.0,"action":"add header"}')
    spam_resp.json.return_value = {'score': 9.2, 'required_score': 6.0, 'action': 'add header'}

    with patch('app.utils.rspamd.requests.post', return_value=spam_resp) as mock_post, \
         patch('app.blueprints.email.imap_client.imap_move_message', return_value={'success': True}):
        upsert_folder_emails(FakeConn(), 'INBOX', None, fetched, stats)

    synced_spam = EmailMessage.query.filter_by(message_id='<new-spam@bad.example>').first()
    assert synced_spam is not None
    assert synced_spam.rspamd_scanned is True
    assert synced_spam.folder == 'Spam'
    assert stats['moved_emails'] == 1
    assert mock_post.call_args.kwargs['data'] == raw_spam

    # 2. Backfill scan scans existing unscanned email in main mailbox INBOX
    ham_resp = MagicMock(status_code=200, content=b'{"score":0.1,"required_score":6.0,"action":"no action"}')
    ham_resp.json.return_value = {'score': 0.1, 'required_score': 6.0, 'action': 'no action'}

    with patch('app.utils.rspamd.requests.post', return_value=ham_resp):
        res_backfill = scan_unscanned_emails_for_mailbox(mailbox_id=None, folder_name='INBOX')
        res_second = scan_unscanned_emails_for_mailbox(mailbox_id=None, folder_name='INBOX')

    assert res_backfill == {'scanned': 1, 'spam': 0, 'moved': 0}
    assert res_second == {'scanned': 0, 'spam': 0, 'moved': 0}
    assert db.session.get(EmailMessage, existing_ham.id).rspamd_scanned is True
