"""Tests for automatic email synchronization (OAuth mailboxes, scheduler wakeup/retry, error isolation)."""

import os

os.environ.setdefault('PRISMATEAMS_SKIP_BACKGROUND_JOBS', '1')
os.environ.setdefault('PRISMATEAMS_SKIP_SCHEMA_INIT', '1')
os.environ.setdefault('PRISMATEAMS_RUNNING_MIGRATIONS', '1')
os.environ.setdefault('FLASK_ENV', 'testing')

from contextlib import contextmanager
from unittest.mock import patch

import pytest

from app import create_app, db
from app.blueprints.email import scheduler as email_scheduler_mod
from app.blueprints.email.sync import sync_all_configured_mailboxes
from app.models.email import Mailbox
from app.utils.multi_mailboxes import encrypt_password, get_active_sync_mailboxes
from app.utils.system_settings_cache import invalidate_system_settings_cache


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
        invalidate_system_settings_cache(bump_remote=False)
        yield db
        db.session.remove()
        db.drop_all()
        invalidate_system_settings_cache(bump_remote=False)


def test_get_active_sync_mailboxes_includes_oauth_and_password_mailboxes(db_ctx):
    pw_mb = Mailbox(
        name='pw-box',
        display_name='Password Box',
        mailbox_type='team',
        provider='custom',
        auth_type='password',
        imap_server='imap.example.com',
        imap_port=993,
        imap_use_ssl=True,
        imap_username='user@example.com',
        imap_password_enc=encrypt_password('secret123'),
        is_active=True,
    )
    oauth_mb = Mailbox(
        name='oauth-box',
        display_name='OAuth Box',
        mailbox_type='private',
        provider='google',
        auth_type='oauth',
        imap_server='imap.gmail.com',
        imap_port=993,
        imap_use_ssl=True,
        oauth_email='oauth@gmail.com',
        oauth_refresh_token_enc=encrypt_password('refresh-token'),
        is_active=True,
    )
    oauth_no_token = Mailbox(
        name='oauth-incomplete',
        display_name='OAuth Incomplete',
        mailbox_type='private',
        provider='microsoft',
        auth_type='oauth',
        imap_server='outlook.office365.com',
        imap_port=993,
        imap_use_ssl=True,
        oauth_email='notoken@outlook.com',
        is_active=True,
    )
    inactive_mb = Mailbox(
        name='inactive-box',
        display_name='Inactive',
        mailbox_type='team',
        provider='custom',
        auth_type='password',
        imap_server='imap.example.com',
        imap_port=993,
        imap_use_ssl=True,
        imap_username='off@example.com',
        imap_password_enc=encrypt_password('secret123'),
        is_active=False,
    )
    db.session.add_all([pw_mb, oauth_mb, oauth_no_token, inactive_mb])
    db.session.commit()

    with patch('app.utils.multi_mailboxes.is_email_multi_enabled', return_value=True):
        active = get_active_sync_mailboxes()

    active_names = {mb.name for mb in active}
    assert active_names == {'pw-box', 'oauth-box'}


def test_sync_all_configured_mailboxes_isolates_exceptions(db_ctx):
    mb1 = Mailbox(
        name='mb1',
        display_name='MB1',
        mailbox_type='team',
        provider='custom',
        auth_type='password',
        imap_server='imap.example.com',
        imap_username='a@example.com',
        imap_password_enc=encrypt_password('pw1'),
        is_active=True,
    )
    mb2 = Mailbox(
        name='mb2',
        display_name='MB2',
        mailbox_type='team',
        provider='custom',
        auth_type='password',
        imap_server='imap.example.com',
        imap_username='b@example.com',
        imap_password_enc=encrypt_password('pw2'),
        is_active=True,
    )
    db.session.add_all([mb1, mb2])
    db.session.commit()

    calls = []

    def fake_sync(mailbox=None):
        calls.append(mailbox.name if mailbox else 'main')
        if mailbox is not None and mailbox.name == 'mb1':
            raise RuntimeError('simulated db/imap crash')
        return True, 'ok'

    with (
        patch('app.blueprints.email.sync.sync_emails_from_server', side_effect=fake_sync),
        patch('app.utils.multi_mailboxes.is_email_multi_enabled', return_value=True),
        patch('app.utils.multi_mailboxes.get_active_sync_mailboxes', return_value=[mb1, mb2]),
    ):
        any_ok, summary = sync_all_configured_mailboxes()

    assert any_ok is True
    assert calls == ['main', 'mb1', 'mb2']
    assert 'simulated db/imap crash' in summary


def test_email_sync_scheduler_retries_shortly_when_lock_busy(app_instance, db_ctx):
    """When lock is busy, scheduler sleeps LOCK_BUSY_RETRY_SECONDS instead of full interval."""
    wait_calls = []

    class StopLoop(BaseException):
        pass

    class FakeEvent:
        def wait(self, timeout=None):
            wait_calls.append(timeout)
            if len(wait_calls) >= 3:
                raise StopLoop()
            return False

        def clear(self):
            pass

        def set(self):
            pass

    @contextmanager
    def busy_then_free_lock(timeout=0):
        # First cycle: busy (False); Second cycle: acquired (True)
        yield len(wait_calls) >= 2

    with (
        patch.object(email_scheduler_mod, '_sync_wakeup_event', FakeEvent()),
        patch.object(email_scheduler_mod, 'acquire_email_sync_lock', side_effect=busy_then_free_lock),
        patch.object(email_scheduler_mod, 'sync_all_configured_mailboxes', return_value=(True, 'ok')) as mock_sync,
        patch.object(email_scheduler_mod, 'cleanup_old_emails', return_value=0) as mock_cleanup,
        patch('app.utils.common.is_module_enabled', return_value=True),
        patch.object(email_scheduler_mod, '_email_sync_interval_seconds', return_value=1800),
    ):
        with pytest.raises(StopLoop):
            email_scheduler_mod.email_sync_scheduler(app_instance)

    # Initial 30s delay, then short retry (60s) on busy lock, then full 1800s interval after sync
    assert wait_calls == [30, email_scheduler_mod.LOCK_BUSY_RETRY_SECONDS, 1800]
    assert mock_sync.call_count == 1
    assert mock_cleanup.call_count == 1
