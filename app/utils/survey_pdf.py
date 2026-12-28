"""Apple-Preview- and ReportLab-safe PDF export for survey results."""

from __future__ import annotations

import re
from datetime import datetime
from xml.sax.saxutils import escape as xml_escape

from flask import has_app_context
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import (
    Flowable,
    KeepTogether,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from app.utils.pdf_generator import (
    PDF_COLORS,
    RoundedBox,
    build_standard_header,
    build_standard_pdf,
    get_pdf_accent_color,
    pdf_paragraph_styles,
    standard_table_style,
)
from app.utils.survey_analytics import (
    build_response_detail_payload,
    build_survey_summary,
    is_survey_anonymous,
)

_HEX_COLOR_RE = re.compile(r'^#[0-9a-fA-F]{6}$')

_UNICODE_REPLACEMENTS = {
    '\u2605': '*',   # ★
    '\u2606': '*',   # ☆
    '\u2713': '[x]', # ✓
    '\u2714': '[x]', # ✔
    '\u2705': '[x]', # ✅
    '\u2717': '[ ]', # ✗
    '\u2718': '[ ]', # ✘
    '\u274c': '[ ]', # ❌
    '\u2192': '->',  # →
    '\u279c': '->',  # ➜
    '\u2794': '->',  # ➔
    '\u2190': '<-',  # ←
    '\u2191': '^',   # ↑
    '\u2193': 'v',   # ↓
    '\u00a0': ' ',   # NBSP
    '\u202f': ' ',   # NNBSP
    '\u200b': '',    # ZWSP
    '\u200d': '',    # ZWJ
    '\ufeff': '',    # BOM
    '\ufe0e': '',    # VS15
    '\ufe0f': '',    # VS16
}


def _pdf_safe_text(value) -> str:
    """Normalize text to WinAnsi (cp1252) preserving German umlauts without black boxes."""
    if value is None:
        return ''
    text = str(value)
    for src, dst in _UNICODE_REPLACEMENTS.items():
        if src in text:
            text = text.replace(src, dst)
    # Strip control characters except tab and newline
    text = ''.join(ch for ch in text if ch in ('\n', '\t') or ord(ch) >= 32)
    return text.encode('cp1252', errors='replace').decode('cp1252')


def _pdf_p_text(value, *, max_len: int | None = None, allow_br: bool = True) -> str:
    """Escape XML entities after WinAnsi normalization for ReportLab Paragraph()."""
    safe = _pdf_safe_text(value)
    if max_len is not None and len(safe) > max_len:
        safe = safe[: max_len - 3] + '...'
    escaped = xml_escape(safe)
    if allow_br:
        return escaped.replace('\n', '<br/>')
    return escaped.replace('\n', ' ')


def _safe_hex_color(value: str | None, fallback) -> colors.Color:
    if value and isinstance(value, str) and _HEX_COLOR_RE.match(value.strip()):
        try:
            return colors.HexColor(value.strip())
        except Exception:
            pass
    return fallback


def _format_dt(dt) -> str:
    if not dt:
        return '-'
    if isinstance(dt, datetime):
        return dt.strftime('%d.%m.%Y %H:%M')
    return _pdf_safe_text(str(dt))


class _SurveyDistributionChart(Flowable):
    """Pure vector horizontal bar distribution chart for ReportLab."""

    def __init__(self, distribution: list[dict], width: float, accent_color):
        super().__init__()
        self.items = list(distribution[:12])
        self.extra_count = max(0, len(distribution) - 12)
        self.width = width
        self.accent_color = accent_color
        self.row_h = 18
        self.pad_y = 4
        self.height = (
            len(self.items) * self.row_h
            + (14 if self.extra_count else 0)
            + self.pad_y * 2
        )

    def wrap(self, availWidth, availHeight):
        self.width = min(self.width, availWidth)
        return self.width, self.height

    def draw(self):
        c = self.canv
        c.saveState()
        label_w = min(self.width * 0.36, 6.2 * cm)
        value_w = 2.6 * cm
        bar_x = label_w + 8
        bar_w = max(2.0 * cm, self.width - label_w - value_w - 16)
        bar_h = 8

        y = self.height - self.pad_y - self.row_h
        for item in self.items:
            raw_label = _pdf_safe_text(item.get('label') or item.get('value') or '-')
            c.setFont('Helvetica', 8.5)
            c.setFillColor(PDF_COLORS['text'])
            # Truncate label cleanly to fit label_w
            disp_label = raw_label
            while disp_label and c.stringWidth(disp_label, 'Helvetica', 8.5) > label_w:
                if len(disp_label) <= 4:
                    disp_label = disp_label[:1]
                    break
                disp_label = disp_label[:-4] + '...'
            c.drawString(0, y + 5, disp_label)

            track_y = y + (self.row_h - bar_h) / 2.0 - 1
            c.setFillColor(PDF_COLORS['header_bg'])
            c.setStrokeColor(PDF_COLORS['line_soft'])
            c.setLineWidth(0.4)
            c.roundRect(bar_x, track_y, bar_w, bar_h, 3, fill=1, stroke=1)

            pct = max(0.0, min(100.0, float(item.get('percent') or 0.0)))
            fill_w = bar_w * (pct / 100.0)
            if fill_w > 0:
                fill_col = _safe_hex_color(item.get('color'), self.accent_color)
                c.setFillColor(fill_col)
                c.roundRect(bar_x, track_y, max(fill_w, 3.0), bar_h, 3, fill=1, stroke=0)

            count_val = int(item.get('count') or 0)
            val_text = f'{count_val} ({pct:.1f}%)'
            c.setFont('Helvetica-Bold', 8)
            c.setFillColor(PDF_COLORS['text_secondary'])
            c.drawRightString(self.width, y + 5, val_text)
            y -= self.row_h

        if self.extra_count:
            c.setFont('Helvetica', 8)
            c.setFillColor(PDF_COLORS['text_muted'])
            c.drawString(0, self.pad_y + 2, f'... und {self.extra_count} weitere Auspraegungen')

        c.restoreState()


def generate_survey_results_pdf(survey, summary: dict | None, responses) -> bytes:
    """Build an Apple-Preview-compatible PDF report for survey results."""
    responses_list = list(responses or [])
    if summary is None:
        summary = build_survey_summary(survey, responses_list)

    is_anon = is_survey_anonymous(survey)
    usable_width = A4[0] - 4 * cm
    ps = pdf_paragraph_styles()

    settings = survey.get_settings() if hasattr(survey, 'get_settings') else {}
    theme_color = settings.get('theme_color') if isinstance(settings, dict) else None
    accent_color = _safe_hex_color(theme_color, get_pdf_accent_color())

    anonymity_label = 'Anonyme Umfrage' if is_anon else 'Umfrage mit Nutzerbezug'
    subtitle_raw = f'Ergebnisbericht · Stand: {datetime.now().strftime("%d.%m.%Y %H:%M")} · {anonymity_label}'

    story = [
        build_standard_header(
            _pdf_p_text(getattr(survey, 'title', 'Umfrage') or 'Umfrage', allow_br=False),
            subtitle=_pdf_p_text(subtitle_raw, allow_br=False),
            pagesize=A4,
            logo_size=1.8 * cm,
            content_width=usable_width,
            show_logo=has_app_context(),
            show_accent=True,
        ),
        Spacer(1, 0.35 * cm),
    ]

    description = (getattr(survey, 'description', None) or '').strip()
    if description:
        story.append(Paragraph(_pdf_p_text(description, max_len=600), ps['muted']))
        story.append(Spacer(1, 0.25 * cm))

    # KPI Summary Box
    kpi_val_style = ParagraphStyle(
        'SurveyKpiVal',
        parent=ps['title'],
        fontSize=15,
        leading=18,
        alignment=TA_CENTER,
        spaceAfter=2,
    )
    kpi_lbl_style = ParagraphStyle(
        'SurveyKpiLbl',
        parent=ps['caption'],
        fontSize=8,
        leading=10,
        alignment=TA_CENTER,
    )
    total_submitted = int(summary.get('total_submitted', 0) or 0)
    total_started = int(summary.get('total_started', 0) or 0)
    completion_rate = summary.get('completion_rate', 0)
    privacy_short = 'Anonym' if is_anon else 'Nutzerbezug'

    kpi_col_w = (usable_width - 14) / 4.0
    kpi_table = Table(
        [
            [
                Paragraph(str(total_submitted), kpi_val_style),
                Paragraph(f'{completion_rate}%', kpi_val_style),
                Paragraph(str(total_started), kpi_val_style),
                Paragraph(_pdf_p_text(privacy_short, allow_br=False), kpi_val_style),
            ],
            [
                Paragraph('Eingereicht', kpi_lbl_style),
                Paragraph('Abschlussrate', kpi_lbl_style),
                Paragraph('Gestartet', kpi_lbl_style),
                Paragraph('Datenschutz', kpi_lbl_style),
            ],
        ],
        colWidths=[kpi_col_w] * 4,
    )
    kpi_table.setStyle(TableStyle([
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 3),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
        ('LEFTPADDING', (0, 0), (-1, -1), 4),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
    ]))
    story.append(
        RoundedBox(
            kpi_table,
            width=usable_width,
            padding=7,
            radius=8,
            fill_color=PDF_COLORS['zebra'],
            stroke_color=PDF_COLORS['line'],
        )
    )
    story.append(Spacer(1, 0.45 * cm))

    # Empty state notice when 0 responses
    submitted_responses = [r for r in responses_list if r.status == 'submitted']
    if not submitted_responses:
        empty_notice = Paragraph(
            _pdf_p_text('Noch keine eingereichten Antworten vorhanden.', allow_br=False),
            ps['body'],
        )
        story.append(
            RoundedBox(
                empty_notice,
                width=usable_width,
                padding=9,
                radius=8,
                fill_color=PDF_COLORS['white'],
                stroke_color=PDF_COLORS['line'],
            )
        )
        story.append(Spacer(1, 0.4 * cm))

    # Section 1: Question evaluations
    q_stats = summary.get('question_stats') or []
    if q_stats:
        story.append(Paragraph(_pdf_p_text('Auswertung nach Fragen', allow_br=False), ps['section']))
        q_title_style = ParagraphStyle(
            'SurveyQTitle',
            parent=ps['body'],
            fontName='Helvetica-Bold',
            fontSize=10,
            leading=13,
            spaceAfter=2,
        )
        q_meta_style = ParagraphStyle(
            'SurveyQMeta',
            parent=ps['muted'],
            fontSize=8.5,
            leading=11,
            spaceAfter=4,
        )
        cell_style = ParagraphStyle(
            'SurveyCell',
            parent=ps['body'],
            fontSize=8.5,
            leading=11,
        )

        for idx, stat in enumerate(q_stats, start=1):
            block = [
                Paragraph(
                    _pdf_p_text(f"{idx}. {stat.get('label', 'Frage')}", max_len=240, allow_br=False),
                    q_title_style,
                ),
                Paragraph(
                    _pdf_p_text(
                        f"{stat.get('answered_count', 0)} von {stat.get('response_count', 0)} beantwortet",
                        allow_br=False,
                    ),
                    q_meta_style,
                ),
            ]

            distribution = stat.get('distribution') or []
            answered_count = int(stat.get('answered_count') or 0)
            if distribution and answered_count > 0:
                block.append(_SurveyDistributionChart(distribution, usable_width, accent_color))
                if stat.get('average') is not None:
                    metrics_txt = (
                        f"Durchschnitt: {stat['average']} · Median: {stat.get('median', '-')} "
                        f"· Min: {stat.get('min', '-')} · Max: {stat.get('max', '-')}"
                    )
                    block.append(Spacer(1, 0.1 * cm))
                    block.append(Paragraph(_pdf_p_text(metrics_txt, allow_br=False), ps['muted']))
            elif stat.get('average') is not None:
                metrics_txt = (
                    f"Durchschnitt: {stat['average']} · Median: {stat.get('median', '-')} "
                    f"· Min: {stat.get('min', '-')} · Max: {stat.get('max', '-')}"
                )
                block.append(Paragraph(_pdf_p_text(metrics_txt, allow_br=False), ps['body']))
            elif stat.get('text_answers'):
                rows = [
                    [Paragraph(_pdf_p_text(txt, max_len=500), cell_style)]
                    for txt in stat['text_answers'][:20]
                ]
                extra = len(stat['text_answers']) - 20
                if extra > 0:
                    rows.append([Paragraph(_pdf_p_text(f'... und {extra} weitere Antworten'), ps['muted'])])
                t = Table(rows, colWidths=[usable_width])
                t.setStyle(standard_table_style(header=False))
                block.append(t)
            elif stat.get('files'):
                rows = [
                    [Paragraph(_pdf_p_text(f.get('label') or 'Datei', max_len=200, allow_br=False), cell_style)]
                    for f in stat['files'][:20]
                ]
                t = Table(rows, colWidths=[usable_width])
                t.setStyle(standard_table_style(header=False))
                block.append(t)
            else:
                block.append(Paragraph(_pdf_p_text('Keine Antworten vorhanden.', allow_br=False), ps['muted']))

            block.append(Spacer(1, 0.35 * cm))
            story.append(KeepTogether(block[:4]) if len(block) > 4 else KeepTogether(block))
            if len(block) > 4:
                story.extend(block[4:])

    # Section 2: Individual responses (strictly respecting anonymity)
    if submitted_responses:
        story.append(Spacer(1, 0.15 * cm))
        story.append(Paragraph(_pdf_p_text('Einzelantworten', allow_br=False), ps['section']))

        cell_style = ParagraphStyle(
            'SurveyRespCell',
            parent=ps['body'],
            fontSize=8.5,
            leading=11,
        )
        hdr_style = ParagraphStyle(
            'SurveyRespHdr',
            parent=ps['body'],
            fontName='Helvetica-Bold',
            fontSize=8.5,
            leading=11,
            alignment=TA_LEFT,
        )

        if is_anon:
            col_widths = [3.4 * cm, 3.0 * cm, usable_width - 6.4 * cm]
            table_rows = [[
                Paragraph('Antwort', hdr_style),
                Paragraph('Eingereicht am', hdr_style),
                Paragraph('Angaben', hdr_style),
            ]]
        else:
            col_widths = [1.1 * cm, 4.1 * cm, 3.0 * cm, usable_width - 8.2 * cm]
            table_rows = [[
                Paragraph('#', hdr_style),
                Paragraph('Teilnehmer', hdr_style),
                Paragraph('Eingereicht am', hdr_style),
                Paragraph('Angaben', hdr_style),
            ]]

        for idx, resp in enumerate(submitted_responses, start=1):
            detail = build_response_detail_payload(survey, resp, ordinal=idx)
            lines = []
            approx_len = 0
            for ans in detail.get('answers', []):
                disp = (ans.get('display_value') or '').strip()
                if not disp:
                    continue
                q_lbl = _pdf_p_text(ans.get('question_label') or 'Frage', max_len=120, allow_br=False)
                a_val = _pdf_p_text(disp, max_len=350, allow_br=False)
                line = f'<b>{q_lbl}:</b> {a_val}'
                if approx_len + len(line) > 1800 and lines:
                    lines.append(_pdf_p_text('...', allow_br=False))
                    break
                lines.append(line)
                approx_len += len(line)
            summary_html = '<br/>'.join(lines) if lines else _pdf_p_text('—', allow_br=False)
            submitted_lbl = _pdf_p_text(_format_dt(resp.submitted_at), allow_br=False)

            if is_anon:
                table_rows.append([
                    Paragraph(_pdf_p_text(detail['respondent_label'], allow_br=False), cell_style),
                    Paragraph(submitted_lbl, cell_style),
                    Paragraph(summary_html, cell_style),
                ])
            else:
                attrib = detail.get('respondent') or {}
                label_txt = attrib.get('label') or 'Gast'
                email_txt = attrib.get('email') or ''
                who_html = _pdf_p_text(label_txt, max_len=120, allow_br=False)
                if email_txt and email_txt != label_txt:
                    who_html += f'<br/><font color="#6c757d">{_pdf_p_text(email_txt, max_len=120, allow_br=False)}</font>'
                table_rows.append([
                    Paragraph(str(resp.id), cell_style),
                    Paragraph(who_html, cell_style),
                    Paragraph(submitted_lbl, cell_style),
                    Paragraph(summary_html, cell_style),
                ])

        resp_table = Table(table_rows, colWidths=col_widths, repeatRows=1)
        resp_table.setStyle(standard_table_style(header=True))
        story.append(resp_table)

    buf = build_standard_pdf(
        story,
        pagesize=A4,
        leftMargin=2 * cm,
        rightMargin=2 * cm,
        topMargin=1.5 * cm,
        bottomMargin=2 * cm,
    )
    return buf.getvalue()
