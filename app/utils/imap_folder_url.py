"""URL-sichere IMAP-Ordnernamen (Gmail: /, & in modified UTF-7)."""

from __future__ import annotations

from urllib.parse import quote, unquote

from werkzeug.routing import PathConverter


class ImapFolderConverter(PathConverter):
    """Kodiert Ordnernamen so, dass /, & usw. auch nach WSGI-%2F-Dekodierung matchen."""

    def to_python(self, value: str) -> str:
        return unquote(value or '')

    def to_url(self, value) -> str:
        return quote(str(value or ''), safe='')
