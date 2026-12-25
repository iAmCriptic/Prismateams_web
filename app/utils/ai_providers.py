"""Multi-provider AI adapter (OpenAI-compatible + Anthropic) and encrypted settings."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from dataclasses import dataclass, field
from typing import Any, Optional

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app, has_app_context

from app.models.settings import SystemSettings
from app.utils.common import AVAILABLE_MODULES
from app.utils.encryption import read_encryption_key


AI_PROVIDERS: dict[str, dict[str, Any]] = {
    'groq': {
        'label_key': 'ai_assistant.providers.groq',
        'default_model': 'llama-3.1-8b-instant',
        'base_url': 'https://api.groq.com/openai/v1',
        'sdk': 'openai',
        'requires_key': True,
    },
    'gemini': {
        'label_key': 'ai_assistant.providers.gemini',
        'default_model': 'gemini-2.5-flash-lite',
        'base_url': 'https://generativelanguage.googleapis.com/v1beta/openai/',
        'sdk': 'openai',
        'requires_key': True,
    },
    'mistral': {
        'label_key': 'ai_assistant.providers.mistral',
        'default_model': 'mistral-small-latest',
        'base_url': 'https://api.mistral.ai/v1',
        'sdk': 'openai',
        'requires_key': True,
    },
    'openai': {
        'label_key': 'ai_assistant.providers.openai',
        'default_model': 'gpt-4o-mini',
        'base_url': None,
        'sdk': 'openai',
        'requires_key': True,
    },
    'claude': {
        'label_key': 'ai_assistant.providers.claude',
        'default_model': 'claude-3-5-haiku-latest',
        'base_url': None,
        'sdk': 'anthropic',
        'requires_key': True,
    },
    'custom': {
        'label_key': 'ai_assistant.providers.custom',
        'default_model': '',
        'base_url': '',
        'sdk': 'openai',
        'requires_key': False,
    },
}

AI_ACCESS_MODES = ('read_write', 'read_only', 'feedback_only')
AI_SCOPE_KEYS: tuple[str, ...] = tuple(
    [m[7:] for m in AVAILABLE_MODULES if m != 'module_ai_assistant' and m.startswith('module_')]
    + ['search', 'feedback']
)
AI_LIMIT_METRICS = ('tpd', 'rpd', 'tpm', 'rpm', 'monthly_tokens')


def scope_label_key(scope_key: str) -> str:
    if scope_key in ('search', 'feedback'):
        return f'ai_assistant.modules.{scope_key}'
    return f'settings.admin.admin_modules.module_{scope_key}'

DEFAULT_AI_SCOPES: dict[str, bool] = {key: True for key in AI_SCOPE_KEYS}

SETTING_AI_PROVIDER = 'ai_provider'
SETTING_AI_MODEL = 'ai_model'
SETTING_AI_CUSTOM_BASE_URL = 'ai_custom_base_url'
SETTING_AI_API_KEYS = 'ai_api_keys_encrypted'
SETTING_AI_ACCESS_MODE = 'ai_access_mode'
SETTING_AI_ALLOWED_SCOPES = 'ai_allowed_scopes'
SETTING_AI_NOTICE_TEXT = 'ai_notice_text'
SETTING_AI_FEEDBACK_EMAIL = 'ai_feedback_email'
SETTING_AI_MONTHLY_LIMIT = 'ai_monthly_token_limit'
SETTING_AI_LIMIT_METRIC = 'ai_limit_metric'
SETTING_AI_LIMIT_VALUE = 'ai_limit_value'
SETTING_AI_PROVIDER_LIMITS = 'ai_provider_limits'
SETTING_AI_USAGE_STATS = 'ai_usage_stats'
SETTING_AI_NAME = 'ai_assistant_name'
SETTING_AI_AVATAR = 'ai_assistant_avatar'
SETTING_AI_FALLBACK_ORDER = 'ai_fallback_order'
SETTING_AI_FALLBACK_MODELS = 'ai_fallback_models'
SETTING_AI_EMAIL_BATCH_LIMIT = 'ai_email_batch_limit'


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class ProviderResponse:
    text: str = ''
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


def _get_fernet() -> Fernet:
    key_bytes = read_encryption_key('AI_ENCRYPTION_KEY', 'TOTP_ENCRYPTION_KEY')
    if key_bytes:
        try:
            return Fernet(key_bytes)
        except Exception:
            pass
    seed = os.environ.get('SECRET_KEY')
    if not seed and has_app_context():
        seed = current_app.config.get('SECRET_KEY')
    if not seed:
        if has_app_context() and (current_app.debug or current_app.testing):
            seed = 'prismateams-ai-dev-fallback'
        else:
            raise RuntimeError('AI_ENCRYPTION_KEY or SECRET_KEY must be configured in production')
    digest = hashlib.sha256(str(seed).encode('utf-8')).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_ai_value(raw_value: str) -> str:
    if not raw_value:
        return ''
    return _get_fernet().encrypt(raw_value.encode('utf-8')).decode('utf-8')


def decrypt_ai_value(encrypted_value: str) -> str:
    if not encrypted_value:
        return ''
    try:
        return _get_fernet().decrypt(encrypted_value.encode('utf-8')).decode('utf-8')
    except (InvalidToken, Exception):
        return ''


def _read_settings_map(keys: list[str]) -> dict[str, str]:
    try:
        rows = SystemSettings.query.filter(SystemSettings.key.in_(keys)).all()
        return {row.key: (row.value or '') for row in rows}
    except Exception:
        return {}


def load_encrypted_api_keys(raw_json: Optional[str] = None) -> dict[str, str]:
    if raw_json is None:
        raw_json = _read_settings_map([SETTING_AI_API_KEYS]).get(SETTING_AI_API_KEYS, '')
    if not raw_json:
        return {}
    try:
        data = json.loads(raw_json)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    decrypted: dict[str, str] = {}
    for prov, enc_val in data.items():
        if prov in AI_PROVIDERS and isinstance(enc_val, str) and enc_val:
            plain = decrypt_ai_value(enc_val)
            if plain:
                decrypted[prov] = plain
    return decrypted


def dump_encrypted_api_keys(plain_keys: dict[str, str]) -> str:
    payload: dict[str, str] = {}
    for prov, val in plain_keys.items():
        clean = (val or '').strip()
        if prov in AI_PROVIDERS and clean:
            payload[prov] = encrypt_ai_value(clean)
    return json.dumps(payload, ensure_ascii=False)


def parse_allowed_scopes(raw_json: Optional[str]) -> dict[str, bool]:
    scopes = dict(DEFAULT_AI_SCOPES)
    if not raw_json:
        return scopes
    try:
        data = json.loads(raw_json)
    except Exception:
        return scopes
    if isinstance(data, dict):
        for key in AI_SCOPE_KEYS:
            if key in data:
                scopes[key] = bool(data[key])
    return scopes


def get_ai_config(include_secrets: bool = False) -> dict[str, Any]:
    """Return normalized AI assistant configuration from SystemSettings."""
    keys = [
        SETTING_AI_PROVIDER,
        SETTING_AI_MODEL,
        SETTING_AI_CUSTOM_BASE_URL,
        SETTING_AI_API_KEYS,
        SETTING_AI_ACCESS_MODE,
        SETTING_AI_ALLOWED_SCOPES,
        SETTING_AI_NOTICE_TEXT,
        SETTING_AI_FEEDBACK_EMAIL,
        SETTING_AI_MONTHLY_LIMIT,
        SETTING_AI_LIMIT_METRIC,
        SETTING_AI_LIMIT_VALUE,
        SETTING_AI_PROVIDER_LIMITS,
        SETTING_AI_NAME,
        SETTING_AI_AVATAR,
        SETTING_AI_FALLBACK_ORDER,
        SETTING_AI_FALLBACK_MODELS,
        SETTING_AI_EMAIL_BATCH_LIMIT,
    ]
    raw = _read_settings_map(keys)
    provider = (raw.get(SETTING_AI_PROVIDER) or 'groq').strip().lower()
    if provider not in AI_PROVIDERS:
        provider = 'groq'
    prov_meta = AI_PROVIDERS[provider]

    model = (raw.get(SETTING_AI_MODEL) or '').strip() or prov_meta['default_model']
    custom_base_url = (raw.get(SETTING_AI_CUSTOM_BASE_URL) or '').strip()
    access_mode = (raw.get(SETTING_AI_ACCESS_MODE) or 'read_write').strip()
    if access_mode not in AI_ACCESS_MODES:
        access_mode = 'read_write'
    allowed_scopes = parse_allowed_scopes(raw.get(SETTING_AI_ALLOWED_SCOPES))
    notice_text = (raw.get(SETTING_AI_NOTICE_TEXT) or '').strip()
    feedback_email = (raw.get(SETTING_AI_FEEDBACK_EMAIL) or '').strip()
    assistant_name = (raw.get(SETTING_AI_NAME) or '').strip()
    assistant_avatar = (raw.get(SETTING_AI_AVATAR) or '').strip()
    fallback_order = [
        p.strip().lower()
        for p in (raw.get(SETTING_AI_FALLBACK_ORDER) or '').split(',')
        if p.strip().lower() in AI_PROVIDERS
    ]
    try:
        parsed_fb_models = json.loads(raw.get(SETTING_AI_FALLBACK_MODELS) or '{}')
        fallback_models = parsed_fb_models if isinstance(parsed_fb_models, dict) else {}
    except Exception:
        fallback_models = {}
    try:
        parsed_plimits = json.loads(raw.get(SETTING_AI_PROVIDER_LIMITS) or '{}')
        provider_limits = parsed_plimits if isinstance(parsed_plimits, dict) else {}
    except Exception:
        provider_limits = {}
    limit_metric = (raw.get(SETTING_AI_LIMIT_METRIC) or 'tpd').strip().lower()
    if limit_metric not in AI_LIMIT_METRICS:
        limit_metric = 'tpd'
    try:
        limit_value = max(0, int(raw.get(SETTING_AI_LIMIT_VALUE) or raw.get(SETTING_AI_MONTHLY_LIMIT) or 0))
    except (TypeError, ValueError):
        limit_value = 0

    try:
        email_batch_limit = max(1, min(200, int(raw.get(SETTING_AI_EMAIL_BATCH_LIMIT) or 20)))
    except (TypeError, ValueError):
        email_batch_limit = 20

    plain_keys = load_encrypted_api_keys(raw.get(SETTING_AI_API_KEYS, ''))
    active_key = plain_keys.get(provider, '')
    if provider == 'custom':
        configured = bool(custom_base_url and model)
    else:
        configured = bool(active_key and model)

    result: dict[str, Any] = {
        'provider': provider,
        'model': model,
        'custom_base_url': custom_base_url,
        'access_mode': access_mode,
        'allowed_scopes': allowed_scopes,
        'notice_text': notice_text,
        'feedback_email': feedback_email,
        'assistant_name': assistant_name,
        'assistant_avatar': assistant_avatar,
        'limit_metric': limit_metric,
        'limit_value': limit_value,
        'email_batch_limit': email_batch_limit,
        'provider_limits': provider_limits,
        'fallback_order': fallback_order,
        'fallback_models': fallback_models,
        'configured': configured,
        'provider_key_set': {p: bool(plain_keys.get(p)) for p in AI_PROVIDERS},
    }
    if include_secrets:
        result['api_key'] = active_key
        result['all_api_keys'] = plain_keys
    return result


def get_provider_chain(cfg: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Return ordered list of (provider, model, api_key) starting with primary, then fallbacks."""
    all_keys = cfg.get('all_api_keys') or {}
    primary = cfg['provider']
    chain: list[tuple[str, str, str]] = []
    seen: set[str] = set()

    def _add(prov: str, mdl: str) -> None:
        if prov in seen or prov not in AI_PROVIDERS:
            return
        key = all_keys.get(prov, '')
        if prov == 'custom':
            if not (cfg.get('custom_base_url') and mdl):
                return
        elif not (key and mdl):
            return
        seen.add(prov)
        chain.append((prov, mdl, key))

    _add(primary, cfg.get('model') or AI_PROVIDERS[primary]['default_model'])
    fb_models = cfg.get('fallback_models') or {}
    for fb in cfg.get('fallback_order') or []:
        fb_model = (fb_models.get(fb) or '').strip() or AI_PROVIDERS[fb]['default_model']
        _add(fb, fb_model)
    return chain


def _usage_window_keys() -> tuple[str, str, str]:
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    return now.strftime('%Y-%m-%dT%H:%M'), now.strftime('%Y-%m-%d'), now.strftime('%Y-%m')


def _extract_window_counts(bucket_map: dict[str, Any], min_key: str, day_key: str, month_key: str) -> dict[str, int]:
    m_cur = bucket_map.get('minute') if isinstance(bucket_map.get('minute'), dict) and bucket_map['minute'].get('key') == min_key else {}
    d_cur = bucket_map.get('day') if isinstance(bucket_map.get('day'), dict) and bucket_map['day'].get('key') == day_key else {}
    mo_cur = bucket_map.get('month') if isinstance(bucket_map.get('month'), dict) and bucket_map['month'].get('key') == month_key else {}
    return {
        'minute_tokens': int(m_cur.get('tokens') or 0),
        'minute_requests': int(m_cur.get('requests') or 0),
        'day_tokens': int(d_cur.get('tokens') or 0),
        'day_requests': int(d_cur.get('requests') or 0),
        'month_tokens': int(mo_cur.get('tokens') or 0),
        'month_requests': int(mo_cur.get('requests') or 0),
    }


def _metric_value(counts: dict[str, int], metric: str) -> int:
    return {
        'tpd': counts['day_tokens'],
        'rpd': counts['day_requests'],
        'tpm': counts['minute_tokens'],
        'rpm': counts['minute_requests'],
        'monthly_tokens': counts['month_tokens'],
    }.get(metric, counts['day_tokens'])


def get_ai_usage_stats(
    limit_metric: Optional[str] = None,
    limit_value: Optional[int] = None,
) -> dict[str, Any]:
    """Return minute/day/month usage counters (global + per provider) for the selected metric."""
    min_key, day_key, month_key = _usage_window_keys()
    raw = _read_settings_map([
        SETTING_AI_USAGE_STATS,
        SETTING_AI_LIMIT_METRIC,
        SETTING_AI_LIMIT_VALUE,
        SETTING_AI_MONTHLY_LIMIT,
        SETTING_AI_PROVIDER_LIMITS,
    ])
    metric = (limit_metric or raw.get(SETTING_AI_LIMIT_METRIC) or 'tpd').strip().lower()
    if metric not in AI_LIMIT_METRICS:
        metric = 'tpd'
    if limit_value is None:
        try:
            limit_value = max(0, int(raw.get(SETTING_AI_LIMIT_VALUE) or raw.get(SETTING_AI_MONTHLY_LIMIT) or 0))
        except (TypeError, ValueError):
            limit_value = 0

    stats_map: dict[str, Any] = {}
    try:
        parsed = json.loads(raw.get(SETTING_AI_USAGE_STATS) or '{}')
        if isinstance(parsed, dict):
            stats_map = parsed
    except Exception:
        stats_map = {}

    counts = _extract_window_counts(stats_map, min_key, day_key, month_key)
    current_value = _metric_value(counts, metric)
    percent = min(100, round((current_value / limit_value) * 100, 1)) if limit_value > 0 else 0

    try:
        plimits = json.loads(raw.get(SETTING_AI_PROVIDER_LIMITS) or '{}')
        if not isinstance(plimits, dict):
            plimits = {}
    except Exception:
        plimits = {}

    raw_by_prov = stats_map.get('by_provider') if isinstance(stats_map.get('by_provider'), dict) else {}
    by_provider: dict[str, dict[str, Any]] = {}
    for pkey in AI_PROVIDERS:
        pdata = raw_by_prov.get(pkey) if isinstance(raw_by_prov.get(pkey), dict) else {}
        pcounts = _extract_window_counts(pdata, min_key, day_key, month_key)
        pl_cfg = plimits.get(pkey) if isinstance(plimits.get(pkey), dict) else {}
        p_metric = str(pl_cfg.get('metric') or metric).strip().lower()
        if p_metric not in AI_LIMIT_METRICS:
            p_metric = metric
        try:
            p_limit = max(0, int(pl_cfg.get('value') if 'value' in pl_cfg else limit_value))
        except (TypeError, ValueError):
            p_limit = limit_value
        p_val = _metric_value(pcounts, p_metric)
        p_pct = min(100, round((p_val / p_limit) * 100, 1)) if p_limit > 0 else 0
        by_provider[pkey] = {
            **pcounts,
            'metric': p_metric,
            'limit_value': p_limit,
            'current_value': p_val,
            'percent': p_pct,
        }

    return {
        'metric': metric,
        'limit_value': limit_value,
        'current_value': current_value,
        'percent': percent,
        'day': day_key,
        'month': month_key,
        'by_provider': by_provider,
        **counts,
    }


def _bump_window_buckets(
    prev_map: dict[str, Any],
    tok: int,
    min_key: str,
    day_key: str,
    month_key: str,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for bucket, key in (('minute', min_key), ('day', day_key), ('month', month_key)):
        prev = prev_map.get(bucket) if isinstance(prev_map.get(bucket), dict) and prev_map[bucket].get('key') == key else {}
        out[bucket] = {
            'key': key,
            'tokens': int(prev.get('tokens') or 0) + tok,
            'requests': int(prev.get('requests') or 0) + 1,
        }
    return out


def record_ai_usage(
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    provider: str = '',
) -> None:
    """Persist token & request usage across minute, day, and month windows (global + per provider)."""
    from app import db
    from app.utils.bot_protection import upsert_setting

    min_key, day_key, month_key = _usage_window_keys()
    raw = _read_settings_map([SETTING_AI_USAGE_STATS]).get(SETTING_AI_USAGE_STATS, '')
    try:
        data = json.loads(raw) if raw else {}
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}

    tok = max(0, int(total_tokens or (prompt_tokens + completion_tokens) or 0))
    updated = _bump_window_buckets(data, tok, min_key, day_key, month_key)
    prev_by_prov = data.get('by_provider') if isinstance(data.get('by_provider'), dict) else {}
    by_prov = dict(prev_by_prov)
    if provider and provider in AI_PROVIDERS:
        prev_p = prev_by_prov.get(provider) if isinstance(prev_by_prov.get(provider), dict) else {}
        by_prov[provider] = _bump_window_buckets(prev_p, tok, min_key, day_key, month_key)
    updated['by_provider'] = by_prov

    upsert_setting(SETTING_AI_USAGE_STATS, json.dumps(updated), 'KI-Verbrauchsstatistik')
    db.session.commit()


def reset_ai_usage_stats() -> None:
    from app import db
    from app.utils.bot_protection import upsert_setting

    upsert_setting(SETTING_AI_USAGE_STATS, '{}', 'Monatlicher KI-Token-Verbrauch')
    db.session.commit()


def _to_openai_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            'type': 'function',
            'function': {
                'name': t['name'],
                'description': t['description'],
                'parameters': t['parameters'],
            },
        }
        for t in tools
    ]


def _to_anthropic_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            'name': t['name'],
            'description': t['description'],
            'input_schema': t['parameters'],
        }
        for t in tools
    ]


def _safe_json_loads(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw or not isinstance(raw, str):
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def chat_completion(
    provider: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: Optional[list[dict[str, Any]]] = None,
    base_url: Optional[str] = None,
    timeout: float = 30.0,
) -> ProviderResponse:
    """Execute a chat completion with optional tool calling across providers."""
    meta = AI_PROVIDERS.get(provider)
    if not meta:
        raise ValueError(f'Unsupported AI provider: {provider}')

    tools = tools or []
    if meta['sdk'] == 'anthropic':
        import anthropic

        client = anthropic.Anthropic(api_key=api_key, timeout=timeout)
        system_parts: list[str] = []
        anth_messages: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get('role')
            content = msg.get('content', '')
            if role == 'system':
                if isinstance(content, str) and content.strip():
                    system_parts.append(content.strip())
            elif role in ('user', 'assistant'):
                if isinstance(content, list):
                    anth_messages.append({'role': role, 'content': content})
                else:
                    anth_messages.append({'role': role, 'content': str(content or '')})
            elif role == 'tool':
                anth_messages.append({
                    'role': 'user',
                    'content': [{
                        'type': 'tool_result',
                        'tool_use_id': msg.get('tool_call_id', ''),
                        'content': str(content or ''),
                    }],
                })

        kwargs: dict[str, Any] = {
            'model': model,
            'max_tokens': 1024,
            'messages': anth_messages,
        }
        if system_parts:
            kwargs['system'] = '\n\n'.join(system_parts)
        if tools:
            kwargs['tools'] = _to_anthropic_tools(tools)

        resp = client.messages.create(**kwargs)
        text_chunks: list[str] = []
        calls: list[ToolCall] = []
        for block in getattr(resp, 'content', []) or []:
            btype = getattr(block, 'type', None)
            if btype == 'text':
                text_chunks.append(getattr(block, 'text', '') or '')
            elif btype == 'tool_use':
                calls.append(ToolCall(
                    id=getattr(block, 'id', '') or '',
                    name=getattr(block, 'name', '') or '',
                    arguments=dict(getattr(block, 'input', None) or {}),
                ))
        usage = getattr(resp, 'usage', None)
        in_tok = int(getattr(usage, 'input_tokens', 0) or 0) if usage else 0
        out_tok = int(getattr(usage, 'output_tokens', 0) or 0) if usage else 0
        return ProviderResponse(
            text='\n'.join(c for c in text_chunks if c).strip(),
            tool_calls=calls,
            prompt_tokens=in_tok,
            completion_tokens=out_tok,
            total_tokens=in_tok + out_tok,
        )

    # OpenAI-compatible path (groq, gemini, mistral, openai, custom)
    import openai

    resolved_base_url = (base_url or '').strip() if provider == 'custom' else meta.get('base_url')
    effective_key = api_key or ('local-custom-key' if provider == 'custom' else '')
    client_kwargs: dict[str, Any] = {'api_key': effective_key, 'timeout': timeout}
    if resolved_base_url:
        client_kwargs['base_url'] = resolved_base_url

    client = openai.OpenAI(**client_kwargs)
    req_kwargs: dict[str, Any] = {
        'model': model,
        'messages': messages,
        'temperature': 0.2,
        'max_tokens': 1024,
    }
    if tools:
        req_kwargs['tools'] = _to_openai_tools(tools)
        req_kwargs['tool_choice'] = 'auto'

    resp = client.chat.completions.create(**req_kwargs)
    choice = resp.choices[0].message
    text = (getattr(choice, 'content', None) or '').strip()
    calls = []
    for tc in getattr(choice, 'tool_calls', None) or []:
        fn = getattr(tc, 'function', None)
        if not fn:
            continue
        calls.append(ToolCall(
            id=getattr(tc, 'id', '') or '',
            name=getattr(fn, 'name', '') or '',
            arguments=_safe_json_loads(getattr(fn, 'arguments', None)),
        ))
    usage = getattr(resp, 'usage', None)
    p_tok = int(getattr(usage, 'prompt_tokens', 0) or 0) if usage else 0
    c_tok = int(getattr(usage, 'completion_tokens', 0) or 0) if usage else 0
    t_tok = int(getattr(usage, 'total_tokens', 0) or (p_tok + c_tok)) if usage else 0
    return ProviderResponse(
        text=text,
        tool_calls=calls,
        prompt_tokens=p_tok,
        completion_tokens=c_tok,
        total_tokens=t_tok,
    )


def test_provider_connection(
    provider: str,
    api_key: str,
    model: str,
    base_url: Optional[str] = None,
) -> tuple[bool, str]:
    """Send a minimal prompt to verify credentials and model availability."""
    try:
        resp = chat_completion(
            provider=provider,
            api_key=api_key,
            model=model,
            messages=[{'role': 'user', 'content': 'Reply with OK.'}],
            tools=None,
            base_url=base_url,
            timeout=15.0,
        )
        return True, (resp.text or 'OK')[:120]
    except Exception as exc:
        return False, str(exc)[:240]


_NON_CHAT_MODEL_FRAGMENTS = (
    'whisper',
    'tts',
    'orpheus',
    'prompt-guard',
    'guard',
    'moderation',
    'embedding',
    'dall-e',
    'imagen',
    'veo',
    'audio',
)


def _filter_chat_models(model_ids: list[str], preferred_default: str = '') -> list[str]:
    filtered = [
        m for m in model_ids
        if not any(frag in m.lower() for frag in _NON_CHAT_MODEL_FRAGMENTS)
    ]
    result = sorted(set(filtered or model_ids))
    if preferred_default and preferred_default in result:
        result.remove(preferred_default)
        result.insert(0, preferred_default)
    return result


def list_provider_models(
    provider: str,
    api_key: str,
    base_url: Optional[str] = None,
    timeout: float = 15.0,
) -> tuple[bool, list[str], str]:
    """Fetch available chat model IDs from the provider using the configured SDK."""
    meta = AI_PROVIDERS.get(provider)
    if not meta:
        return False, [], f'Unsupported provider: {provider}'
    if meta.get('requires_key') and not (api_key or '').strip():
        return False, [], 'API key required'

    try:
        if meta['sdk'] == 'anthropic':
            import anthropic

            client = anthropic.Anthropic(api_key=api_key, timeout=timeout)
            page = client.models.list(limit=100)
            raw_ids = [m.id for m in (getattr(page, 'data', None) or []) if getattr(m, 'id', None)]
            return True, _filter_chat_models(raw_ids, meta.get('default_model', '')), ''

        import openai

        resolved_base_url = (base_url or '').strip() if provider == 'custom' else meta.get('base_url')
        effective_key = api_key or ('local-custom-key' if provider == 'custom' else '')
        client_kwargs: dict[str, Any] = {'api_key': effective_key, 'timeout': timeout}
        if resolved_base_url:
            client_kwargs['base_url'] = resolved_base_url
        client = openai.OpenAI(**client_kwargs)
        page = client.models.list()
        raw_ids = [m.id for m in (getattr(page, 'data', None) or []) if getattr(m, 'id', None)]
        return True, _filter_chat_models(raw_ids, meta.get('default_model', '')), ''
    except Exception as exc:
        return False, [], str(exc)[:240]
