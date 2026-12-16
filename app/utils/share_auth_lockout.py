"""Brute-force protection for public share / dropbox passwords (token + IP).

Uses Redis when REDIS_ENABLED is active (multi-worker safe), with an in-memory
fallback for single-worker / testing environments.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from threading import Lock
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

_MAX_FAILURES = 5
_MAX_TOKEN_FAILURES = 15
_LOCK_DURATION = timedelta(minutes=15)
_LOCK_SECONDS = int(_LOCK_DURATION.total_seconds())
_MEMORY_MAX_ENTRIES = 4096
_store: dict[str, dict] = {}
_lock = Lock()
_redis_client = None


def _get_redis():
    """Return a shared Redis client when REDIS_ENABLED is active, else None."""
    global _redis_client
    try:
        from flask import current_app, has_app_context
        if not has_app_context() or not current_app.config.get('REDIS_ENABLED'):
            return None
        if _redis_client is None:
            import redis
            url = current_app.config.get('REDIS_URL') or 'redis://localhost:6379/0'
            _redis_client = redis.Redis.from_url(url, decode_responses=True, socket_timeout=1.5)
        return _redis_client
    except Exception:
        return None


def _client_ip() -> str:
    from flask import has_request_context, request

    if not has_request_context():
        return 'unknown'
    # ProxyFix (falls aktiviert) setzt remote_addr sicher; X-Forwarded-For nie ungeprüft trauen.
    return request.remote_addr or 'unknown'


def _bucket_key(kind: str, token: str, ip: Optional[str] = None) -> str:
    return f'{kind}:{(token or "").strip()}:{ip or _client_ip()}'


def _token_bucket_key(kind: str, token: str) -> str:
    return f'{kind}:{(token or "").strip()}:__token__'


def _redis_lock_key(bucket_key: str) -> str:
    return f'share_lockout:lock:{bucket_key}'


def _redis_fails_key(bucket_key: str) -> str:
    return f'share_lockout:fails:{bucket_key}'


def _check_entry_locked(entry: Optional[dict], now: datetime) -> Tuple[bool, int]:
    if not entry:
        return False, 0
    until = entry.get('until')
    if until and until > now:
        return True, max(1, int((until - now).total_seconds()))
    if until and until <= now:
        entry['until'] = None
        entry['fails'] = 0
    return False, 0


def _prune_memory_store(now: datetime) -> None:
    if len(_store) < _MEMORY_MAX_ENTRIES:
        return
    expired = [k for k, v in _store.items() if v.get('until') and v['until'] <= now]
    for k in expired:
        _store.pop(k, None)
    while len(_store) >= _MEMORY_MAX_ENTRIES:
        _store.pop(next(iter(_store)), None)


def share_auth_locked(kind: str, token: str, ip: Optional[str] = None) -> Tuple[bool, int]:
    """
    Returns (is_locked, remaining_seconds).
    """
    key = _bucket_key(kind, token, ip)
    token_key = _token_bucket_key(kind, token)

    r = _get_redis()
    if r is not None:
        try:
            for bkey in (key, token_key):
                ttl = r.ttl(_redis_lock_key(bkey))
                if isinstance(ttl, int) and ttl > 0:
                    return True, ttl
            return False, 0
        except Exception as exc:
            logger.debug('Redis share_auth_locked fallback: %s', exc)

    now = datetime.utcnow()
    with _lock:
        locked, rem = _check_entry_locked(_store.get(key), now)
        if locked:
            return True, rem
        return _check_entry_locked(_store.get(token_key), now)


def register_share_auth_failure(kind: str, token: str, ip: Optional[str] = None) -> Tuple[bool, int]:
    """
    Count a failed password attempt.
    Returns (locked_now, remaining_seconds_if_locked).
    """
    key = _bucket_key(kind, token, ip)
    token_key = _token_bucket_key(kind, token)

    r = _get_redis()
    if r is not None:
        try:
            for bkey, limit in ((key, _MAX_FAILURES), (token_key, _MAX_TOKEN_FAILURES)):
                lkey = _redis_lock_key(bkey)
                ttl = r.ttl(lkey)
                if isinstance(ttl, int) and ttl > 0:
                    return True, ttl
                fkey = _redis_fails_key(bkey)
                fails = r.incr(fkey)
                r.expire(fkey, _LOCK_SECONDS)
                if int(fails) >= limit:
                    r.setex(lkey, _LOCK_SECONDS, '1')
                    r.delete(fkey)
                    return True, _LOCK_SECONDS
            return False, 0
        except Exception as exc:
            logger.debug('Redis register_share_auth_failure fallback: %s', exc)

    now = datetime.utcnow()
    with _lock:
        _prune_memory_store(now)
        for bucket_key, limit in ((key, _MAX_FAILURES), (token_key, _MAX_TOKEN_FAILURES)):
            entry = _store.setdefault(bucket_key, {'fails': 0, 'until': None})
            locked, rem = _check_entry_locked(entry, now)
            if locked:
                return True, rem
            entry['fails'] = int(entry.get('fails') or 0) + 1
            if entry['fails'] >= limit:
                entry['until'] = now + _LOCK_DURATION
                entry['fails'] = 0
                return True, _LOCK_SECONDS
        return False, 0


def clear_share_auth_failures(kind: str, token: str, ip: Optional[str] = None) -> None:
    key = _bucket_key(kind, token, ip)
    token_key = _token_bucket_key(kind, token)

    r = _get_redis()
    if r is not None:
        try:
            r.delete(_redis_lock_key(key), _redis_fails_key(key), _redis_lock_key(token_key), _redis_fails_key(token_key))
        except Exception as exc:
            logger.debug('Redis clear_share_auth_failures fallback: %s', exc)

    with _lock:
        _store.pop(key, None)
        _store.pop(token_key, None)
