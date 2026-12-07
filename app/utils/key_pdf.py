"""PDF generation and FES signing for Key Handover / Return protocols."""

from __future__ import annotations

import base64
from datetime import datetime
import html as html_lib
from io import BytesIO
import os
import secrets
from typing import Optional

from flask import current_app
from PIL import Image as PILImage
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import HRFlowable, Image, KeepTogether, Paragraph, Spacer, Table, TableStyle

from app.models.key_management import HANDOVER_TYPE_RETURN, KeyHandover
from app.utils.dguv_signing import (
    ensure_org_signing_certificate,
    sign_pdf_bytes,
)
from app.utils.pdf_generator import (
    PDF_COLORS,
    build_standard_header,
    build_standard_pdf,
    get_pdf_accent_color,
    get_portal_name,
    pdf_paragraph_styles,
    standard_table_style,
)
from app.utils.pdf_letterhead import prepend_pdf_letterhead, should_render_pdf_letterhead


def _esc(val: Optional[str]) -> str:
    return html_lib.escape(str(val or ''), quote=True)


KEYS_LIABILITY_NOTICES_KEY = 'keys_liability_notices'
DEFAULT_KEYS_LIABILITY_NOTICES: tuple[str, ...] = (
    'Weitergabe an Dritte untersagt: Übergebene Schlüssel dürfen nicht an unbefugte Personen weitergegeben werden.',
    'Nachmachen verboten: Das Anfertigen von Kopien oder Nachschlüsseln ist strikt untersagt.',
    'Verlustmeldung: Ein Verlust ist unverzüglich der zuständigen Stelle zu melden. '
    'Bei grober Fahrlässigkeit besteht eine mögliche Kostenbeteiligung bzw. Haftung (inkl. Schließanlagen-Folgekosten).',
)


def get_keys_liability_notices() -> list[str]:
    """Return configured liability notices for key handover (or defaults)."""
    from app.models.settings import SystemSettings

    row = SystemSettings.query.filter_by(key=KEYS_LIABILITY_NOTICES_KEY).first()
    if row and row.value:
        lines = [line.strip() for line in row.value.splitlines() if line.strip()]
        if lines:
            return lines
    return list(DEFAULT_KEYS_LIABILITY_NOTICES)


KEYS_RETURN_NOTICES_KEY = 'keys_return_notices'
DEFAULT_KEYS_RETURN_NOTICES: tuple[str, ...] = (
    'Vollständigkeit: Alle aufgeführten Schlüssel wurden vollständig und unbeschädigt zurückgegeben.',
    'Tresor-Einbuchung: Die zurückgegebenen Schlüssel wurden wieder ordnungsgemäß im Tresor eingelagert.',
)


def get_keys_return_notices() -> list[str]:
    """Return configured confirmation notices for key return (or defaults)."""
    from app.models.settings import SystemSettings

    row = SystemSettings.query.filter_by(key=KEYS_RETURN_NOTICES_KEY).first()
    if row and row.value:
        lines = [line.strip() for line in row.value.splitlines() if line.strip()]
        if lines:
            return lines
    return list(DEFAULT_KEYS_RETURN_NOTICES)


def _format_notice_line_html(line: str) -> str:
    if ':' in line:
        head, tail = line.split(':', 1)
        return f'• <b>{_esc(head.strip())}:</b> {_esc(tail.strip())}'
    return f'• {_esc(line)}'


def key_handover_upload_dir() -> str:
    project_root = os.path.dirname(current_app.root_path)
    upload_folder = current_app.config.get('UPLOAD_FOLDER', 'uploads')
    path = os.path.join(project_root, upload_folder, 'keys', 'handovers')
    os.makedirs(path, exist_ok=True)
    return path


def _signature_flowable(data_url: Optional[str], width_cm: float = 5.4, height_cm: float = 1.35):
    """Decode a canvas data:image/png;base64,... URL into a white-backed ReportLab Image."""
    if not data_url or ',' not in data_url:
        return Paragraph('—', pdf_paragraph_styles()['muted'])
    try:
        header, b64 = data_url.split(',', 1)
        if 'base64' not in header.lower():
            return Paragraph('—', pdf_paragraph_styles()['muted'])
        raw = base64.b64decode(b64, validate=True)
        img = PILImage.open(BytesIO(raw)).convert('RGBA')
        bg = PILImage.new('RGBA', img.size, (255, 255, 255, 255))
        bg.paste(img, mask=img.split()[3])
        out = BytesIO()
        bg.convert('RGB').save(out, format='PNG')
        out.seek(0)
        return Image(out, width=width_cm * cm, height=height_cm * cm, kind='proportional')
    except Exception:
        return Paragraph('—', pdf_paragraph_styles()['muted'])


def build_key_handover_pdf_bytes(handover: KeyHandover) -> tuple[bytes, str]:
    """Build and FES-sign the PDF for a KeyHandover. Returns (pdf_bytes, cert_serial)."""
    ps = pdf_paragraph_styles()
    is_return = handover.handover_type == HANDOVER_TYPE_RETURN
    doc_title = 'Schlüsselrückgabe-Protokoll' if is_return else 'Schlüsselübergabe-Protokoll'
    dt_str = handover.handover_date.strftime('%d.%m.%Y %H:%M') if handover.handover_date else '—'

    story = []
    letterhead_active = should_render_pdf_letterhead('module_keys')
    if letterhead_active:
        subject_style = ParagraphStyle(
            'KeyLetterSubject',
            parent=ps['section'],
            fontSize=13,
            leading=16,
            spaceBefore=0,
            spaceAfter=2,
            textColor=PDF_COLORS['text'],
        )
        story.append(Paragraph(f'<b>{_esc(doc_title)}</b>', subject_style))
        story.append(Paragraph(f'Protokoll-Nr.: {_esc(handover.protocol_number)}  |  Datum: {dt_str}', ps['muted']))
        story.append(Spacer(1, 0.1 * cm))
        story.append(HRFlowable(width='100%', thickness=0.75, color=get_pdf_accent_color(), spaceBefore=0, spaceAfter=6))
    else:
        story.append(
            build_standard_header(
                doc_title,
                subtitle=f'Protokoll-Nr.: {handover.protocol_number}  |  Datum: {dt_str}',
            )
        )

    person = handover.person
    person_kind = 'Portal-Benutzer' if (person and person.is_portal_user) else 'Externe Person'
    usable = A4[0] - 3.6 * cm

    # 1. Beteiligte Personen
    story.append(Paragraph('1. Beteiligte Personen', ps['section']))
    person_role_label = 'Rückgebende Person' if is_return else 'Empfänger'
    staff_role_label = 'Entgegennehmender / Verantwortlich' if is_return else 'Aussteller / Verantwortlich'
    person_rows = [
        [
            Paragraph(f'<b>{person_role_label}</b>', ps['body']),
            Paragraph(
                f'{_esc(person.full_name if person else "—")} ({person_kind})'
                + (f'<br/>Rolle / Organisation: {_esc(person.role_or_org)}' if person and person.role_or_org else ''),
                ps['body'],
            ),
        ],
        [
            Paragraph('<b>Telefon (Erreichbarkeit)</b>', ps['body']),
            Paragraph(
                _esc(person.phone if person else '—')
                + (f'  |  E-Mail: {_esc(person.email)}' if person and person.email else ''),
                ps['body'],
            ),
        ],
        [
            Paragraph(f'<b>{staff_role_label}</b>', ps['body']),
            Paragraph(_esc(handover.issuer_name), ps['body']),
        ],
    ]
    t_persons = Table(person_rows, colWidths=[5.2 * cm, usable - 5.2 * cm])
    t_persons.setStyle(standard_table_style(header=False))
    story.append(t_persons)
    story.append(Spacer(1, 0.18 * cm))

    # 2. Schlüsseldetails (mit exakter Seriennummer)
    keys_heading = (
        '2. Zurückgegebene Schlüssel (wieder im Tresor eingebucht)'
        if is_return
        else '2. Dokumentierte Schlüssel (Seriennummern)'
    )
    story.append(Paragraph(keys_heading, ps['section']))
    key_rows = [[
        Paragraph('<b>Schließsystem-Nr.</b>', ps['body']),
        Paragraph('<b>Serien-nummer</b>', ps['body']),
        Paragraph('<b>Typ-Nr.</b>', ps['body']),
        Paragraph('<b>Anhänger-Nr.</b>', ps['body']),
        Paragraph('<b>Schließberechtigung / Funktion</b>', ps['body']),
        Paragraph('<b>Hinweis / Zustand</b>', ps['body']),
    ]]
    for item in handover.items:
        # Snapshot bevorzugen (Stand zum Zeitpunkt des Protokolls), sonst aktueller Schlüssel
        ki = item.key_item
        system_no = item.locking_system_number_snapshot or (ki.locking_system_number if ki else None)
        type_no = item.type_number_snapshot or (ki.type_number if ki else None)
        tag = item.tag_number_snapshot or (ki.tag_number if ki else None)
        vault = item.vault_location_snapshot or (ki.vault_location if ki else None)
        descr = item.description_snapshot or (ki.description if ki else None)

        authority_html = _esc(item.locking_authority_snapshot)
        if descr:
            authority_html += f'<br/><font size="7" color="#6c757d">{_esc(descr)}</font>'

        if is_return:
            status_note = f'Zurückgegeben ({item.condition_note})' if item.condition_note else 'Zurückgegeben'
            status_html = _esc(status_note) + f'<br/>Im Tresor{": " + _esc(vault) if vault else ""}'
        else:
            status_html = _esc(item.condition_note or '—')
            if vault:
                status_html += f'<br/><font size="7" color="#6c757d">Aufbewahrung: {_esc(vault)}</font>'

        key_rows.append([
            Paragraph(_esc(system_no or '—'), ps['body']),
            Paragraph(f'<b>{_esc(item.serial_number_snapshot)}</b>', ps['body']),
            Paragraph(_esc(type_no or '—'), ps['body']),
            Paragraph(_esc(tag or '—'), ps['body']),
            Paragraph(authority_html, ps['body']),
            Paragraph(status_html, ps['body']),
        ])
    t_keys = Table(
        key_rows,
        colWidths=[2.6 * cm, 2.3 * cm, 1.7 * cm, 2.0 * cm, usable - 12.2 * cm, 3.6 * cm],
        repeatRows=1,
    )
    t_keys.setStyle(standard_table_style(header=True))
    story.append(t_keys)

    if is_return:
        story.append(Spacer(1, 0.15 * cm))
        return_html = '<b>Rückgabebestätigung:</b><br/>' + '<br/>'.join(
            _format_notice_line_html(n) for n in get_keys_return_notices()
        )
        confirm_tbl = Table(
            [[Paragraph(return_html, ps['body'])]],
            colWidths=[usable],
        )
        confirm_tbl.setStyle(TableStyle([
            ('BOX', (0, 0), (-1, -1), 0.75, PDF_COLORS['line']),
            ('BACKGROUND', (0, 0), (-1, -1), PDF_COLORS['zebra']),
            ('LEFTPADDING', (0, 0), (-1, -1), 7),
            ('RIGHTPADDING', (0, 0), (-1, -1), 7),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ]))
        story.append(confirm_tbl)

    if handover.notes:
        story.append(Spacer(1, 0.15 * cm))
        story.append(Paragraph(f'<b>Bemerkungen:</b> {_esc(handover.notes)}', ps['body']))

    story.append(Spacer(1, 0.18 * cm))

    # 3. Haftung & Verbotshinweise (nur bei Ausgabe, nicht bei Rückgabe)
    if not is_return:
        story.append(Paragraph('3. Wichtige Hinweise (Haftung & Pflichten)', ps['section']))
        notice_html = '<br/>'.join(_format_notice_line_html(n) for n in get_keys_liability_notices())
        notice_tbl = Table([[Paragraph(notice_html, ps['body'])]], colWidths=[usable])
        notice_tbl.setStyle(TableStyle([
            ('BOX', (0, 0), (-1, -1), 0.75, PDF_COLORS['line']),
            ('BACKGROUND', (0, 0), (-1, -1), PDF_COLORS['zebra']),
            ('LEFTPADDING', (0, 0), (-1, -1), 7),
            ('RIGHTPADDING', (0, 0), (-1, -1), 7),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ]))
        story.append(notice_tbl)
        story.append(Spacer(1, 0.18 * cm))

    # 3./4. Unterschriften
    sig_section_num = '3' if is_return else '4'
    issuer_sig_label = 'Unterschrift Entgegennehmender' if is_return else 'Unterschrift Aussteller'
    person_sig_label = 'Unterschrift Rückgebender' if is_return else 'Unterschrift Empfänger'
    sig_rows = [
        [
            Paragraph(f'<b>{issuer_sig_label}</b><br/>{_esc(handover.issuer_name)}', ps['body']),
            Paragraph(f'<b>{person_sig_label}</b><br/>{_esc(person.full_name if person else "—")}', ps['body']),
        ],
        [
            _signature_flowable(handover.issuer_signature_b64),
            _signature_flowable(handover.recipient_signature_b64),
        ],
    ]
    t_sigs = Table(sig_rows, colWidths=[usable / 2.0, usable / 2.0])
    t_sigs.setStyle(TableStyle([
        ('BOX', (0, 0), (-1, -1), 0.75, PDF_COLORS['line']),
        ('INNERGRID', (0, 0), (-1, -1), 0.5, PDF_COLORS['line_soft']),
        ('BACKGROUND', (0, 0), (-1, 0), PDF_COLORS['header_bg']),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), 7),
        ('RIGHTPADDING', (0, 0), (-1, -1), 7),
        ('TOPPADDING', (0, 0), (-1, -1), 3),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
    ]))
    story.append(KeepTogether([
        Paragraph(f'{sig_section_num}. Digitale Unterschriften & FES-Signatur', ps['section']),
        t_sigs,
        Spacer(1, 0.12 * cm),
        Paragraph(
            f'Digital signiert (FES/EES über Organisations-CA) am {datetime.utcnow().strftime("%d.%m.%Y %H:%M UTC")}.',
            ps['muted'],
        ),
    ]))

    story = prepend_pdf_letterhead(story, A4, 1.8 * cm, 1.8 * cm, 'module_keys', top_margin=1.2 * cm)
    raw_buf = build_standard_pdf(story, pagesize=A4, bottomMargin=3.3 * cm)

    ensure_org_signing_certificate()

    try:
        portal_name = (get_portal_name() or 'Prismateams').strip()
    except Exception:
        portal_name = 'Prismateams'
    safe_portal_name = portal_name.replace('%', '%%')

    issuer_email = handover.issuer_user.email if handover.issuer_user else ''
    signed_bytes, cert_serial = sign_pdf_bytes(
        raw_buf.getvalue(),
        reason=f'{doc_title} {handover.protocol_number}',
        location=portal_name,
        contact_info=issuer_email or handover.issuer_name,
        examiner_name=handover.issuer_name,
        examiner_email=issuer_email,
        field_name='Key_FES_Signature',
        stamp_text=f'Verified by {safe_portal_name}\nTimestamp: %(ts)s',
    )
    return signed_bytes, cert_serial


def save_key_handover_pdf(handover: KeyHandover) -> tuple[str, str]:
    """Generate, FES-sign, and persist the handover PDF on disk. Returns (filename, cert_serial)."""
    signed_bytes, cert_serial = build_key_handover_pdf_bytes(handover)
    safe_proto = ''.join(ch for ch in handover.protocol_number if ch.isalnum() or ch in ('-', '_'))
    filename = f'{safe_proto}_{secrets.token_hex(6)}.pdf'
    out_path = os.path.join(key_handover_upload_dir(), filename)
    with open(out_path, 'wb') as fh:
        fh.write(signed_bytes)
    return filename, cert_serial
