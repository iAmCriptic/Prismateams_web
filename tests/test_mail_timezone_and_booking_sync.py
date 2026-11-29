from datetime import datetime
from unittest.mock import MagicMock, patch

from app import db
from app.blueprints.email.folder_sync import FolderFetch, _empty_stats, upsert_folder_emails
from app.blueprints.email.imap_client import sync_sent_message_to_mail_module
from app.models.booking import BookingForm, BookingRequest, BookingRequestMessage
from app.models.email import EmailMessage
from app.utils.common import format_datetime
from app.utils.email_sync_index import FolderSyncIndex


def test_folder_sync_normalizes_rfc2822_timezone_to_utc(app):
    raw_email = (
        b"From: Test Sender <sender@example.com>\r\n"
        b"To: inbox@example.com\r\n"
        b"Subject: Zeitzonen Test\r\n"
        b"Date: Sun, 29 Nov 2026 21:40:00 +0100\r\n"
        b"Message-ID: <tz-test-1@example.com>\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n"
        b"\r\n"
        b"Hallo Welt\r\n"
    )

    mock_conn = MagicMock()

    def _fetch(seq, query):
        if query == '(FLAGS)':
            return ('OK', [(b'1 (FLAGS (\\Seen))',)])
        if query == '(BODY.PEEK[])':
            return ('OK', [(b'1 (BODY[] {100})', raw_email)])
        return ('NO', [])

    mock_conn.fetch.side_effect = _fetch

    sync_index = FolderSyncIndex(folder_name='INBOX', mailbox_id=None)
    fetched = FolderFetch(
        all_seq_numbers=[b'1'],
        seq_to_uid={'1': '101'},
        highest_uid=None,
        emails_to_process=[b'1'],
        sync_index=sync_index,
    )
    stats = _empty_stats()

    upsert_folder_emails(mock_conn, 'INBOX', None, fetched, stats)

    msg = EmailMessage.query.filter_by(message_id='<tz-test-1@example.com>').first()
    assert msg is not None
    assert msg.received_at == datetime(2026, 11, 29, 20, 40, 0)
    assert format_datetime(msg.received_at) == '29.11.2026 21:40'


def test_booking_inbound_reply_syncs_to_both_booking_thread_and_mail_module(app):
    from app.models.user import User

    user = User(email='booking_tester@example.com', first_name='Test', last_name='User')
    user.set_password('Password123!@#')
    db.session.add(user)
    db.session.flush()

    form = BookingForm(title='Test Form', created_by=user.id, is_active=True)
    db.session.add(form)
    db.session.flush()

    booking_req = BookingRequest(
        form_id=form.id,
        event_name='Test Event',
        applicant_name='Max Mustermann',
        email='guest@example.com',
        token='tok-sync-123',
        status='pending',
    )
    db.session.add(booking_req)
    db.session.commit()

    raw_email = (
        f"From: Max Mustermann <guest@example.com>\r\n"
        f"To: team@example.com\r\n"
        f"Subject: Re: Rueckfrage [Buchung #{booking_req.id}]\r\n"
        f"Date: Sun, 29 Nov 2026 21:40:00 +0100\r\n"
        f"Message-ID: <booking-reply-{booking_req.id}@example.com>\r\n"
        f"Content-Type: text/plain; charset=utf-8\r\n"
        f"\r\n"
        f"Danke fuer die Info!\r\n"
    ).encode('utf-8')

    mock_conn = MagicMock()

    def _fetch(seq, query):
        if query == '(FLAGS)':
            return ('OK', [(b'1 (FLAGS ())',)])
        if query == '(BODY.PEEK[])':
            return ('OK', [(b'1 (BODY[] {100})', raw_email)])
        return ('NO', [])

    mock_conn.fetch.side_effect = _fetch

    sync_index = FolderSyncIndex(folder_name='INBOX', mailbox_id=None)
    fetched = FolderFetch(
        all_seq_numbers=[b'1'],
        seq_to_uid={'1': '202'},
        highest_uid=None,
        emails_to_process=[b'1'],
        sync_index=sync_index,
    )
    stats = _empty_stats()

    upsert_folder_emails(mock_conn, 'INBOX', None, fetched, stats)

    thread_msg = BookingRequestMessage.query.filter_by(
        request_id=booking_req.id,
        direction='inbound',
    ).first()
    assert thread_msg is not None
    assert thread_msg.from_email == 'guest@example.com'

    mail_msg = EmailMessage.query.filter_by(
        message_id=f'<booking-reply-{booking_req.id}@example.com>'
    ).first()
    assert mail_msg is not None
    assert mail_msg.folder == 'INBOX'


def test_booking_outbound_syncs_to_mail_module_sent_folder(app):
    mock_msg = MagicMock()
    mock_msg.msgId = '<booking-out-1@example.com>'
    mock_msg.attachments = []

    with patch(
        'app.blueprints.email.imap_client.save_email_to_imap_sent',
        return_value=(True, 'Sent'),
    ):
        record = sync_sent_message_to_mail_module(
            mock_msg,
            subject='Buchungsbestaetigung [Buchung #42]',
            sender='Teamportal <team@example.com>',
            recipients=['guest@example.com'],
            body_text='Ihre Buchung wurde bestaetigt.',
            body_html='<p>Ihre Buchung wurde bestaetigt.</p>',
            message_id='<booking-out-1@example.com>',
        )

    assert record is not None
    assert record.folder == 'Sent'
    assert record.is_sent is True
    assert record.is_read is True
    assert record.received_at is not None

    # Deduplication by message_id
    with patch(
        'app.blueprints.email.imap_client.save_email_to_imap_sent',
        return_value=(True, 'Sent'),
    ):
        dup = sync_sent_message_to_mail_module(
            mock_msg,
            subject='Buchungsbestaetigung [Buchung #42]',
            sender='Teamportal <team@example.com>',
            recipients=['guest@example.com'],
            message_id='<booking-out-1@example.com>',
        )

    assert dup.id == record.id
    assert EmailMessage.query.filter_by(message_id='<booking-out-1@example.com>').count() == 1
