"""PDF export for monthly duty rosters — always one landscape A2 page."""

from __future__ import annotations

from datetime import datetime
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A2, A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm, mm
from reportlab.platypus import Image, KeepInFrame, Paragraph, Spacer, Table, TableStyle

from app.utils.duty_roster import (
    entry_map_for_roster,
    planned_hours_by_column_week,
    visible_columns,
    week_boundary_rows,
)
from app.utils.pdf_generator import (
    PDF_COLORS,
    AccentLine,
    build_standard_pdf,
    get_logo_path,
)


def _safe_hex_color(value: str | None, fallback: str = '#ffffff'):
    try:
        return colors.HexColor(value or fallback)
    except Exception:
        return colors.HexColor(fallback)


def _escape(text: str) -> str:
    return (
        (text or '')
        .replace('&', '&amp;')
        .replace('<', '&lt;')
        .replace('>', '&gt;')
        .replace('\n', '<br/>')
    )


def _compact_header_flowables(title: str, subtitle: str, content_width: float, logo_size: float):
    """Schmaler Kopf als flache Flowables (kein KeepTogether — kaputt in KeepInFrame)."""
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        'DutyPdfTitle',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=15,
        leading=18,
        textColor=PDF_COLORS['text'],
        spaceAfter=1.5,
    )
    sub_style = ParagraphStyle(
        'DutyPdfSub',
        parent=styles['Normal'],
        fontSize=9.5,
        leading=11.5,
        textColor=PDF_COLORS['text_muted'],
    )

    text_block = [Paragraph(_escape(title), title_style), Paragraph(_escape(subtitle), sub_style)]
    logo_cell = ''
    logo_path = get_logo_path()
    if logo_path:
        try:
            logo_cell = Image(logo_path, width=logo_size, height=logo_size, kind='proportional')
        except Exception:
            logo_cell = ''

    if logo_cell != '':
        logo_col = logo_size + 0.4 * cm
        text_col = max(content_width - logo_col, 6 * cm)
        header = Table([[logo_cell, text_block]], colWidths=[logo_col, text_col])
    else:
        header = Table([[text_block]], colWidths=[content_width])

    header.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ('TOPPADDING', (0, 0), (-1, -1), 0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
    ]))
    return [header, Spacer(1, 1.2 * mm), AccentLine(content_width, height=1.2), Spacer(1, 1.5 * mm)]


def _measure_flowables_height(flowables, width: float) -> float:
    total = 0.0
    for f in flowables:
        _w, h = f.wrap(width, 10000)
        total += h
    return total


def generate_duty_roster_pdf(roster, output=None):
    """Landscape A2, eine Seite: dynamische Zeilenhöhen ohne Textüberlappung, skaliert bei Bedarf."""
    pagesize = landscape(A2)
    page_w, page_h = pagesize

    left_m = right_m = 0.8 * cm
    top_m = 0.7 * cm
    # Standard-Footer: Text ~1.15cm, Linie ~1.55cm → genug Abstand darunter
    bottom_m = 1.85 * cm

    usable_w = page_w - left_m - right_m
    usable_h = page_h - top_m - bottom_m

    cols = visible_columns(roster)
    n_person = max(len(cols), 1)

    team_name = roster.team.name if roster.team else ''
    title = f'Dienstplan – {roster.display_title}'
    stand = datetime.now().strftime('%d.%m.%Y')
    subtitle = f'{team_name} · Stand: {stand}' if team_name else f'Stand: {stand}'

    entries = entry_map_for_roster(roster)
    rows = week_boundary_rows(roster.days, roster=roster)
    hours_by_week = planned_hours_by_column_week(roster)

    header_parts = _compact_header_flowables(title, subtitle, usable_w, logo_size=1.3 * cm)
    header_h = _measure_flowables_height(header_parts, usable_w)
    # 2pt Puffer gegen Rundungs-Overflow (sonst schrumpft KeepInFrame unnötig)
    table_budget = max(usable_h - header_h - 2, 120)

    n_table_rows = 1 + len(rows)
    if n_person <= 8:
        font_size = 10.5
    elif n_person <= 12:
        font_size = 9.5
    elif n_person <= 16:
        font_size = 8.5
    elif n_person <= 22:
        font_size = 7.5
    else:
        font_size = 6.5

    max_single_line = max(5.5, (table_budget / max(n_table_rows, 1)) - 6.0)
    font_size = min(font_size, max_single_line)
    leading = font_size * 1.22
    pad_v = 3.0
    pad_h = 3.5 if n_person < 18 else 2.5

    styles = getSampleStyleSheet()
    cell_style = ParagraphStyle(
        'DutyCell',
        parent=styles['Normal'],
        fontSize=font_size,
        leading=leading,
        alignment=TA_CENTER,
        textColor=PDF_COLORS['text'],
    )
    left_style = ParagraphStyle(
        'DutyLeft',
        parent=cell_style,
        alignment=TA_LEFT,
    )
    header_style = ParagraphStyle(
        'DutyHeader',
        parent=cell_style,
        fontName='Helvetica-Bold',
        fontSize=font_size + 0.5,
        leading=(font_size + 0.5) * 1.2,
    )
    kw_style = ParagraphStyle(
        'DutyKW',
        parent=styles['Normal'],
        fontSize=font_size + 0.5,
        leading=(font_size + 0.5) * 1.2,
        fontName='Helvetica-Bold',
        alignment=TA_LEFT,
        textColor=PDF_COLORS['text'],
    )

    header = [
        Paragraph('Wochentag', header_style),
        Paragraph('Datum', header_style),
        Paragraph('WAS IST LOS?', header_style),
    ]
    for col in cols:
        header.append(Paragraph(_escape(col.display_name), header_style))

    table_data = [header]
    style_cmds = [
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('BACKGROUND', (0, 0), (-1, 0), PDF_COLORS['header_bg']),
        ('GRID', (0, 0), (-1, -1), 0.4, colors.black),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), pad_h),
        ('RIGHTPADDING', (0, 0), (-1, -1), pad_h),
        ('TOPPADDING', (0, 0), (-1, -1), pad_v),
        ('BOTTOMPADDING', (0, 0), (-1, -1), pad_v),
    ]

    row_idx = 1
    for row in rows:
        if row['kind'] == 'kw':
            week = row['week']
            label = Paragraph(f'KW {week}', kw_style)
            cells = [label, '', '']
            for col in cols:
                h = hours_by_week.get(col.id, {}).get(week, 0.0)
                cells.append(Paragraph(f'{h}h', cell_style))
            table_data.append(cells)
            bg = _safe_hex_color(row.get('color'))
            style_cmds.append(('SPAN', (0, row_idx), (2, row_idx)))
            style_cmds.append(('BACKGROUND', (0, row_idx), (-1, row_idx), bg))
            style_cmds.append(('ALIGN', (3, row_idx), (-1, row_idx), 'CENTER'))
            row_idx += 1
            continue

        day = row['day']
        bg = _safe_hex_color(row.get('color'))
        cells = [
            Paragraph(_escape(day.weekday_label), cell_style),
            Paragraph(day.date.strftime('%d.%m.%Y'), cell_style),
            Paragraph(_escape(day.whats_happening or ''), left_style),
        ]
        for col in cols:
            e = entries.get((day.id, col.id))
            text = e.display_text() if e else ''
            cells.append(Paragraph(_escape(text), cell_style))
        table_data.append(cells)
        style_cmds.append(('BACKGROUND', (0, row_idx), (-1, row_idx), bg))
        if row.get('out_of_month'):
            style_cmds.append(('TEXTCOLOR', (0, row_idx), (-1, row_idx), colors.HexColor('#555555')))
        row_idx += 1

    # Spaltenbreiten auf A2: großzügig für Wochentag, Datum und WAS IST LOS?
    weekday_w = 2.8 * cm
    date_w = 2.3 * cm
    if n_person <= 8:
        whats_w = min(11.0 * cm, usable_w * 0.22)
    elif n_person <= 14:
        whats_w = min(9.5 * cm, usable_w * 0.18)
    else:
        whats_w = max(5.5 * cm, usable_w * 0.14)

    person_w = max(1.2 * cm, (usable_w - weekday_w - date_w - whats_w) / n_person)
    if weekday_w + date_w + whats_w + person_w * n_person > usable_w + 0.01:
        whats_w = max(3.5 * cm, usable_w - weekday_w - date_w - person_w * n_person)
    col_widths = [weekday_w, date_w, whats_w] + [person_w] * n_person

    # Natürliche Zeilenhöhen anhand umgebrochener Absätze messen (verhindert Überlappungen)
    table = Table(table_data, colWidths=col_widths, repeatRows=0)
    table.setStyle(TableStyle(style_cmds))
    table.wrap(usable_w, 100000)
    natural_heights = list(getattr(table, '_rowHeights', []) or [])
    natural_total = sum(natural_heights)
    if natural_heights and len(natural_heights) == n_table_rows and natural_total < table_budget:
        extra_per_row = (table_budget - natural_total) / n_table_rows
        row_heights = [h + extra_per_row for h in natural_heights]
        table = Table(table_data, colWidths=col_widths, rowHeights=row_heights, repeatRows=0)
        table.setStyle(TableStyle(style_cmds))

    content = list(header_parts) + [table]

    # Safety-Net: nur schrumpfen, falls Messung/Rundung doch überläuft
    frame = KeepInFrame(
        maxWidth=usable_w,
        maxHeight=usable_h,
        content=content,
        mode='shrink',
        hAlign='LEFT',
        vAlign='TOP',
    )

    buf = build_standard_pdf(
        [frame],
        pagesize=pagesize,
        leftMargin=left_m,
        rightMargin=right_m,
        topMargin=top_m,
        bottomMargin=bottom_m,
        output=output,
        module_key='module_duty_roster',
    )
    if isinstance(buf, BytesIO):
        buf.seek(0)
    return buf


def generate_private_times_pdf(
    user_name: str,
    year: int,
    month: int,
    month_label: str,
    day_rows: list[dict],
    *,
    month_worked_hours: float = 0.0,
    month_overtime: float | None = None,
    overtime_ytd: float | None = None,
    vacation_remaining: float | None = None,
    sick_days_year: int = 0,
    team_filter_label: str | None = None,
) -> BytesIO:
    """Monatlicher PDF-Export der privaten Zeiterfassung (A4 Hochformat)."""
    pagesize = A4
    page_w, _page_h = pagesize
    margin = 1.3 * cm
    usable_w = page_w - 2 * margin

    styles = getSampleStyleSheet()
    cell_style = ParagraphStyle(
        'PrivPdfCell',
        parent=styles['Normal'],
        fontSize=8.0,
        leading=9.8,
        textColor=PDF_COLORS['text'],
    )
    head_style = ParagraphStyle(
        'PrivPdfHead',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=8.2,
        leading=10.0,
        textColor=PDF_COLORS['text'],
    )
    meta_style = ParagraphStyle(
        'PrivPdfMeta',
        parent=styles['Normal'],
        fontSize=8.5,
        leading=11.0,
        textColor=PDF_COLORS['text_muted'],
        spaceAfter=6,
    )

    subtitle = f'{month_label} {year}'
    if team_filter_label:
        subtitle += f' · {team_filter_label}'
    subtitle += f' · Erstellt am {datetime.now().strftime("%d.%m.%Y %H:%M")}'

    header_parts = _compact_header_flowables(
        f'Zeiterfassung — {user_name}',
        subtitle,
        usable_w,
        logo_size=1.0 * cm,
    )

    def _fmt_ot(val: float | None) -> str:
        if val is None:
            return '—'
        if val > 0:
            return f'+{val:.2f}h'
        return f'{val:.2f}h'

    month_ot_str = _fmt_ot(month_overtime)
    ot_str = _fmt_ot(overtime_ytd)
    vac_str = '—' if vacation_remaining is None else f'{vacation_remaining:g} Tage'
    summary_line = (
        f'<b>Gearbeitet ({_escape(month_label)}):</b> {month_worked_hours:g} h &nbsp;|&nbsp; '
        f'<b>Überstunden ({_escape(month_label)}):</b> {month_ot_str} &nbsp;|&nbsp; '
        f'<b>Überstunden ({year}):</b> {ot_str} &nbsp;|&nbsp; '
        f'<b>Resturlaub:</b> {vac_str} &nbsp;|&nbsp; '
        f'<b>Krankheitstage ({year}):</b> {sick_days_year}'
    )

    table_data = [[
        Paragraph('Datum', head_style),
        Paragraph('Tag', head_style),
        Paragraph('Geplant', head_style),
        Paragraph('Tatsächlich', head_style),
        Paragraph('Netto', head_style),
        Paragraph('Diff', head_style),
        Paragraph('Notiz', head_style),
    ]]

    style_cmds = [
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#c8cdd3')),
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#eef2f6')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 3.0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3.0),
        ('LEFTPADDING', (0, 0), (-1, -1), 4.0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4.0),
    ]

    for idx, row in enumerate(day_rows, start=1):
        d = row['date']
        if d.weekday() >= 5:
            style_cmds.append(('BACKGROUND', (0, idx), (-1, idx), colors.HexColor('#f7f8fa')))
        table_data.append([
            Paragraph(_escape(d.strftime('%d.%m.%Y')), cell_style),
            Paragraph(_escape(row['weekday'][:2]), cell_style),
            Paragraph(_escape(row.get('planned_text') or '—'), cell_style),
            Paragraph(_escape(row.get('actual_text') or '—'), cell_style),
            Paragraph(_escape(row.get('net_text') or '—'), cell_style),
            Paragraph(_escape(row.get('diff_text') or '—'), cell_style),
            Paragraph(_escape(row.get('note_text') or ''), cell_style),
        ])

    col_widths = [
        2.0 * cm,   # Datum
        1.0 * cm,   # Tag
        3.2 * cm,   # Geplant
        4.0 * cm,   # Tatsächlich
        1.5 * cm,   # Netto
        1.7 * cm,   # Diff
        usable_w - (2.0 + 1.0 + 3.2 + 4.0 + 1.5 + 1.7) * cm,  # Notiz
    ]
    table = Table(table_data, colWidths=col_widths, repeatRows=1)
    table.setStyle(TableStyle(style_cmds))

    story = list(header_parts) + [
        Paragraph(summary_line, meta_style),
        Spacer(1, 0.1 * cm),
        table,
    ]

    buf = build_standard_pdf(
        story,
        pagesize=pagesize,
        leftMargin=margin,
        rightMargin=margin,
        topMargin=margin,
        bottomMargin=margin,
        module_key='module_duty_roster',
    )
    if isinstance(buf, BytesIO):
        buf.seek(0)
    return buf
