"""Sicheres Lesen und Aktualisieren von Schlüssel-Wert-Paaren in der Projekt-.env."""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Mapping

from flask import current_app, has_app_context

_ENV_LINE_RE = re.compile(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=')


def get_project_env_path() -> Path | None:
    """Gibt den Pfad zur Projekt-.env zurück (None im Testmodus)."""
    if has_app_context():
        if current_app.config.get('TESTING'):
            return None
        return Path(current_app.root_path).resolve().parent / '.env'
    return Path.cwd() / '.env'


def _format_env_value(value: str) -> str:
    raw = str(value if value is not None else '').replace('\r', '').replace('\n', '')
    if not raw:
        return ''
    if any(ch in raw for ch in (' ', '\t', '#', '"', "'", '$', '=', '\\')):
        escaped = raw.replace('\\', '\\\\').replace('"', '\\"')
        return f'"{escaped}"'
    return raw


def read_env_var(key: str, env_path: str | Path | None = None) -> str | None:
    """Liest einen Wert direkt aus der .env-Datei (Fallback: os.environ)."""
    path = Path(env_path) if env_path is not None else get_project_env_path()
    if path is not None and path.is_file():
        try:
            for line in path.read_text(encoding='utf-8').splitlines():
                m = _ENV_LINE_RE.match(line)
                if m and m.group(1) == key:
                    val = line.split('=', 1)[1].strip()
                    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                        val = val[1:-1]
                    return val
        except OSError as exc:
            logging.warning('Konnte .env nicht lesen (%s): %s', path, exc)
    return os.environ.get(key)


def update_env_vars(
    updates: Mapping[str, str],
    *,
    env_path: str | Path | None = None,
    create_if_missing: bool = False,
) -> bool:
    """Aktualisiert oder ergänzt Variablen in der .env-Datei unter Erhalt von Kommentaren."""
    if not updates:
        return False

    path = Path(env_path) if env_path is not None else get_project_env_path()
    if path is None:
        return False

    if not path.is_file():
        if not create_if_missing:
            return False
        lines: list[str] = []
    else:
        try:
            lines = path.read_text(encoding='utf-8').splitlines()
        except OSError as exc:
            logging.warning('Konnte .env nicht lesen (%s): %s', path, exc)
            return False

    str_updates = {str(k): str(v if v is not None else '') for k, v in updates.items()}
    seen: set[str] = set()
    new_lines: list[str] = []

    for line in lines:
        m = _ENV_LINE_RE.match(line)
        if m:
            key = m.group(1)
            if key in str_updates:
                new_lines.append(f'{key}={_format_env_value(str_updates[key])}')
                seen.add(key)
                continue
        new_lines.append(line)

    for key, value in str_updates.items():
        if key not in seen:
            new_lines.append(f'{key}={_format_env_value(value)}')

    content = '\n'.join(new_lines) + '\n'
    try:
        path.write_text(content, encoding='utf-8')
    except OSError as exc:
        logging.warning('Konnte .env nicht schreiben (%s): %s', path, exc)
        return False

    for key, value in str_updates.items():
        os.environ[key] = value
    return True
