"""Security regression tests for email IDOR and multi-mailbox isolation."""

import os

os.environ['PRISMATEAMS_SKIP_BACKGROUND_JOBS'] = '1'
os.environ['PRISMATEAMS_SKIP_SCHEMA_INIT'] = '1'
os.environ['PRISMATEAMS_RUNNING_MIGRATIONS'] = '1'
os.environ['FLASK_ENV'] = 'testing'

from unittest.mock import patch

import pytest

from app import create_app, db
from app.models.email import EmailAttachment, EmailFolder, EmailMessage, EmailPermission, Mailbox
from app.models.settings import SystemSettings
from app.models.user import User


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
        # Enable email module + multi-mailbox private mode
        db.session.add_all([
            SystemSettings(key='module_email', value='true'),
            SystemSettings(key='global_private_enabled', value='true'),
            SystemSettings(key='global_team_enabled', value='false'),
        ])
        from app.utils.system_settings_cache import invalidate_system_settings_cache
        invalidate_system_settings_cache()

        victim = User(
            email='victim@example.com',
            first_name='Victim',
            last_name='User',
            is_active=True,
            is_email_confirmed=True,
        )
        victim.set_password('Secret123!@#')
        attacker = User(
            email='attacker@example.com',
            first_name='Attacker',
            last_name='User',
            has_full_access=True,
            is_active=True,
            is_email_confirmed=True,
        )
        attacker.set_password('Secret123!@#')
        db.session.add_all([victim, attacker])
        db.session.flush()

        db.session.add_all([
            EmailPermission(user_id=victim.id, can_read=True, can_send=True),
            EmailPermission(user_id=attacker.id, can_read=True, can_send=True),
        ])

        victim_mb = Mailbox(
            name='Victim Private',
            display_name='Victim Private',
            mailbox_type='private',
            owner_id=victim.id,
            is_active=True,
        )
        db.session.add(victim_mb)
        db.session.flush()

        secret_msg = EmailMessage(
            subject='TOP SECRET SALARY',
            sender='hr@example.com',
            recipients='victim@example.com',
            body_text='Confidential salary info',
            body_html='<p>Confidential salary info</p>',
            folder='INBOX',
            mailbox_id=victim_mb.id,
            has_attachments=True,
        )
        db.session.add(secret_msg)
        db.session.flush()

        secret_att = EmailAttachment(
            email_id=secret_msg.id,
            filename='salary.pdf',
            content_type='application/pdf',
            size=11,
            content=b'secret-data',
            is_inline=False,
            is_large_file=False,
        )
        db.session.add(secret_att)
        db.session.commit()

        client = app_instance.test_client()
        login_resp = client.post(
            '/login',
            data={'email': 'attacker@example.com', 'password': 'Secret123!@#'},
            follow_redirects=False,
        )
        assert login_resp.status_code in (200, 302)

        yield {
            'client': client,
            'victim_mb_id': victim_mb.id,
            'secret_msg_id': secret_msg.id,
            'secret_att_id': secret_att.id,
        }

        invalidate_system_settings_cache()
        db.session.remove()
        db.drop_all()


def test_reply_reply_all_forward_block_idor(client_ctx):
    client = client_ctx['client']
    msg_id = client_ctx['secret_msg_id']
    for path in (f'/email/reply/{msg_id}', f'/email/reply-all/{msg_id}', f'/email/forward/{msg_id}'):
        resp = client.get(path, follow_redirects=False)
        assert resp.status_code == 302
        assert '/email/' in resp.location
        body = resp.get_data(as_text=True)
        assert 'TOP SECRET SALARY' not in body
        assert 'Confidential salary info' not in body


def test_compose_and_preview_block_idor_quote_and_attachments(client_ctx):
    client = client_ctx['client']
    msg_id = client_ctx['secret_msg_id']
    att_id = client_ctx['secret_att_id']

    # Preview with unauthorized reply_to_email_id / forward_from_email_id
    for key in ('reply_to_email_id', 'forward_from_email_id'):
        resp = client.post(
            '/email/preview/custom',
            json={'subject': 'Test', 'body': '<p>Hello</p>', key: msg_id},
        )
        assert resp.status_code == 403

    # Compose POST with unauthorized reply_to_email_id / forward_from_email_id
    for key in ('reply_to_email_id', 'forward_from_email_id'):
        resp = client.post(
            '/email/compose',
            data={'to': 'attacker@example.com', 'subject': 'Exfil', 'body': '<p>Hi</p>', key: str(msg_id)},
            headers={'Accept': 'application/json'},
        )
        assert resp.status_code == 403

    # Compose POST with unauthorized forward_attachment_ids / original_attachment_ids
    sent_messages = []
    with patch('app.blueprints.email.compose.send_email_with_lock', side_effect=lambda m: sent_messages.append(m)):
        with patch('app.blueprints.email.compose.save_email_to_imap_sent', return_value=(True, 'Sent')):
            with patch('app.blueprints.email.compose._resolve_request_mailbox', return_value=(None, None)):
                with patch('config.get_formatted_sender', return_value='portal@example.com'):
                    resp = client.post(
                        '/email/compose',
                        data={
                            'to': 'attacker@example.com',
                            'subject': 'Attach Exfil',
                            'body': '<p>Hi</p>',
                            'forward_attachment_ids': str(att_id),
                            'original_attachment_ids': str(att_id),
                        },
                        headers={'Accept': 'application/json'},
                    )
    assert resp.status_code == 200
    assert len(sent_messages) == 1
    assert all(a.filename != 'salary.pdf' for a in sent_messages[0].attachments)


def test_unauthorized_explicit_mailbox_rejected(client_ctx):
    client = client_ctx['client']
    victim_mb_id = client_ctx['victim_mb_id']

    resp = client.post(
        '/email/compose',
        data={
            'to': 'someone@example.com',
            'subject': 'Spoof',
            'body': '<p>Hi</p>',
            'mailbox_id': str(victim_mb_id),
        },
        headers={'Accept': 'application/json'},
    )
    assert resp.status_code == 403

    resp_draft = client.post(
        '/email/save_draft',
        json={'subject': 'Draft', 'body': '<p>Hi</p>', 'mailbox_id': victim_mb_id},
    )
    assert resp_draft.status_code == 403

    resp_folder = client.post(
        '/email/folders',
        json={'name': 'Hack', 'mailbox_id': victim_mb_id},
    )
    assert resp_folder.status_code == 403

    resp_del_folder = client.post(
        '/email/folders/delete',
        json={'name': 'Custom', 'mailbox_id': victim_mb_id},
    )
    assert resp_del_folder.status_code == 403


def test_multi_mailbox_disabled_still_blocks_mailbox_messages(client_ctx):
    client = client_ctx['client']
    msg_id = client_ctx['secret_msg_id']
    att_id = client_ctx['secret_att_id']

    # Disable multi-mailbox mode
    SystemSettings.query.filter_by(key='global_private_enabled').update({'value': 'false'})
    db.session.commit()
    from app.utils.system_settings_cache import invalidate_system_settings_cache
    invalidate_system_settings_cache()

    resp = client.get(f'/email/view/{msg_id}', follow_redirects=False)
    assert resp.status_code == 302
    assert 'TOP SECRET SALARY' not in resp.get_data(as_text=True)

    resp_att = client.get(f'/email/attachment/{att_id}', follow_redirects=False)
    assert resp_att.status_code == 302


def test_oauth_popup_error_html_escapes_xss():
    from app.utils.mailbox_oauth import mailbox_oauth_popup_error_html

    html, status = mailbox_oauth_popup_error_html('<img src=x onerror=alert(1)>')
    assert status == 400
    assert '<img src=x onerror=alert(1)>' not in html
    assert '&lt;img src=x onerror=alert(1)&gt;' in html
    assert 'window.location.origin' in html
    assert ',"*"' not in html


def test_ssrf_guard_blocks_internal_hosts(client_ctx):
    from app.utils.mailbox_autodiscover import is_safe_public_mail_host

    for bad in ('127.0.0.1', '169.254.169.254', '10.0.0.5', 'localhost', 'imap.internal', 'mail.local'):
        assert is_safe_public_mail_host(bad) is False

    client = client_ctx['client']
    resp_smtp = client.post(
        '/settings/mailboxes/test-smtp',
        json={'smtp_server': '127.0.0.1', 'smtp_port': 25, 'smtp_username': 'u', 'smtp_password': 'p'},
    )
    assert resp_smtp.status_code == 400

    resp_imap = client.post(
        '/settings/mailboxes/test-imap',
        json={'imap_server': '169.254.169.254', 'imap_port': 993, 'imap_username': 'u', 'imap_password': 'p'},
    )
    assert resp_imap.status_code == 400


def test_mailbox_encryption_fail_closed_in_production(app_instance, monkeypatch):
    from app.utils.multi_mailboxes import _encryption_key

    monkeypatch.setenv('FLASK_ENV', 'production')
    monkeypatch.delenv('MAILBOX_ENCRYPTION_KEY', raising=False)
    with app_instance.app_context():
        old_testing = app_instance.config.get('TESTING')
        old_key = app_instance.config.get('MAILBOX_ENCRYPTION_KEY')
        app_instance.config['TESTING'] = False
        app_instance.config['MAILBOX_ENCRYPTION_KEY'] = ''
        try:
            with pytest.raises(RuntimeError, match='MAILBOX_ENCRYPTION_KEY'):
                _encryption_key()
        finally:
            app_instance.config['TESTING'] = old_testing
            app_instance.config['MAILBOX_ENCRYPTION_KEY'] = old_key


def test_imap_starttls_does_not_fallback_to_plaintext(app_instance):
    from unittest.mock import MagicMock
    from app.blueprints.email.imap_client import _open_imap_connection

    fake_conn = MagicMock()
    fake_conn.starttls.side_effect = RuntimeError('STARTTLS stripped')
    with app_instance.app_context():
        with patch(
            'app.utils.multi_mailboxes.get_mailbox_imap_config',
            return_value={
                'server': 'imap.ionos.de',
                'port': 143,
                'use_ssl': False,
                'user': 'user@firma.de',
                'password': 'S3cureP@ss!',
                'auth_type': 'password',
            },
        ):
            with patch('imaplib.IMAP4', return_value=fake_conn):
                with pytest.raises(RuntimeError, match='STARTTLS stripped'):
                    _open_imap_connection()
                fake_conn.login.assert_not_called()


def test_oauth_pkce_challenge_and_verifier(app_instance):
    from unittest.mock import MagicMock
    from urllib.parse import parse_qs, urlparse
    from flask import session
    from app.utils.mailbox_oauth import build_oauth_authorize_url, handle_oauth_callback

    with app_instance.test_request_context('/'):
        with patch(
            'app.utils.mailbox_oauth.get_google_credentials',
            return_value={'client_id': 'cid', 'client_secret': 'csec'},
        ):
            with patch(
                'app.utils.mailbox_oauth.google_oauth_redirect_uri',
                return_value='https://portal.example.com/google/callback',
            ):
                url = build_oauth_authorize_url('google', popup=True)
                qs = parse_qs(urlparse(url).query)
                assert 'code_challenge' in qs
                assert qs['code_challenge_method'] == ['S256']
                state = qs['state'][0]
                assert session.get('mailbox_oauth_code_verifier')

                token_resp = MagicMock()
                token_resp.json.return_value = {'access_token': 'at', 'expires_in': 3600}
                ui_resp = MagicMock(ok=True)
                ui_resp.json.return_value = {'email': 'u@gmail.com'}
                with patch('app.utils.mailbox_oauth.requests.post', return_value=token_resp) as post_mock:
                    with patch('app.utils.mailbox_oauth.requests.get', return_value=ui_resp):
                        handle_oauth_callback('google', 'auth-code', state)
                assert 'code_verifier' in post_mock.call_args.kwargs['data']


def test_html_sanitizer_strips_base_and_data_links():
    from app.blueprints.email.html_render import sanitize_email_iframe_html, sanitize_email_inline_html

    iframe_clean = sanitize_email_iframe_html('<base href="https://evil.com/"><a href="/x">x</a>')
    assert '<base' not in iframe_clean.lower()

    inline_clean = sanitize_email_inline_html(
        '<div id="emailAiTrustBtn" class="btn modal ql-align-center email-body-wrapper">'
        '<a href=" &#10;data:text/html,<script>alert(1)</script>">click</a>'
        '<img src="data:image/svg+xml;base64,PHN2Zz4=">'
        '<img src="/email/delete/1">'
        '<img src="http://insecure.example.com/a.png">'
        '<img src="https://127.0.0.1/b.png">'
        '<img src="data:image/png;base64,iVBORw0KGgo=">'
        '<img src="https://cdn.example.com/ok.png">'
        '</div>'
    )
    lower = inline_clean.lower()
    assert 'data:text/html' not in lower
    assert 'data:image/svg+xml' not in lower
    assert '/email/delete/1' not in lower
    assert 'insecure.example.com' not in lower
    assert '127.0.0.1' not in lower
    assert 'id="emailaitrustbtn"' not in lower
    assert 'btn' not in lower
    assert 'modal' not in lower
    assert 'ql-align-center' in inline_clean
    assert 'email-body-wrapper' in inline_clean
    assert 'data:image/png;base64,iVBORw0KGgo=' in inline_clean
    assert 'https://cdn.example.com/ok.png' in inline_clean


def test_mailbox_logo_requires_access(client_ctx):
    from app.models.email import Mailbox

    client = client_ctx['client']
    mb = Mailbox.query.get(client_ctx['victim_mb_id'])
    mb.logo_filename = 'victim_logo.png'
    db.session.commit()

    resp = client.get('/settings/mailbox-logo/victim_logo.png')
    assert resp.status_code == 403


def test_company_mailbox_does_not_overwrite_personal_mailbox(app_instance):
    from app.models.email import Mailbox
    from app.models.user import User
    from app.services.company_mail_auth import provision_user_company_mailbox

    with app_instance.app_context():
        db.create_all()
        try:
            u = User(
                email='emp@firma.de',
                first_name='Emp',
                last_name='One',
                is_active=True,
                is_email_confirmed=True,
            )
            u.set_password('Secret123!')
            db.session.add(u)
            db.session.flush()

            personal = Mailbox(
                name='My Gmail',
                display_name='My Gmail',
                mailbox_type='private',
                owner_id=u.id,
                provider='google',
                imap_username='personal@gmail.com',
                is_active=True,
            )
            db.session.add(personal)
            db.session.commit()

            with patch(
                'app.services.company_mail_auth.get_company_mail_server_config',
                return_value={
                    'imap_server': 'imap.firma.de',
                    'imap_port': 993,
                    'imap_use_ssl': True,
                    'smtp_server': 'smtp.firma.de',
                    'smtp_port': 587,
                    'smtp_use_tls': True,
                    'smtp_use_ssl': False,
                },
            ):
                comp_mb = provision_user_company_mailbox(u, 'MailPass123!')

            assert comp_mb.id != personal.id
            db.session.refresh(personal)
            assert personal.imap_username == 'personal@gmail.com'
            assert comp_mb.imap_username == 'emp@firma.de'
        finally:
            db.session.remove()
            db.drop_all()


def test_rich_iframe_csp_and_relative_img_blocked():
    from app.blueprints.email.html_render import build_rich_email_iframe_document, sanitize_email_iframe_html

    doc = build_rich_email_iframe_document(
        '<html><head><style>@import url("https://evil.com/x.css"); .box{color:#123456;}</style>'
        '<link rel="prefetch" href="https://evil.com/track"></head>'
        '<body><img src="/email/delete/1"><img src="https://127.0.0.1/p.png">'
        '<img src="http://insecure.example.com/p.png">'
        '<img src="https://cdn.example.com/logo.png">'
        '<a href="http://example.com">link</a><p class="box">Hi</p></body></html>',
        email_msg=None,
    )
    assert 'Content-Security-Policy' in doc
    assert "default-src 'none'" in doc
    assert "style-src 'unsafe-inline'" in doc
    assert 'img-src data: https:' in doc
    assert "script-src 'none'" in doc
    assert '/email/delete/1' not in doc
    assert '127.0.0.1' not in doc
    assert 'insecure.example.com' not in doc
    assert '<link' not in doc.lower()
    assert '@import' not in doc.lower()
    assert 'https://cdn.example.com/logo.png' in doc
    assert 'http://example.com' in doc
    assert '.box{color:#123456;}' in doc

    bypass_html = (
        '<svg><animate onbegin="alert(1)"/></svg>'
        '<math><mi xlink:href="javascript:alert(1)">x</mi></math>'
        '<template><script>alert(1)</script></template>'
        '<a href="&#106;avascript:alert(1)">click</a>'
        '<a href="data:text/html,<script>alert(1)</script>">d</a>'
        '<img src="data:image/svg+xml;base64,PHN2Zz4=">'
        '<img src="data:image/png;base64,iVBORw0KGgo=">'
    )
    cleaned = sanitize_email_iframe_html(bypass_html)
    lower = cleaned.lower()
    assert '<svg' not in lower
    assert '<math' not in lower
    assert '<template' not in lower
    assert 'javascript:' not in lower
    assert 'data:text/html' not in lower
    assert 'data:image/svg+xml' not in lower
    assert 'data:image/png;base64,iVBORw0KGgo=' in cleaned


def test_email_view_iframe_has_no_allow_same_origin(client_ctx):
    from app.models.email import EmailMessage

    client = client_ctx['client']
    rich_msg = EmailMessage(
        subject='Rich HTML Mail',
        sender='sender@example.com',
        recipients='user@example.com',
        body_text='Hello',
        body_html='<html><head><style>body{background:#fff;}</style></head><body><p>Hello</p></body></html>',
        folder='INBOX',
        mailbox_id=None,
    )
    db.session.add(rich_msg)
    db.session.commit()

    resp = client.get(f'/email/view/{rich_msg.id}')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'class="email-html-iframe"' in html
    assert 'allow-same-origin' not in html


def test_compose_preview_and_draft_sanitize_xss(client_ctx):
    from app.models.email import EmailMessage

    client = client_ctx['client']
    malicious_msg = EmailMessage(
        subject='Malicious Quote',
        sender='evil@example.com',
        recipients='user@example.com',
        body_text='hi',
        body_html='<p>Hi</p><img src=x onerror=alert(1)><script>alert(2)</script>',
        folder='INBOX',
        mailbox_id=None,
    )
    db.session.add(malicious_msg)
    db.session.commit()

    resp = client.post(
        '/email/preview/custom',
        json={
            'subject': 'Re: Malicious Quote',
            'body': '<p>Reply</p><img src=y onerror=alert(3)>',
            'reply_to_email_id': malicious_msg.id,
        },
    )
    assert resp.status_code == 200
    preview_html = resp.get_json()['html']
    assert 'onerror' not in preview_html.lower()
    assert '<script>' not in preview_html.lower()
    assert '<p>Reply</p>' in preview_html

    draft_resp = client.post(
        '/email/save_draft',
        json={
            'subject': 'XSS Draft',
            'body': '<p>Draft</p><script>alert(4)</script><svg onload=alert(5)>',
        },
    )
    assert draft_resp.status_code == 200
    draft_id = draft_resp.get_json()['draft_id']
    draft = EmailMessage.query.get(draft_id)
    assert '<script' not in (draft.body_html or '').lower()
    assert 'onload' not in (draft.body_html or '').lower()
    assert '<p>Draft</p>' in (draft.body_html or '')


def test_attachment_download_sets_nosniff(client_ctx):
    from app.models.email import EmailAttachment, EmailMessage

    client = client_ctx['client']
    main_msg = EmailMessage(
        subject='Main Msg',
        sender='a@example.com',
        recipients='b@example.com',
        folder='INBOX',
        mailbox_id=None,
        has_attachments=True,
    )
    db.session.add(main_msg)
    db.session.flush()
    att = EmailAttachment(
        email_id=main_msg.id,
        filename='note.html',
        content_type='text/html',
        size=10,
        content=b'<b>hi</b>!',
        is_inline=False,
        is_large_file=False,
    )
    db.session.add(att)
    db.session.commit()

    resp = client.get(f'/email/attachment/{att.id}')
    assert resp.status_code == 200
    assert resp.headers.get('X-Content-Type-Options') == 'nosniff'


def test_attachment_content_type_and_disk_path_sanitization(tmp_path):
    from app.blueprints.email.imap_client import (
        build_safe_attachment_disk_path,
        sanitize_attachment_content_type,
    )

    assert sanitize_attachment_content_type('application/pdf; name="x.pdf"') == 'application/pdf'
    assert sanitize_attachment_content_type('text/html\r\nX-Injected: 1') == 'application/octet-stream'
    assert sanitize_attachment_content_type('invalid type') == 'application/octet-stream'

    p1 = build_safe_attachment_disk_path(str(tmp_path), '../../etc/passwd')
    p2 = build_safe_attachment_disk_path(str(tmp_path), '../../etc/passwd')
    assert p1.startswith(str(tmp_path))
    assert '..' not in p1
    assert p1 != p2


def test_folder_crlf_and_auto_reply_hardening(client_ctx):
    from email.message import EmailMessage as PyEmailMessage
    from app.blueprints.email.auto_reply import _render_subject, should_skip_auto_reply

    client = client_ctx['client']
    resp = client.post('/email/folders', json={'name': 'Bad\r\nCREATE Evil'})
    assert resp.status_code == 400

    assert '\r' not in _render_subject('Re: {subject}', 'Hello\r\nBcc: evil@example.com')
    assert '\n' not in _render_subject('Re: {subject}', 'Hello\r\nBcc: evil@example.com')

    bounce = PyEmailMessage()
    bounce['From'] = 'someone@example.com'
    bounce['Return-Path'] = '<>'
    assert should_skip_auto_reply(
        bounce,
        mailbox=None,
        folder_name='INBOX',
        sender_display='someone@example.com',
    ) == 'null_return_path'


def test_compose_strips_crlf_header_injection(client_ctx):
    client = client_ctx['client']
    sent_messages = []
    with patch('app.blueprints.email.compose.send_email_with_lock', side_effect=lambda m: sent_messages.append(m)):
        with patch('app.blueprints.email.compose.save_email_to_imap_sent', return_value=(True, 'Sent')):
            with patch('app.blueprints.email.compose._resolve_request_mailbox', return_value=(None, None)):
                with patch('config.get_formatted_sender', return_value='portal@example.com'):
                    resp = client.post(
                        '/email/compose',
                        data={
                            'to': 'a@example.com',
                            'subject': 'Hi\r\nBcc: evil@example.com',
                            'body': '<p>Hello</p>',
                            'in_reply_to': '<id@example.com>\r\nX-Evil: 1',
                        },
                        headers={'Accept': 'application/json'},
                    )
    assert resp.status_code == 200
    assert len(sent_messages) == 1
    assert '\r' not in sent_messages[0].subject and '\n' not in sent_messages[0].subject
    assert '\r' not in sent_messages[0].extra_headers['In-Reply-To']
    assert '\n' not in sent_messages[0].extra_headers['In-Reply-To']



