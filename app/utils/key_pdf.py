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
from reportlab.lib.units import cm
from reportlab.platypus import Image, Paragraph, Spacer, Table, TableStyle

from app.models.key_management import HANDOVER_TYPE_RETURN, KeyHandover
from app.utils.dguv_signing import (
    generate_org_certificate,
    has_signing_certificate,
    sign_pdf_bytes,
)
from app.utils.pdf_generator import (
    PDF_COLORS,
    build_standard_header,
    build_standard_pdf,
    get_portal_name,
    pdf_paragraph_styles,
    standard_table_style,
)
from app.utils.pdf_letterhead import prepend_pdf_letterhead


def _esc(val: Optional[str]) -> str:
    return html_lib.escape(str(val or ''), quote=True)


def key_handover_upload_dir() -> str:
    project_root = os.path.dirname(current_app.root_path)
    upload_folder = current_app.config.get('UPLOAD_FOLDER', 'uploads')
    path = os.path.join(project_root, upload_folder, 'keys', 'handovers')
    os.makedirs(path, exist_ok=True)
    return path


def _signature_flowable(data_url: Optional[str], width_cm: float = 5.8, height_cm: float = 2.0):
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
    person_rows = [
        [
            Paragraph('<b>Empfänger / Rückgebender</b>', ps['body']),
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
            Paragraph('<b>Aussteller / Verantwortlich</b>', ps['body']),
            Paragraph(_esc(handover.issuer_name), ps['body']),
        ],
    ]
    t_persons = Table(person_rows, colWidths=[4.8 * cm, usable - 4.8 * cm])
    t_persons.setStyle(standard_table_style(header=False))
    story.append(t_persons)
    story.append(Spacer(1, 0.35 * cm))

    # 2. Schlüsseldetails (mit exakter Seriennummer)
    story.append(Paragraph('2. Dokumentierte Schlüssel (Seriennummern)', ps['section']))
    key_rows = [[
        Paragraph('<b>Seriennummer</b>', ps['body']),
        Paragraph('<b>Anhänger-Nr.</b>', ps['body']),
        Paragraph('<b>Schließberechtigung / Funktion</b>', ps['body']),
        Paragraph('<b>Hinweis / Zustand</b>', ps['body']),
    ]]
    for item in handover.items:
        tag = item.key_item.tag_number if item.key_item and item.key_item.tag_number else '—'
        key_rows.append([
            Paragraph(f'<b>{_esc(item.serial_number_snapshot)}</b>', ps['body']),
            Paragraph(_esc(tag), ps['body']),
            Paragraph(_esc(item.locking_authority_snapshot), ps['body']),
            Paragraph(_esc(item.condition_note or '—'), ps['body']),
        ])
    t_keys = Table(key_rows, colWidths=[3.4 * cm, 2.6 * cm, usable - 9.4 * cm, 3.4 * cm])
    t_keys.setStyle(standard_table_style(header=True))
    story.append(t_keys)

    if handover.notes:
        story.append(Spacer(1, 0.25 * cm))
        story.append(Paragraph(f'<b>Bemerkungen:</b> {_esc(handover.notes)}', ps['body']))

    story.append(Spacer(1, 0.35 * cm))

    # 3. Haftung & Verbotshinweise
    story.append(Paragraph('3. Wichtige Hinweise (Haftung & Pflichten)', ps['section']))
    notice_html = (
        '• <b>Weitergabe an Dritte untersagt:</b> Übergebene Schlüssel dürfen nicht an unbefugte Personen weitergegeben werden.<br/>'
        '• <b>Nachmachen verboten:</b> Das Anfertigen von Kopien oder Nachschlüsseln ist strikt untersagt.<br/>'
        '• <b>Verlustmeldung:</b> Ein Verlust ist unverzüglich der zuständigen Stelle zu melden. '
        'Bei grober Fahrlässigkeit besteht eine mögliche Kostenbeteiligung bzw. Haftung (inkl. Schließanlagen-Folgekosten).'
    )
    notice_tbl = Table([[Paragraph(notice_html, ps['body'])]], colWidths=[usable])
    notice_tbl.setStyle(TableStyle([
        ('BOX', (0, 0), (-1, -1), 0.75, PDF_COLORS['line']),
        ('BACKGROUND', (0, 0), (-1, -1), PDF_COLORS['zebra']),
        ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ('RIGHTPADDING', (0, 0), (-1, -1), 8),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
    ]))
    story.append(notice_tbl)
    story.append(Spacer(1, 0.35 * cm))

    # 4. Unterschriften (Empfänger & Aussteller)
    story.append(Paragraph('4. Digitale Unterschriften & FES-Signatur', ps['section']))
    sig_rows = [
        [
            Paragraph(f'<b>Unterschrift Aussteller</b><br/>{_esc(handover.issuer_name)}', ps['body']),
            Paragraph(f'<b>Unterschrift Empfänger</b><br/>{_esc(person.full_name if person else "—")}', ps['body']),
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
        ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ('RIGHTPADDING', (0, 0), (-1, -1), 8),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
    ]))
    story.append(t_sigs)
    story.append(Spacer(1, 0.2 * cm))
    story.append(
        Paragraph(
            f'Digital signiert (FES/EES über Organisations-CA) am {datetime.utcnow().strftime("%d.%m.%Y %H:%M UTC")}.',
            ps['muted'],
        )
    )

    story = prepend_pdf_letterhead(story, A4, 1.8 * cm, 1.8 * cm, 'module_keys', top_margin=1.2 * cm)
    raw_buf = build_standard_pdf(story, pagesize=A4, bottomMargin=3.8 * cm)

    if not has_signing_certificate():
        generate_org_certificate()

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
