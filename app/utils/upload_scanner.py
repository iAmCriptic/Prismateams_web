"""Upload-Virenscanner & Inhaltsprüfung (läuft ausschließlich beim Upload).

Kombiniert:
1. Optionalen ClamAV-Daemon-Scan (zINSTREAM über TCP oder Unix-Socket, ohne Subprozess).
2. Eingebaute Pure-Python-Prüfungen (immer aktiv):
   - EICAR-Standard-Signaturerkennung
   - ZIP-Bomb- / Dekompressions- & Zip-Slip-Prüfung (für ZIP & OOXML)
   - Bild-Integrität & Pixel-Limit (Decompression-Bomb-Schutz via Pillow)
   - Magic-Byte- / Disguised-Payload-Prüfung (bei strict_content_match=True)
"""
from __future__ import annotations

import logging
import os
import socket
import struct
import zipfile
from dataclasses import dataclass
from io import BytesIO
from typing import Optional

from flask import current_app, has_app_context

logger = logging.getLogger(__name__)

# Standard-EICAR-Antivirus-Testsignatur (Industriestandard zur Verifikation von Virenscannern)
EICAR_SIGNATURE = (
    b'X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*'
)

MAX_SCAN_HEURISTIC_BYTES = 2 * 1024 * 1024  # 2 MB Prefix für EICAR / Magic-Heuristik
MAX_ZIP_UNCOMPRESSED_BYTES = 500 * 1024 * 1024  # 500 MB Gesamtgröße entpackt
MAX_ZIP_COMPRESSION_RATIO = 100.0
MAX_ZIP_ENTRIES = 10_000
MAX_IMAGE_PIXELS = 50_000_000
CLAMAV_CHUNK_SIZE = 32 * 1024

_RASTER_IMAGE_EXTS = frozenset({'png', 'jpg', 'jpeg', 'gif', 'webp'})
_ZIP_OFFICE_EXTS = frozenset({'docx', 'xlsx', 'pptx', 'odt', 'ods', 'odp'})
_OLE2_OFFICE_EXTS = frozenset({'doc', 'xls', 'ppt'})

# Signaturen offensichtlich getarnter ausführbarer / aktiver Dateien
_EXECUTABLE_PREFIXES = (
    b'MZ',           # Windows PE / DOS Executable
    b'\x7fELF',      # Linux ELF Executable
    b'\xfe\xed\xfa\xce',  # Mach-O 32-bit BE
    b'\xfe\xed\xfa\xcf',  # Mach-O 64-bit BE
    b'\xce\xfa\xed\xfe',  # Mach-O 32-bit LE
    b'\xcf\xfa\xed\xfe',  # Mach-O 64-bit LE
    b'\xca\xfe\xba\xbe',  # Mach-O Universal / Java Class
    b'#!/',          # Unix Shell / Script Shebang
)

_ACTIVE_WEB_MARKERS = (
    b'<script',
    b'<html',
    b'<!doctype html',
    b'<svg',
    b'<?php',
)


@dataclass
class UploadScanResult:
    """Ergebnis eines Upload-Scans."""

    clean: bool
    threat: Optional[str] = None
    reason: Optional[str] = None
    engine: str = 'python'


def _cfg(key: str, default):
    if has_app_context() and key in current_app.config:
        val = current_app.config.get(key)
        if val is not None:
            return val
    return os.environ.get(key, default)


def _cfg_bool(key: str, default: bool) -> bool:
    val = _cfg(key, default)
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ('1', 'true', 'yes', 'on')


def _extract_ext(filename: Optional[str]) -> str:
    name = (filename or '').rsplit('/', 1)[-1].rsplit('\\', 1)[-1]
    if '.' not in name:
        return ''
    return name.rsplit('.', 1)[-1].strip().lower()


def _reset_stream(stream) -> None:
    try:
        stream.seek(0)
    except Exception:
        pass


def _scan_with_clamav(stream) -> Optional[UploadScanResult]:
    """Sendet den Stream per ClamAV-zINSTREAM-Protokoll an clamd.

    Gibt None zurück, wenn kein ClamAV konfiguriert ist.
    """
    clam_socket = str(_cfg('CLAMAV_SOCKET', '') or '').strip()
    clam_host = str(_cfg('CLAMAV_HOST', '') or '').strip()
    if not clam_socket and not clam_host:
        return None

    try:
        clam_port = int(_cfg('CLAMAV_PORT', 3310) or 3310)
    except (TypeError, ValueError):
        clam_port = 3310
    try:
        timeout = float(_cfg('CLAMAV_TIMEOUT', 15.0) or 15.0)
    except (TypeError, ValueError):
        timeout = 15.0
    fail_closed = _cfg_bool('UPLOAD_SCANNER_FAIL_CLOSED', False)

    _reset_stream(stream)
    sock = None
    try:
        if clam_socket and hasattr(socket, 'AF_UNIX'):
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            sock.connect(clam_socket)
        else:
            sock = socket.create_connection((clam_host, clam_port), timeout=timeout)
            sock.settimeout(timeout)

        sock.sendall(b'zINSTREAM\0')
        while True:
            chunk = stream.read(CLAMAV_CHUNK_SIZE)
            if not chunk:
                break
            sock.sendall(struct.pack('!I', len(chunk)) + chunk)
        sock.sendall(struct.pack('!I', 0))

        response_chunks = []
        while True:
            data = sock.recv(4096)
            if not data:
                break
            response_chunks.append(data)
            if b'\0' in data or b'\n' in data:
                break
        raw_resp = b''.join(response_chunks).replace(b'\0', b'').decode('utf-8', errors='replace').strip()
    except Exception as exc:
        logger.warning('ClamAV-Upload-Scan nicht erreichbar: %s', exc)
        if fail_closed:
            return UploadScanResult(
                clean=False,
                threat='SCANNER_UNAVAILABLE',
                reason='Virenscanner ist derzeit nicht erreichbar. Upload wurde sicherheitshalber abgelehnt.',
                engine='clamav',
            )
        return None
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
        _reset_stream(stream)

    # Typische Antworten: "stream: OK" oder "stream: Eicar-Signature FOUND"
    if raw_resp.endswith('OK'):
        return UploadScanResult(clean=True, engine='clamav')
    if 'FOUND' in raw_resp:
        threat = raw_resp
        if ':' in threat:
            threat = threat.split(':', 1)[1].strip()
        if threat.endswith('FOUND'):
            threat = threat[:-5].strip()
        logger.warning('ClamAV hat Bedrohung im Upload erkannt: %s', threat)
        return UploadScanResult(
            clean=False,
            threat=threat or 'MALWARE',
            reason=f'Sicherheitsprüfung fehlgeschlagen: Schädliche Datei erkannt ({threat or "Malware"}).',
            engine='clamav',
        )

    logger.warning('Unerwartete ClamAV-Antwort: %s', raw_resp)
    if fail_closed:
        return UploadScanResult(
            clean=False,
            threat='SCANNER_ERROR',
            reason='Virenprüfung lieferte ein ungültiges Ergebnis.',
            engine='clamav',
        )
    return None


def _check_zip_safety(stream) -> Optional[UploadScanResult]:
    """Prüft ZIP/OOXML-Archive auf ZIP-Bomben und Zip-Slip-Pfade."""
    _reset_stream(stream)
    try:
        with zipfile.ZipFile(stream, 'r') as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                return UploadScanResult(
                    clean=False,
                    threat='ZIP_BOMB_ENTRIES',
                    reason='Archiv enthält zu viele Einträge und wurde aus Sicherheitsgründen abgelehnt.',
                    engine='python',
                )
            total_uncompressed = 0
            total_compressed = 0
            for info in infos:
                member_name = (info.filename or '').replace('\\', '/')
                if member_name.startswith('/') or '..' in member_name.split('/'):
                    return UploadScanResult(
                        clean=False,
                        threat='ZIP_SLIP',
                        reason='Archiv enthält unzulässige Dateipfade.',
                        engine='python',
                    )
                total_uncompressed += max(0, int(info.file_size or 0))
                total_compressed += max(0, int(info.compress_size or 0))
                if total_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
                    return UploadScanResult(
                        clean=False,
                        threat='ZIP_BOMB_SIZE',
                        reason='Archiv überschreitet die maximal zulässige entpackte Größe.',
                        engine='python',
                    )
            if total_uncompressed > 10 * 1024 * 1024 and total_compressed > 0:
                ratio = total_uncompressed / float(total_compressed)
                if ratio > MAX_ZIP_COMPRESSION_RATIO:
                    return UploadScanResult(
                        clean=False,
                        threat='ZIP_BOMB_RATIO',
                        reason='Verdächtiges Kompressionsverhältnis (ZIP-Bombe) erkannt.',
                        engine='python',
                    )
    except zipfile.BadZipFile:
        return None
    except Exception:
        return None
    finally:
        _reset_stream(stream)
    return None


def _verify_image_stream(stream) -> Optional[UploadScanResult]:
    """Prüft, ob der Stream ein echtes, sicheres Rasterbild innerhalb des Pixel-Limits ist."""
    from PIL import Image

    _reset_stream(stream)
    try:
        raw = stream.read()
        _reset_stream(stream)
        with Image.open(BytesIO(raw)) as img:
            width, height = img.size
            if width <= 0 or height <= 0 or (width * height) > MAX_IMAGE_PIXELS:
                return UploadScanResult(
                    clean=False,
                    threat='IMAGE_BOMB',
                    reason='Bildauflösung ist ungültig oder überschreitet das Sicherheitslimit.',
                    engine='python',
                )
            img.verify()
    except Exception:
        return UploadScanResult(
            clean=False,
            threat='INVALID_IMAGE',
            reason='Die hochgeladene Datei ist kein gültiges Bild.',
            engine='python',
        )
    finally:
        _reset_stream(stream)
    return None


def _check_strict_content_match(head: bytes, ext: str, stream) -> Optional[UploadScanResult]:
    """Prüft Magic-Bytes gegen die erwartete Endung (verhindert getarnte Schadcode-Dateien)."""
    if not head:
        return None

    # Offensichtliche ausführbare Dateien unter harmlosen Dokument-/Medien-Endungen blocken
    if any(head.startswith(sig) for sig in _EXECUTABLE_PREFIXES):
        return UploadScanResult(
            clean=False,
            threat='DISGUISED_EXECUTABLE',
            reason='Ausführbare Datei unter unzulässiger Dateiendung erkannt.',
            engine='python',
        )

    # Getarntes HTML/SVG/PHP unter Nicht-Text-Endungen blocken
    if ext not in ('txt', 'md', 'csv'):
        head_lower = head[:4096].lstrip().lower()
        if any(marker in head_lower for marker in _ACTIVE_WEB_MARKERS):
            return UploadScanResult(
                clean=False,
                threat='DISGUISED_ACTIVE_CONTENT',
                reason='Aktiver Web-/Skriptinhalt unter unzulässiger Dateiendung erkannt.',
                engine='python',
            )

    if ext == 'pdf':
        if not head.lstrip().startswith(b'%PDF-'):
            return UploadScanResult(
                clean=False,
                threat='INVALID_PDF_MAGIC',
                reason='Die Datei besitzt keine gültige PDF-Signatur.',
                engine='python',
            )
    elif ext in _RASTER_IMAGE_EXTS:
        img_err = _verify_image_stream(stream)
        if img_err is not None:
            return img_err
    elif ext in _ZIP_OFFICE_EXTS:
        if not head.startswith((b'PK\x03\x04', b'PK\x05\x06', b'PK\x07\x08')):
            return UploadScanResult(
                clean=False,
                threat='INVALID_OFFICE_MAGIC',
                reason='Die Office-Datei besitzt keine gültige Dateisignatur.',
                engine='python',
            )
    elif ext in _OLE2_OFFICE_EXTS:
        if not head.startswith((b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1', b'{\\rtf')):
            return UploadScanResult(
                clean=False,
                threat='INVALID_OFFICE_MAGIC',
                reason='Die Office-Datei besitzt keine gültige Dateisignatur.',
                engine='python',
            )

    return None


def scan_uploaded_file(
    file_storage,
    filename: Optional[str] = None,
    *,
    strict_content_match: bool = False,
    require_image: bool = False,
) -> UploadScanResult:
    """Scannt einen Werkzeug-FileStorage-Upload vor dem Speichern.

    Läuft ausschließlich beim Upload. Setzt den Stream am Ende immer auf Position 0 zurück.
    """
    if not _cfg_bool('UPLOAD_SCANNER_ENABLED', True):
        return UploadScanResult(clean=True, engine='disabled')

    stream = getattr(file_storage, 'stream', file_storage)
    fname = filename or getattr(file_storage, 'filename', '') or ''
    ext = _extract_ext(fname)

    try:
        # 1. Prefix lesen für EICAR & Magic-Bytes
        _reset_stream(stream)
        head = stream.read(MAX_SCAN_HEURISTIC_BYTES)
        _reset_stream(stream)

        if EICAR_SIGNATURE in head:
            logger.warning('Upload-Scanner hat EICAR-Testsignatur erkannt (Datei: %s)', fname)
            return UploadScanResult(
                clean=False,
                threat='EICAR-Test-Signature',
                reason='Sicherheitsprüfung fehlgeschlagen: Schädliche Datei erkannt (EICAR-Test-Signature).',
                engine='python',
            )

        # 2. ZIP-/OOXML-Bomben- & Zip-Slip-Prüfung (für alle Uploads mit ZIP-Header)
        if head.startswith(b'PK\x03\x04'):
            zip_err = _check_zip_safety(stream)
            if zip_err is not None:
                return zip_err

        # 3. Bild-Prüfung falls explizit als Bild erwartet
        if require_image:
            img_err = _verify_image_stream(stream)
            if img_err is not None:
                return img_err

        # 4. Strikte Magic-Byte-/Inhaltsprüfung (z. B. Buchungsformulare)
        if strict_content_match:
            strict_err = _check_strict_content_match(head, ext, stream)
            if strict_err is not None:
                return strict_err

        # 5. Optionaler ClamAV-Daemon-Scan (wenn CLAMAV_HOST oder CLAMAV_SOCKET gesetzt)
        clam_res = _scan_with_clamav(stream)
        if clam_res is not None:
            return clam_res

        return UploadScanResult(clean=True, engine='python')
    finally:
        _reset_stream(stream)


def matches_safe_inline_magic(file_path: str, mime: str) -> bool:
    """Prüft Magic-Bytes auf Disk, bevor eine Datei inline (ohne Download-Zwang) ausgeliefert wird."""
    if not file_path or not os.path.isfile(file_path):
        return False
    mime_clean = (mime or '').split(';', 1)[0].strip().lower()
    try:
        with open(file_path, 'rb') as fh:
            head = fh.read(32)
    except OSError:
        return False

    if mime_clean == 'application/pdf':
        return head.lstrip().startswith(b'%PDF-')
    if mime_clean == 'image/png':
        return head.startswith(b'\x89PNG\r\n\x1a\n')
    if mime_clean in ('image/jpeg', 'image/jpg'):
        return head.startswith(b'\xff\xd8\xff')
    if mime_clean == 'image/gif':
        return head.startswith((b'GIF87a', b'GIF89a'))
    if mime_clean == 'image/webp':
        return len(head) >= 12 and head[:4] == b'RIFF' and head[8:12] == b'WEBP'
    return False
