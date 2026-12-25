"""Tests for privacy-first AI integration in the Email module."""

import json
from datetime import datetime, timedelta
from unittest.mock import patch

from app import db
from app.models.email import EmailFolder, EmailMessage, EmailPermission, Mailbox, MailboxMembership
from app.models.settings import SystemSettings
from app.models.user import User
from app.utils.ai_providers import ProviderResponse, ToolCall, dump_encrypted_api_keys, get_ai_config
from app.utils.ai_tools import dispatch_tool_call
from app.utils.system_settings_cache import invalidate_system_settings_cache


def _create_user(username='mailai', email='mailai@example.org', is_admin=False):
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


def _grant_email_perm(user, can_read=True, can_send=True):
    perm = EmailPermission(user_id=user.id, can_read=can_read, can_send=can_send)
    db.session.add(perm)
    db.session.commit()


def _login(client, user):
    res = client.post(
        '/login',
        data={'email': user.email, 'password': 'Secret123!'},
        follow_redirects=True,
    )
    assert res.status_code == 200


def _configure_ai(enabled=True, with_key=True):
    for key in ('module_ai_assistant', 'module_email'):
        row = SystemSettings.query.filter_by(key=key).first()
        if row:
            row.value = str(enabled)
        else:
            db.session.add(SystemSettings(key=key, value=str(enabled)))

    settings_map = {
        'ai_provider': 'groq',
        'ai_model': 'llama-3.1-8b-instant',
        'ai_access_mode': 'read_write',
        'ai_api_keys_encrypted': dump_encrypted_api_keys({'groq': 'gsk_test_key'} if with_key else {}),
    }
    for k, v in settings_map.items():
        row = SystemSettings.query.filter_by(key=k).first()
        if row:
            row.value = v
        else:
            db.session.add(SystemSettings(key=k, value=v))
    db.session.commit()
    invalidate_system_settings_cache()


def _seed_folders(mailbox_id=None):
    for name, disp, ftype in (
        ('INBOX', 'Posteingang', 'standard'),
        ('Spam', 'Spam', 'standard'),
    ):
        db.session.add(EmailFolder(
            name=name,
            display_name=disp,
            folder_type=ftype,
            is_system=True,
            mailbox_id=mailbox_id,
        ))
    db.session.commit()


def test_email_tools_require_confirmation_before_reading_headers_or_body(app, client):
    user = _create_user()
    _grant_email_perm(user)
    _configure_ai(enabled=True, with_key=True)
    _seed_folders()

    msg = EmailMessage(
        subject='Geheimer Vertrag 2026',
        sender='ceo@example.org',
        recipients='mailai@example.org',
        body_text='Streng vertraulicher Inhalt XYZ',
        folder='INBOX',
        received_at=datetime.utcnow(),
    )
    db.session.add(msg)
    db.session.commit()

    cfg = get_ai_config(include_secrets=True)

    # 1. Searching headers must NOT return subject/sender before confirmation
    res_hdr, pending_hdr = dispatch_tool_call(user, 'email_search_headers', {'folder': 'INBOX'}, cfg)
    assert res_hdr['status'] == 'pending_confirmation'
    assert pending_hdr is not None
    assert 'Geheimer Vertrag' not in json.dumps(res_hdr)
    assert 'Geheimer Vertrag' not in json.dumps(pending_hdr)

    # 2. Reading a single email must NOT return body/subject before confirmation
    res_msg, pending_msg = dispatch_tool_call(user, 'email_read_message', {'email_id': msg.id}, cfg)
    assert res_msg['status'] == 'pending_confirmation'
    assert pending_msg is not None
    assert 'Streng vertraulicher Inhalt' not in json.dumps(res_msg)
    assert 'Geheimer Vertrag' not in json.dumps(pending_msg)

    _login(client, user)

    # 3. Confirming header search yields followup_token and loads headers
    confirm_hdr = client.post('/ai-assistant/confirm', json={'token': pending_hdr['token']})
    assert confirm_hdr.status_code == 200
    hdr_data = confirm_hdr.get_json()
    assert hdr_data['ok'] is True
    assert hdr_data.get('followup_token')

    # 4. Followup token feeds confirmed headers into /ai-assistant/chat and is one-time use
    with patch('app.blueprints.ai_assistant.chat_completion') as mock_chat:
        mock_chat.return_value = ProviderResponse(text='Ich habe 1 E-Mail gefunden.', total_tokens=25)
        chat_res = client.post('/ai-assistant/chat', json={
            'messages': [{'role': 'user', 'content': 'Suche nach Verträgen'}],
            'confirmed_tool_token': hdr_data['followup_token'],
        })
        assert chat_res.status_code == 200
        assert '1 E-Mail gefunden' in chat_res.get_json()['reply']
        sent_msgs = mock_chat.call_args.kwargs['messages']
        assert any('Geheimer Vertrag 2026' in str(m.get('content')) for m in sent_msgs)

        # Replay of same followup_token must fail
        replay_res = client.post('/ai-assistant/chat', json={
            'messages': [{'role': 'user', 'content': 'Nochmal'}],
            'confirmed_tool_token': hdr_data['followup_token'],
        })
        assert replay_res.status_code == 400

    # 5. Confirming single email read reveals body via followup_token
    confirm_msg = client.post('/ai-assistant/confirm', json={'token': pending_msg['token']})
    assert confirm_msg.status_code == 200
    msg_data = confirm_msg.get_json()
    assert msg_data['ok'] is True
    assert msg_data.get('followup_token')


def test_spam_scan_enforces_max_20_emails_and_moves_to_spam(app, client):
    user = _create_user(username='spamuser', email='spamuser@example.org')
    _grant_email_perm(user)
    _configure_ai(enabled=True, with_key=True)
    _seed_folders()

    base_dt = datetime.utcnow()
    created_ids = []
    for i in range(25):
        m = EmailMessage(
            subject=f'Mail {i}',
            sender=f'sender{i}@example.org',
            recipients='spamuser@example.org',
            body_text=f'Win a prize now #{i}' if i % 2 == 0 else f'Normal project update #{i}',
            folder='INBOX',
            received_at=base_dt - timedelta(minutes=i),
        )
        db.session.add(m)
        db.session.flush()
        created_ids.append(m.id)
    db.session.commit()

    _login(client, user)

    # Without explicit confirmation, spam scan is rejected
    unconfirmed = client.post('/email/ai/spam-scan', json={'folder': 'INBOX', 'limit': 20})
    assert unconfirmed.status_code == 400

    def _fake_chat(**kwargs):
        user_payload = json.loads(kwargs['messages'][1]['content'])
        assert len(user_payload) <= 20
        out = [
            {
                'id': item['id'],
                'is_spam': 'Win a prize' in item['snippet'],
                'confidence': 92 if 'Win a prize' in item['snippet'] else 10,
                'reason': 'Verdächtige Gewinnspiel-Werbung' if 'Win a prize' in item['snippet'] else 'Normal',
            }
            for item in user_payload
        ]
        return ProviderResponse(text=json.dumps(out), total_tokens=150)

    with patch('app.utils.ai_email_tools.chat_completion', side_effect=_fake_chat):
        res = client.post('/email/ai/spam-scan', json={
            'confirmed': True,
            'folder': 'INBOX',
            'limit': 50,  # Requesting > 20 must be capped to 20
            'offset': 0,
        })
    assert res.status_code == 200
    data = res.get_json()
    assert data['success'] is True
    assert data['analyzed_count'] == 20
    assert data['total_in_folder'] == 25
    assert data['has_more'] is True
    assert data['next_offset'] == 20
    assert data['spam_folder'] == 'Spam'

    spam_ids = [item['id'] for item in data['items'] if item['is_spam']]
    assert len(spam_ids) > 0
    # Batch scan persists trust score on each scanned email so opening the email shows it immediately
    first_item = data['items'][0]
    first_msg = db.session.get(EmailMessage, first_item['id'])
    assert first_msg.ai_trust_score is not None
    view_scanned = client.get(f'/email/view/{first_msg.id}')
    assert view_scanned.status_code == 200
    assert 'data-saved-trust="' in view_scanned.get_data(as_text=True)
    # Detected spam must be moved automatically
    assert set(data['auto_moved_ids']) == set(spam_ids)
    for sid in spam_ids:
        assert db.session.get(EmailMessage, sid).folder == 'Spam'

    # Second scan passing exclude_ids of all first-batch IDs must check the remaining 5 emails, not the same 20
    first_batch_ids = [item['id'] for item in data['items']]
    with patch('app.utils.ai_email_tools.chat_completion', side_effect=_fake_chat):
        res2 = client.post('/email/ai/spam-scan', json={
            'confirmed': True,
            'folder': 'INBOX',
            'limit': 20,
            'exclude_ids': first_batch_ids,
        })
    assert res2.status_code == 200
    data2 = res2.get_json()
    second_batch_ids = [item['id'] for item in data2['items']]
    assert len(second_batch_ids) == 5
    assert set(second_batch_ids).isdisjoint(set(first_batch_ids))

    # Configurable batch limit in AI settings
    admin = _create_user(username='aiadm2', email='aiadm2@example.org', is_admin=True)
    client.post('/logout', follow_redirects=True)
    _login(client, admin)
    save_res = client.post(
        '/settings/admin/ai-assistant',
        data={
            'action': 'save',
            'ai_provider': 'groq',
            'ai_email_batch_limit': '35',
        },
        follow_redirects=True,
    )
    assert save_res.status_code == 200
    assert get_ai_config(include_secrets=False)['email_batch_limit'] == 35


def test_single_email_trust_check_view_and_idor(app, client):
    user = _create_user(username='trust1', email='trust1@example.org')
    other = _create_user(username='other1', email='other1@example.org')
    _grant_email_perm(user)
    _grant_email_perm(other)
    _configure_ai(enabled=True, with_key=True)

    mb = Mailbox(
        name='team_box',
        display_name='Team Box',
        mailbox_type='team',
        imap_server='imap.example.org',
        imap_username='team@example.org',
        imap_password_enc='enc',
        is_active=True,
    )
    db.session.add(mb)
    db.session.flush()
    db.session.add(MailboxMembership(mailbox_id=mb.id, user_id=user.id, can_read=True, can_send=True))

    db.session.add(SystemSettings(key='email_multi_enabled', value='True'))

    msg_main = EmailMessage(
        subject='Dringend: Passwort zurücksetzen',
        sender='security@fake-bank.example',
        recipients='trust1@example.org',
        body_text='Bitte klicken Sie sofort auf http://evil.example/login',
        folder='INBOX',
        received_at=datetime.utcnow(),
    )
    msg_team = EmailMessage(
        subject='Internes Protokoll',
        sender='colleague@example.org',
        recipients='team@example.org',
        body_text='Hier ist das Protokoll.',
        folder='INBOX',
        mailbox_id=mb.id,
        received_at=datetime.utcnow(),
    )
    db.session.add_all([msg_main, msg_team])
    db.session.commit()
    invalidate_system_settings_cache()

    _login(client, user)

    # View page shows KI-Vertrauensprüfung when AI is active
    view_res = client.get(f'/email/view/{msg_main.id}')
    assert view_res.status_code == 200
    html = view_res.get_data(as_text=True)
    assert 'emailAiTrustWrap' in html
    assert 'KI-Vertrauensprüfung' in html
    assert 'Plausibilitätsprüfung' not in html

    # Run trust check
    with patch('app.utils.ai_email_tools.chat_completion') as mock_chat:
        mock_chat.return_value = ProviderResponse(
            text=json.dumps({
                'trust_score': 18,
                'verdict': 'suspicious',
                'spam_indicators': ['Dringende Handlungsaufforderung', 'Verdächtiger Link'],
                'trust_indicators': [],
                'recommendation': 'Dieser E-Mail nicht vertrauen und keine Links anklicken.',
            }),
            total_tokens=90,
        )
        tc_res = client.post(f'/email/ai/trust-check/{msg_main.id}', json={})
    assert tc_res.status_code == 200
    tc_data = tc_res.get_json()
    assert tc_data['success'] is True
    assert tc_data['trust_score'] == 18
    assert tc_data['verdict'] == 'suspicious'
    assert len(tc_data['spam_indicators']) == 2
    assert 'KI' in tc_data['disclaimer']

    # IDOR: other user cannot run trust check on team mailbox message they have no access to
    _login(client, other)
    idor_res = client.post(f'/email/ai/trust-check/{msg_team.id}', json={})
    assert idor_res.status_code == 403


def test_email_readonly_user_cannot_move_to_spam(app, client):
    user = _create_user(username='readonly_mail', email='readonly_mail@example.org')
    _grant_email_perm(user, can_read=True, can_send=False)
    _configure_ai(enabled=True, with_key=True)
    _seed_folders()

    msg = EmailMessage(
        subject='Win a million',
        sender='spam@example.com',
        recipients='readonly_mail@example.org',
        body_text='Click here now',
        folder='INBOX',
        received_at=datetime.utcnow(),
    )
    db.session.add(msg)
    db.session.commit()

    _login(client, user)

    # Direct move-to-spam endpoint must reject read-only user
    move_res = client.post('/email/ai/move-to-spam', json={'email_ids': [msg.id]})
    assert move_res.status_code == 403

    # AI tool staging for move must also reject read-only user
    cfg = get_ai_config(include_secrets=False)
    stage_res, pending = dispatch_tool_call(user, 'email_move_to_spam', {'email_ids': [msg.id]}, cfg)
    assert pending is None
    assert 'error' in stage_res

    # Spam scan (read-only analysis) still works, but must NOT auto-move
    with patch('app.utils.ai_email_tools.chat_completion') as mock_chat:
        mock_chat.return_value = ProviderResponse(
            text=json.dumps([{'id': msg.id, 'is_spam': True, 'confidence': 95, 'reason': 'Phishing'}]),
            total_tokens=40,
        )
        scan_res = client.post('/email/ai/spam-scan', json={'confirmed': True, 'folder': 'INBOX'})
    assert scan_res.status_code == 200
    scan_data = scan_res.get_json()
    assert scan_data['success'] is True
    assert scan_data['auto_moved_count'] == 0
    db.session.refresh(msg)
    assert msg.folder == 'INBOX'
