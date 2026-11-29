"""Regression tests for media_downloader FFmpeg runner and multi-worker state."""

from unittest.mock import MagicMock, patch
import pytest

from app import create_app, db
from app.blueprints import media_downloader as md_bp
from app.models.media_downloader import MediaDownloadJob
from app.models.user import User
from app.utils.media_downloader import ConvertError, DownloadCancelledError, _run_ffmpeg


def test_run_ffmpeg_no_pipe_and_sleeps(tmp_path):
    proc = MagicMock()
    proc.poll.side_effect = [None, 0]
    proc.returncode = 0

    with patch('app.utils.media_downloader.get_ffmpeg_path', return_value='ffmpeg'), \
         patch('app.utils.media_downloader.subprocess.Popen', return_value=proc) as popen_mock, \
         patch('app.utils.media_downloader.time.sleep') as sleep_mock:
        _run_ffmpeg(['-i', 'in.mp4', 'out.mp3'])

    _, kwargs = popen_mock.call_args
    assert kwargs['stdout'] != -1  # not subprocess.PIPE
    assert kwargs['stderr'] != -1  # not subprocess.PIPE
    sleep_mock.assert_called_once_with(0.25)


def test_run_ffmpeg_cancels_cleanly():
    proc = MagicMock()
    proc.poll.return_value = None

    with patch('app.utils.media_downloader.get_ffmpeg_path', return_value='ffmpeg'), \
         patch('app.utils.media_downloader.subprocess.Popen', return_value=proc):
        with pytest.raises(DownloadCancelledError):
            _run_ffmpeg(['-i', 'in.mp4', 'out.mp3'], should_cancel=lambda: True)

    proc.terminate.assert_called_once()


def test_run_ffmpeg_times_out():
    proc = MagicMock()
    proc.poll.return_value = None

    with patch('app.utils.media_downloader.get_ffmpeg_path', return_value='ffmpeg'), \
         patch('app.utils.media_downloader.subprocess.Popen', return_value=proc), \
         patch('app.utils.media_downloader.time.monotonic', side_effect=[0.0, 999.0]):
        with pytest.raises(ConvertError):
            _run_ffmpeg(['-i', 'in.mp4', 'out.mp3'], timeout_seconds=5)

    proc.terminate.assert_called_once()


def test_media_downloader_state_uses_redis_and_db_fallback():
    app = create_app('testing')
    store = {}

    class FakeRedis:
        def set(self, k, v, ex=None):
            store[k] = v

        def get(self, k):
            return store.get(k)

        def exists(self, k):
            return 1 if k in store else 0

        def delete(self, *keys):
            for k in keys:
                store.pop(k, None)

    with app.app_context():
        db.create_all()
        user = User(email='md@example.com', first_name='M', last_name='D', is_active=True)
        user.set_password('StrongPassw0rd!')
        db.session.add(user)
        db.session.flush()
        job = MediaDownloadJob(
            user_id=user.id,
            source_url='https://youtube.com/watch?v=1',
            format='mp3',
            status='cancelling',
        )
        db.session.add(job)
        db.session.commit()

        # Without Redis: DB status='cancelling' is still detected across workers
        with patch.object(md_bp, '_redis', return_value=None):
            assert md_bp._is_job_cancelled(job.id) is True

        # With Redis: progress and cancel are shared via Redis
        fake = FakeRedis()
        with patch.object(md_bp, '_redis', return_value=fake):
            md_bp._set_job_progress(job.id, 42)
            assert md_bp._get_job_progress(job.id) == 42
            md_bp._mark_job_cancelled(job.id)
            assert md_bp._is_job_cancelled(job.id) is True
            md_bp._clear_job_cancelled(job.id)
            assert md_bp._get_job_progress(job.id) is None
