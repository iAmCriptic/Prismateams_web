"""Canonical avatar helpers: deterministic initials, hashed colors, and fixed sizes."""

from __future__ import annotations

import re

AVATAR_SIZES: tuple[int, ...] = (24, 32, 40, 64)

# High-contrast accessible palette (>= 4.5:1 against #ffffff text).
AVATAR_PALETTE: tuple[str, ...] = (
    '#2563eb',  # blue
    '#4f46e5',  # indigo
    '#7c3aed',  # violet
    '#9333ea',  # purple
    '#c026d3',  # fuchsia
    '#db2777',  # pink
    '#dc2626',  # red
    '#d97706',  # amber-dark
    '#059669',  # emerald
    '#0d9488',  # teal
    '#0284c7',  # sky-dark
    '#475569',  # slate
)

_TRAILING_PARENS_RE = re.compile(r'\s*\([^)]*\)\s*$')


def normalize_avatar_size(size: int | str | None, default: int = 40) -> int:
    """Snap any requested size to the fixed avatar sizes (24, 32, 40, 64)."""
    try:
        val = int(size)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if val in AVATAR_SIZES:
        return val
    return min(AVATAR_SIZES, key=lambda s: abs(s - val))


def _clean_name(name: str | None) -> str:
    text = (name or '').strip()
    while len(text) >= 2 and text[0] in '"\'' and text[-1] == text[0]:
        text = text[1:-1].strip()
    stripped = _TRAILING_PARENS_RE.sub('', text).strip()
    return stripped or text


def avatar_initials(name: str | None) -> str:
    """Return two uppercase initials for a person or team name."""
    cleaned = _clean_name(name)
    if not cleaned:
        return '??'

    # If email address without display name, use local part
    if '@' in cleaned and ' ' not in cleaned:
        cleaned = cleaned.split('@', 1)[0]

    tokens = [t for t in re.split(r'\s+', cleaned) if any(c.isalnum() for c in t)]
    if len(tokens) >= 2:
        first = next((c for c in tokens[0] if c.isalnum()), tokens[0][0])
        last = next((c for c in tokens[-1] if c.isalnum()), tokens[-1][0])
        return f'{first}{last}'.upper()

    if len(tokens) == 1:
        sub = [p for p in re.split(r'[-_.]+', tokens[0]) if any(c.isalnum() for c in p)]
        if len(sub) >= 2:
            first = next((c for c in sub[0] if c.isalnum()), sub[0][0])
            last = next((c for c in sub[-1] if c.isalnum()), sub[-1][0])
            return f'{first}{last}'.upper()
        alnum = ''.join(c for c in tokens[0] if c.isalnum())
        if len(alnum) >= 2:
            return alnum[:2].upper()
        if len(alnum) == 1:
            return alnum[0].upper()
        return tokens[0][:2].upper()

    return '??'


def avatar_color(name: str | None) -> str:
    """Deterministically pick an avatar background color from a hash of the name."""
    key = _clean_name(name).lower()
    if not key:
        return AVATAR_PALETTE[0]
    # FNV-1a 32-bit hash (matches app/static/js/avatar.js)
    h = 2166136261
    for ch in key:
        h ^= ord(ch)
        h = (h * 16777619) & 0xFFFFFFFF
    return AVATAR_PALETTE[h % len(AVATAR_PALETTE)]
