from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.lib import colors
from reportlab.platypus import Flowable, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER
from flask import current_app
from datetime import datetime
from app.utils.pdf_generator import (
    PDF_COLORS,
    _normalize_color_sequence,
    build_standard_header,
    build_standard_pdf,
)
from app.utils.color_mapping import (
    get_all_color_code_sequences,
    initialize_color_mappings,
)
from app.utils.lengths import format_length_from_meters


class ColorBoxesFlowable(Flowable):
    """Zeichnet 1..N Farbkästchen nebeneinander für die Farbcodes-Übersicht."""

    def __init__(self, color_sequence, box_w=0.90 * cm, box_h=0.50 * cm, gap=0.18 * cm):
        Flowable.__init__(self)
        self.color_list = _normalize_color_sequence(color_sequence)
        self.box_w = box_w
        self.box_h = box_h
        self.gap = gap
        n = len(self.color_list)
        self.width = n * box_w + max(0, n - 1) * gap
        self.height = box_h

    def draw(self):
        c = self.canv
        c.setStrokeColor(colors.HexColor('#4B5563'))
        c.setLineWidth(0.6)
        for idx, col in enumerate(self.color_list):
            x = idx * (self.box_w + self.gap)
            c.setFillColor(col)
            c.rect(x, 0, self.box_w, self.box_h, fill=1, stroke=1)


def generate_color_code_table_pdf(output=None):
    """
    Generiert eine Tabelle mit allen Längen-Farb-Zuordnungen (Standard + Portal-Extras).
    Einheitliches Layout: Portal-Logo, Standard-Tabelle, Footer.
    """
    try:
        initialize_color_mappings()
    except Exception as e:
        current_app.logger.warning(f"Fehler beim Initialisieren der Farbzuordnungen: {e}")
        from app import db
        db.session.rollback()

    styles = getSampleStyleSheet()
    stand = datetime.now().strftime('%d.%m.%Y')
    story = [
        build_standard_header(
            "Farbcodes für Längen",
            subtitle=f"Stand: {stand} · Standard-Farbcodierung & Portal-Erweiterungen",
            pagesize=A4,
            logo_size=2.0 * cm,
        ),
        Spacer(1, 0.35 * cm),
    ]

    sequences = get_all_color_code_sequences()

    if not sequences:
        no_data_style = ParagraphStyle(
            'NoData',
            parent=styles['Normal'],
            fontSize=11,
            textColor=PDF_COLORS['text_muted'],
            alignment=TA_CENTER,
        )
        story.append(Paragraph("Keine Farbzuordnungen vorhanden.", no_data_style))
    else:
        table_data = [['Länge', 'Farbcode']]
        for length_meters, color_seq in sorted(sequences.items()):
            length_str = format_length_from_meters(length_meters) or f"{length_meters} m"
            table_data.append([length_str, ColorBoxesFlowable(color_seq)])

        color_table = Table(table_data, colWidths=[6 * cm, 11 * cm], repeatRows=1)
        style_cmds = [
            ('BOX', (0, 0), (-1, -1), 0.6, PDF_COLORS['line']),
            ('LINEBELOW', (0, 0), (-1, -2), 0.4, PDF_COLORS['line_soft']),
            ('FONTSIZE', (0, 0), (-1, -1), 10.5),
            ('LEADING', (0, 0), (-1, -1), 13),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 6),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
            ('LEFTPADDING', (0, 0), (-1, -1), 8),
            ('RIGHTPADDING', (0, 0), (-1, -1), 8),
            ('FONTNAME', (0, 0), (-1, -1), 'Helvetica'),
            ('TEXTCOLOR', (0, 0), (-1, -1), PDF_COLORS['text']),
            ('BACKGROUND', (0, 0), (-1, 0), PDF_COLORS['header_bg']),
            ('TEXTCOLOR', (0, 0), (-1, 0), PDF_COLORS['text']),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('LINEBELOW', (0, 0), (-1, 0), 1.0, PDF_COLORS['line']),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [PDF_COLORS['white'], PDF_COLORS['zebra']]),
        ]
        color_table.setStyle(TableStyle(style_cmds))
        story.append(color_table)

    return build_standard_pdf(story, pagesize=A4, output=output)
