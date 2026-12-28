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


def test_email_sync_scheduler_resets_state_and_releases_leader_on_exit(app_instance, db_ctx):
    """If scheduler loop exits, _sync_started is cleared and leader lock is released."""
    released = []

    class FakeLeader:
        def release(self):
            released.append(True)

    class StopLoop(BaseException):
        pass

    class AbortWaitEvent:
        def wait(self, timeout=None):
            raise StopLoop()

        def clear(self):
            pass

        def set(self):
            pass

    email_scheduler_mod._sync_started = True
    email_scheduler_mod._email_sync_leader = FakeLeader()
    email_scheduler_mod._leader_heartbeat_stop.clear()

    with patch.object(email_scheduler_mod, '_sync_wakeup_event', AbortWaitEvent()):
        with pytest.raises(StopLoop):
            email_scheduler_mod.email_sync_scheduler(app_instance)

    assert email_scheduler_mod._sync_started is False
    assert email_scheduler_mod._email_sync_leader is None
    assert email_scheduler_mod._leader_heartbeat_stop.is_set()
    assert released == [True]


def test_background_jobs_standby_takeover_starts_email_sync(app_instance, tmp_path):
    """Standby worker polls until leader lock is free, then acquires leadership and starts email sync."""
    from app.factory import startup as startup_mod

    app_instance.instance_path = str(tmp_path)
    attempts = []

    class FakeLeader:
        def heartbeat(self):
            pass

        def release(self):
            pass

    def fake_try_leader(lock_dir=None):
        attempts.append(lock_dir)
        # First call (at boot) busy; second call (from standby loop) succeeds
        return FakeLeader() if len(attempts) >= 2 else None

    class ImmediateStandbyEvent:
        def wait(self, timeout=None):
            return False

        def clear(self):
            pass

        def set(self):
            pass

    started_threads = []

    class SyncThread:
        def __init__(self, target=None, args=(), daemon=None, name=None):
            self._target = target
            self._args = args
            self.name = name

        def start(self):
            started_threads.append(self.name)
            if self.name == 'background-jobs-standby' and self._target:
                self._target(*self._args)

    prev_leader = startup_mod._background_jobs_leader
    prev_standby = startup_mod._standby_started
    try:
        startup_mod._background_jobs_leader = None
        startup_mod._standby_started = False

        with (
            patch('app.utils.lock_manager.try_acquire_background_jobs_leader', side_effect=fake_try_leader),
            patch('app.utils.common.is_module_enabled', side_effect=lambda k: k == 'module_email'),
            patch.object(startup_mod, 'start_email_sync') as mock_email_sync,
            patch('app.tasks.notification_scheduler.start_notification_scheduler'),
            patch('app.tasks.access_log_cleanup.start_access_log_cleanup'),
            patch.object(startup_mod, '_standby_stop', ImmediateStandbyEvent()),
            patch.object(startup_mod.threading, 'Thread', SyncThread),
        ):
            acquired_initial = startup_mod._start_background_jobs(app_instance)

        assert acquired_initial is False
        assert len(attempts) == 2
        assert 'background-jobs-standby' in started_threads
        assert 'background-jobs-leader-hb' in started_threads
        mock_email_sync.assert_called_once_with(app_instance)
    finally:
        startup_mod._background_jobs_leader = prev_leader
        startup_mod._standby_started = prev_standby


def test_email_sync_interval_15_minutes(db_ctx):
    from app.models.settings import SystemSettings

    db.session.add(SystemSettings(key='email_sync_interval_minutes', value='15'))
    db.session.commit()

    assert email_scheduler_mod._email_sync_interval_seconds() == 900


def test_email_sync_scheduler_compensates_sync_duration_for_15_min_cadence(app_instance, db_ctx):
    """Sync duration is subtracted from wait_seconds so a 15-min interval stays on a 15-min cadence."""
    wait_calls = []

    class StopLoop(BaseException):
        pass

    class FakeEvent:
        def wait(self, timeout=None):
            wait_calls.append(timeout)
            if len(wait_calls) >= 2:
                raise StopLoop()
            return False

        def clear(self):
            pass

        def set(self):
            pass

    @contextmanager
    def free_lock(timeout=0):
        yield True

    monotonic_values = iter([1000.0, 1120.0])  # 120s sync duration

    with (
        patch.object(email_scheduler_mod, '_sync_wakeup_event', FakeEvent()),
        patch.object(email_scheduler_mod, 'acquire_email_sync_lock', side_effect=free_lock),
        patch.object(email_scheduler_mod, 'sync_all_configured_mailboxes', return_value=(True, 'ok')),
        patch.object(email_scheduler_mod, 'cleanup_old_emails', return_value=0),
        patch('app.utils.common.is_module_enabled', return_value=True),
        patch.object(email_scheduler_mod, '_email_sync_interval_seconds', return_value=900),
        patch.object(email_scheduler_mod.time, 'monotonic', side_effect=lambda: next(monotonic_values)),
    ):
        with pytest.raises(StopLoop):
            email_scheduler_mod.email_sync_scheduler(app_instance)

    assert wait_calls == [30, 780]


def test_wake_email_sync_scheduler_cross_worker_marker(app_instance, tmp_path):
    """Cross-worker wakeup marker wakes _wait_for_next_cycle even without local Event.set()."""
    app_instance.instance_path = str(tmp_path)
    marker = email_scheduler_mod._wakeup_marker_path(app_instance)
    assert marker is not None

    # Simulate leader waiting in small poll steps; another worker writes wakeup marker
    calls = []
    real_event = email_scheduler_mod._sync_wakeup_event
    real_event.clear()

    def fake_event_wait(timeout=None):
        calls.append(timeout)
        if len(calls) == 1:
            # Simulate another worker touching the marker file (without calling local event.set())
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text('9999999999.0', encoding='utf-8')
            import os
            os.utime(marker, ns=(2_000_000_000, 2_000_000_000))
        return False

    with (
        patch.object(email_scheduler_mod, 'WAKEUP_POLL_SECONDS', 1),
        patch.object(real_event, 'wait', side_effect=fake_event_wait),
    ):
        email_scheduler_mod._wait_for_next_cycle(app_instance, 1800)

    # Returned after 1 poll step instead of sleeping full 1800s
    assert calls == [1.0]


def test_background_jobs_starts_email_sync_even_when_module_initially_disabled(app_instance, tmp_path):
    """Leader always starts email sync thread so worker recycling cannot strand email_sync_leader."""
    from app.factory import startup as startup_mod

    class FakeLeader:
        def heartbeat(self):
            pass

        def release(self):
            pass

    prev_leader = startup_mod._background_jobs_leader
    try:
        startup_mod._background_jobs_leader = None
        with (
            patch('app.utils.lock_manager.try_acquire_background_jobs_leader', return_value=FakeLeader()),
            patch('app.utils.common.is_module_enabled', return_value=False),
            patch.object(startup_mod, 'start_email_sync') as mock_email_sync,
            patch('app.tasks.notification_scheduler.start_notification_scheduler'),
            patch('app.tasks.access_log_cleanup.start_access_log_cleanup'),
            patch.object(startup_mod.threading, 'Thread'),
        ):
            acquired = startup_mod._acquire_and_start_background_jobs(app_instance, str(tmp_path))

        assert acquired is True
        mock_email_sync.assert_called_once_with(app_instance)
    finally:
        startup_mod._background_jobs_leader = prev_leader


def test_lock_manager_does_not_unlink_when_fcntl_enabled(tmp_path):
    """With fcntl.flock active, lock files must not be unlinked on release (prevents inode race)."""
    from app.utils import lock_manager as lm_mod

    mgr = lm_mod.LockManager(lock_dir=str(tmp_path))
    lock_path = tmp_path / 'email_sync.lock'
    lock_path.write_text('PID: 1\n', encoding='utf-8')
    f = open(lock_path, 'a+', encoding='utf-8')

    with patch.object(lm_mod, 'HAS_FCNTL', True), patch.object(lm_mod, 'fcntl', create=True) as mock_fcntl:
        mgr._release_lock_file('email_sync', f, lock_path, unlink=True)

    assert lock_path.exists()
    mock_fcntl.flock.assert_called_once()


def test_run_app_startup_starts_background_jobs_under_gunicorn_even_with_debug_true(app_instance, monkeypatch):
    """Under Gunicorn (no WERKZEUG_SERVER_FD), background jobs start even if DEBUG=True."""
    from app.factory import startup as startup_mod

    monkeypatch.delenv('PRISMATEAMS_SKIP_BACKGROUND_JOBS', raising=False)
    monkeypatch.delenv('WERKZEUG_RUN_MAIN', raising=False)
    monkeypatch.delenv('WERKZEUG_SERVER_FD', raising=False)
    monkeypatch.setitem(app_instance.config, 'DEBUG', True)

    with (
        patch('app.utils.startup_bootstrap.run_startup_database'),
        patch('app.utils.main_mail_config.migrate_main_mail_from_env_if_needed'),
        patch('app.utils.webdav.mount_webdav'),
        patch.object(startup_mod, '_start_background_jobs') as mock_bg,
    ):
        startup_mod.run_app_startup(app_instance)

    mock_bg.assert_called_once_with(app_instance)


def test_run_app_startup_skips_background_jobs_in_werkzeug_reloader_parent(app_instance, monkeypatch):
    """In Werkzeug debug reloader parent (WERKZEUG_SERVER_FD set, no WERKZEUG_RUN_MAIN), skip background jobs."""
    from app.factory import startup as startup_mod

    monkeypatch.delenv('PRISMATEAMS_SKIP_BACKGROUND_JOBS', raising=False)
    monkeypatch.delenv('WERKZEUG_RUN_MAIN', raising=False)
    monkeypatch.setenv('WERKZEUG_SERVER_FD', '5')
    monkeypatch.setitem(app_instance.config, 'DEBUG', True)

    with (
        patch('app.utils.startup_bootstrap.run_startup_database'),
        patch('app.utils.main_mail_config.migrate_main_mail_from_env_if_needed'),
        patch('app.utils.webdav.mount_webdav'),
        patch.object(startup_mod, '_start_background_jobs') as mock_bg,
    ):
        startup_mod.run_app_startup(app_instance)

    mock_bg.assert_not_called()


def test_email_attachment_content_column_supports_longblob():
    from app.models.email import EmailAttachment

    col_type = EmailAttachment.__table__.c.content.type
    assert getattr(col_type, 'length', None) == 2**32 - 1


@pytest.mark.parametrize('skip_val', ['0', 'false', 'no', ''])
def test_run_app_startup_starts_background_jobs_when_skip_env_is_falsy(app_instance, monkeypatch, skip_val):
    """PRISMATEAMS_SKIP_BACKGROUND_JOBS=0/false must NOT disable background jobs."""
    from app.factory import startup as startup_mod

    monkeypatch.setenv('PRISMATEAMS_SKIP_BACKGROUND_JOBS', skip_val)
    monkeypatch.delenv('WERKZEUG_RUN_MAIN', raising=False)
    monkeypatch.delenv('WERKZEUG_SERVER_FD', raising=False)
    monkeypatch.setitem(app_instance.config, 'DEBUG', False)

    with (
        patch('app.utils.startup_bootstrap.run_startup_database'),
        patch('app.utils.main_mail_config.migrate_main_mail_from_env_if_needed'),
        patch('app.utils.webdav.mount_webdav'),
        patch.object(startup_mod, '_start_background_jobs') as mock_bg,
    ):
        startup_mod.run_app_startup(app_instance)

    mock_bg.assert_called_once_with(app_instance)




