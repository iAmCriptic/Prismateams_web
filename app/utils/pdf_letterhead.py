"""Zentrale Hilfsfunktionen für den optionalen Portal-Briefkopf auf Seite 1 von PDFs."""

from __future__ import annotations

import json
import os
from typing import Any, Optional
from xml.sax.saxutils import escape as _xml_escape

from flask import current_app, has_app_context
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm, mm
from reportlab.lib.utils import ImageReader
from reportlab.platypus import Image, Paragraph, Spacer, Table, TableStyle

PDF_LETTERHEAD_MODULES: tuple[tuple[str, str, str], ...] = (
    ('module_inventory', 'bi-box-seam', 'settings.admin.admin_modules.module_inventory'),
    ('module_events', 'bi-calendar2-week', 'settings.admin.admin_modules.module_events'),
    ('module_helpers', 'bi-people-fill', 'settings.admin.admin_modules.module_helpers'),
    ('module_booking', 'bi-calendar-check', 'settings.admin.admin_modules.module_booking'),
    ('module_booking_personal', 'bi-person-badge', 'settings.admin.admin_modules.module_booking_personal'),
    ('module_duty_roster', 'bi-calendar3', 'settings.admin.admin_modules.module_duty_roster'),
    ('module_email', 'bi-envelope', 'settings.admin.admin_modules.module_email'),
    ('module_protocols', 'bi-journal-richtext', 'settings.admin.admin_modules.module_protocols'),
    ('module_assessment', 'bi-clipboard2-check', 'settings.admin.admin_modules.module_assessment'),
    ('module_music', 'bi-music-note-beamed', 'settings.admin.admin_modules.module_music'),
    ('module_keys', 'bi-building-lock', 'settings.admin.admin_modules.module_keys'),
)

LETTERHEAD_CONFIG_KEY = 'portal_letterhead_config'
_TRUTHY = {'true', '1', 'on', 'yes'}

DEFAULT_LETTERHEAD_CONFIG: dict[str, Any] = {
    'mode': 'editor',  # 'editor' | 'image'
    'logo_filename': '',
    'logo_position': 'right',  # 'right' | 'left'
    'logo_width_mm': 55,
    'headline': '',
    'body_text': '',
    'text_align': 'right',  # 'right' | 'left'
    'sender_line': '',
}


def letterhead_setting_key(module_key: str) -> str:
    """SystemSettings-Schlüssel für die PDF-Briefkopf-Aktivierung eines Moduls."""
    return f'pdf_letterhead_{module_key}'


def _get_setting_value(key: str) -> Optional[str]:
    if not has_app_context():
        return None
    try:
        from app.utils.system_settings_cache import get_cached_system_setting

        val = get_cached_system_setting(key)
        if val is not None:
            return str(val)
    except Exception:
        pass
    try:
        from app.models.settings import SystemSettings

        row = SystemSettings.query.filter_by(key=key).first()
        return row.value if row and row.value is not None else None
    except Exception:
        return None


def _resolve_system_upload_path(filename: Optional[str]) -> Optional[str]:
    if not filename or not filename.strip() or not has_app_context():
        return None
    try:
        project_root = os.path.dirname(current_app.root_path)
        upload_folder = current_app.config.get('UPLOAD_FOLDER', 'uploads')
        path = os.path.join(project_root, upload_folder, 'system', filename.strip())
        if os.path.isfile(path):
            return path
    except Exception:
        pass
    return None


def get_portal_letterhead_filename() -> Optional[str]:
    """Dateiname des hinterlegten Portal-Briefkopf-Bildes oder None."""
    val = _get_setting_value('portal_letterhead')
    if val and val.strip():
        return val.strip()
    return None


def get_portal_letterhead_path() -> Optional[str]:
    """Absoluter Dateipfad zum hinterlegten Briefkopf-Bild, falls vorhanden."""
    return _resolve_system_upload_path(get_portal_letterhead_filename())


def get_letterhead_config() -> dict[str, Any]:
    """Lädt die strukturierte DIN-5008-Briefkopf-Konfiguration mit sinnvollen Defaults."""
    cfg = dict(DEFAULT_LETTERHEAD_CONFIG)
    raw = _get_setting_value(LETTERHEAD_CONFIG_KEY)
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                for key in cfg:
                    if key in parsed and parsed[key] is not None:
                        cfg[key] = parsed[key]
        except Exception:
            pass
    elif get_portal_letterhead_path():
        cfg['mode'] = 'image'

    if cfg.get('mode') not in ('editor', 'image'):
        cfg['mode'] = 'editor'
    if cfg.get('logo_position') not in ('left', 'right'):
        cfg['logo_position'] = 'right'
    if cfg.get('text_align') not in ('left', 'right'):
        cfg['text_align'] = 'right'
    try:
        cfg['logo_width_mm'] = max(20, min(90, int(cfg.get('logo_width_mm') or 55)))
    except (TypeError, ValueError):
        cfg['logo_width_mm'] = 55
    return cfg


def get_letterhead_logo_path(cfg: Optional[dict[str, Any]] = None) -> Optional[str]:
    """Absoluter Dateipfad zum Briefkopf-Logo aus dem Editor, falls vorhanden."""
    cfg = cfg or get_letterhead_config()
    return _resolve_system_upload_path(cfg.get('logo_filename'))


def is_letterhead_configured() -> bool:
    """Prüft, ob ein Briefkopf (Editor oder Bild) eingerichtet ist."""
    cfg = get_letterhead_config()
    if cfg['mode'] == 'image':
        return bool(get_portal_letterhead_path())
    return bool(
        get_letterhead_logo_path(cfg)
        or (cfg.get('headline') or '').strip()
        or (cfg.get('body_text') or '').strip()
        or (cfg.get('sender_line') or '').strip()
    )


def is_pdf_letterhead_enabled(module_key: Optional[str]) -> bool:
    """Prüft, ob für das gegebene Modul der Briefkopf auf Seite 1 aktiviert ist."""
    if not module_key:
        return False
    val = _get_setting_value(letterhead_setting_key(module_key))
    if val is None:
        return False
    return val.strip().lower() in _TRUTHY


def should_render_pdf_letterhead(module_key: Optional[str]) -> bool:
    """True, wenn für das Modul aktiviert und ein Briefkopf konfiguriert ist."""
    if not is_pdf_letterhead_enabled(module_key):
        return False
    return is_letterhead_configured()


def build_image_letterhead_flowables(
    letterhead_path: str,
    usable_width: float,
    max_height: float,
) -> list:
    """Erstellt ReportLab-Flowables für ein hochgeladenes Briefkopf-Gesamtbild."""
    try:
        img_w, img_h = ImageReader(letterhead_path).getSize()
        if not img_w or not img_h:
            return []
        target_h = usable_width * (float(img_h) / float(img_w))
        if max_height > 0 and target_h > max_height:
            target_h = max_height
        img = Image(
            letterhead_path,
            width=usable_width,
            height=target_h,
            kind='proportional',
        )
        return [img, Spacer(1, 0.3 * cm)]
    except Exception:
        return []


def build_editor_letterhead_flowables(
    cfg: dict[str, Any],
    usable_width: float,
) -> list:
    """Erstellt ReportLab-Flowables aus der DIN-5008-Briefkopf-Konfiguration."""
    from app.utils.pdf_generator import PDF_COLORS

    logo_pos = cfg.get('logo_position', 'right')
    text_align = TA_RIGHT if cfg.get('text_align', 'right') == 'right' else TA_LEFT

    headline_style = ParagraphStyle(
        'LetterheadHeadline',
        fontName='Helvetica-Bold',
        fontSize=9.5,
        leading=12,
        alignment=text_align,
        textColor=PDF_COLORS['text'],
        spaceAfter=2,
    )
    body_style = ParagraphStyle(
        'LetterheadBody',
        fontName='Helvetica',
        fontSize=8.5,
        leading=11,
        alignment=text_align,
        textColor=PDF_COLORS['text'],
    )
    sender_style = ParagraphStyle(
        'LetterheadSenderLine',
        fontName='Helvetica',
        fontSize=7.5,
        leading=10,
        alignment=TA_LEFT,
        textColor=PDF_COLORS['text_secondary'],
    )

    block_items: list = []
    logo_path = get_letterhead_logo_path(cfg)
    if logo_path:
        try:
            img_w, img_h = ImageReader(logo_path).getSize()
            if img_w and img_h:
                target_w = min(float(cfg.get('logo_width_mm', 55)) * mm, usable_width * 0.48)
                target_h = min(target_w * (float(img_h) / float(img_w)), 3.8 * cm)
                img = Image(logo_path, width=target_w, height=target_h, kind='proportional')
                img.hAlign = 'RIGHT' if logo_pos == 'right' else 'LEFT'
                block_items.append(img)
                block_items.append(Spacer(1, 0.2 * cm))
        except Exception:
            pass

    headline = (cfg.get('headline') or '').strip()
    if headline:
        block_items.append(Paragraph(_xml_escape(headline), headline_style))

    body_text = (cfg.get('body_text') or '').strip()
    if body_text:
        html_lines = '<br/>'.join(_xml_escape(line) for line in body_text.splitlines())
        block_items.append(Paragraph(html_lines, body_style))

    sender_line = (cfg.get('sender_line') or '').strip()
    sender_flow = Paragraph(_xml_escape(sender_line), sender_style) if sender_line else Spacer(1, 0.1 * cm)

    if not block_items and not sender_line:
        return []

    left_col_w = usable_width * 0.50
    right_col_w = usable_width - left_col_w

    if logo_pos == 'left':
        # Logo/Text links, Sichtfenster-Absenderzeile darunter links
        rows = []
        if block_items:
            rows.append([block_items])
        if sender_line:
            rows.append([sender_flow])
        tbl = Table(rows, colWidths=[usable_width])
        tbl.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
            ('TOPPADDING', (0, 0), (-1, -1), 2),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
        ]))
        return [tbl, Spacer(1, 0.35 * cm)]

    # Standard DIN 5008: Sichtfenster-Absenderzeile unten links, Logo+Text rechts
    tbl = Table(
        [[sender_flow, block_items or '']],
        colWidths=[left_col_w, right_col_w],
    )
    tbl.setStyle(TableStyle([
        ('VALIGN', (0, 0), (0, 0), 'BOTTOM'),
        ('VALIGN', (1, 0), (1, 0), 'TOP'),
        ('ALIGN', (0, 0), (0, 0), 'LEFT'),
        ('ALIGN', (1, 0), (1, 0), 'RIGHT'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ('TOPPADDING', (0, 0), (-1, -1), 0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
    ]))
    return [tbl, Spacer(1, 0.35 * cm)]


def prepend_pdf_letterhead(
    story: list,
    pagesize,
    left_margin: float,
    right_margin: float,
    module_key: Optional[str],
    *,
    top_margin: float = 1.5 * cm,
    force: bool = False,
) -> list:
    """Stellt den Briefkopf an den Anfang der Story (nur Seite 1), falls aktiviert."""
    if not force and not should_render_pdf_letterhead(module_key):
        return story
    if force and not is_letterhead_configured():
        return story

    usable_width = max(float(pagesize[0]) - float(left_margin) - float(right_margin), 4 * cm)
    cfg = get_letterhead_config()
    if cfg['mode'] == 'image':
        letterhead_path = get_portal_letterhead_path()
        if not letterhead_path:
            return story
        max_height = float(pagesize[1]) * 0.30
        flowables = build_image_letterhead_flowables(letterhead_path, usable_width, max_height)
    else:
        flowables = build_editor_letterhead_flowables(cfg, usable_width)

    if not flowables:
        return story

    # Auf A4-Hochformat den Inhaltsbeginn unterhalb des DIN-5008-Sichtfensters (ca. 95 mm ab Oberkante) halten
    if float(pagesize[1]) >= 25 * cm:
        used_h = 0.0
        for fl in flowables:
            try:
                _w, h = fl.wrap(usable_width, float(pagesize[1]))
                used_h += float(h)
            except Exception:
                pass
        target_from_top = 9.5 * cm
        extra_gap = target_from_top - float(top_margin) - used_h
        if extra_gap > 0.1 * cm:
            flowables = list(flowables) + [Spacer(1, extra_gap)]

    return flowables + list(story)
