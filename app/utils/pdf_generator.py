from reportlab.lib.pagesizes import A4, A5, letter, landscape
from reportlab.lib.units import cm, mm
from reportlab.lib import colors
from reportlab.platypus import (
    SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image, Flowable, KeepTogether, PageBreak,
)
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as pdf_canvas
from flask import current_app
from io import BytesIO
from datetime import datetime
import os
from PIL import Image as PILImage
from app.utils.qr_code import (
    generate_qr_code_bytes,
    generate_qr_code_inverted_bytes,
    generate_qr_code_with_logo_bytes,
    generate_product_qr_code,
    generate_borrow_qr_code,
    generate_set_qr_code,
)
from app.utils.lengths import format_length_from_meters, parse_length_to_meters
from app.utils.color_mapping import (
    get_color_for_length,
    get_color_sequence_for_length,
    initialize_color_mappings,
)


# ---------------------------------------------------------------------------
# Design tokens — einheitliches Portal-PDF-System
# ---------------------------------------------------------------------------

PDF_COLORS = {
    'text': colors.HexColor('#1a1d21'),
    'text_muted': colors.HexColor('#6c757d'),
    'text_secondary': colors.HexColor('#495057'),
    'header_bg': colors.HexColor('#f0f2f5'),
    'zebra': colors.HexColor('#f8f9fa'),
    'line': colors.HexColor('#dee2e6'),
    'line_soft': colors.HexColor('#e9ecef'),
    'footer': colors.HexColor('#868e96'),
    'white': colors.white,
    'card_bg': colors.white,
    'default_accent': colors.HexColor('#0d6efd'),
}


def get_pdf_accent_color():
    """Portal-Akzentfarbe aus SystemSettings (dezent nutzen, nie als Tabellen-Vollfläche)."""
    try:
        from app.models.settings import SystemSettings
        setting = SystemSettings.query.filter_by(key='default_accent_color').first()
        if setting and setting.value and setting.value.strip():
            return colors.HexColor(setting.value.strip())
    except Exception:
        pass
    return PDF_COLORS['default_accent']


def pdf_paragraph_styles():
    """Gemeinsame Paragraph-Styles für alle Portal-PDFs."""
    base = getSampleStyleSheet()
    return {
        'title': ParagraphStyle(
            'PdfSysTitle',
            parent=base['Heading1'],
            fontSize=17,
            leading=21,
            textColor=PDF_COLORS['text'],
            fontName='Helvetica-Bold',
            spaceAfter=2,
        ),
        'subtitle': ParagraphStyle(
            'PdfSysSubtitle',
            parent=base['Normal'],
            fontSize=10,
            leading=12,
            textColor=PDF_COLORS['text_muted'],
        ),
        'section': ParagraphStyle(
            'PdfSysSection',
            parent=base['Normal'],
            fontSize=11,
            leading=14,
            fontName='Helvetica-Bold',
            textColor=PDF_COLORS['text'],
            spaceBefore=0.15 * cm,
            spaceAfter=0.2 * cm,
        ),
        'body': ParagraphStyle(
            'PdfSysBody',
            parent=base['Normal'],
            fontSize=10,
            leading=13,
            textColor=PDF_COLORS['text'],
        ),
        'muted': ParagraphStyle(
            'PdfSysMuted',
            parent=base['Normal'],
            fontSize=9,
            leading=12,
            textColor=PDF_COLORS['text_muted'],
        ),
        'caption': ParagraphStyle(
            'PdfSysCaption',
            parent=base['Normal'],
            fontSize=8,
            leading=10,
            textColor=PDF_COLORS['text_muted'],
            alignment=TA_CENTER,
        ),
    }


class AccentLine(Flowable):
    """Dünne Akzentlinie unter dem Dokumentkopf."""

    def __init__(self, width, height=1.5, color=None):
        Flowable.__init__(self)
        self.width = width
        self.height = height
        self.color = color or get_pdf_accent_color()

    def wrap(self, availWidth, availHeight):
        self.width = min(self.width, availWidth)
        return self.width, self.height

    def draw(self):
        self.canv.saveState()
        self.canv.setStrokeColor(self.color)
        self.canv.setFillColor(self.color)
        self.canv.setLineWidth(0)
        self.canv.roundRect(0, 0, self.width, self.height, min(self.height / 2, 1), fill=1, stroke=0)
        self.canv.restoreState()


class RoundedBox(Flowable):
    """Inhalt in weich abgerundeter Karte (Portal-Pill-Look)."""

    def __init__(
        self,
        inner,
        width,
        padding=7,
        radius=8,
        fill_color=None,
        stroke_color=None,
        stroke_width=0.6,
    ):
        Flowable.__init__(self)
        self.inner = inner
        self.box_width = width
        self.padding = padding
        self.radius = radius
        self.fill_color = fill_color if fill_color is not None else PDF_COLORS['card_bg']
        self.stroke_color = stroke_color if stroke_color is not None else PDF_COLORS['line']
        self.stroke_width = stroke_width

    def wrap(self, availWidth, availHeight):
        w = min(self.box_width, availWidth)
        inner_w = max(w - 2 * self.padding, 1)
        iw, ih = self.inner.wrap(inner_w, availHeight - 2 * self.padding)
        self._inner_w = iw
        self._inner_h = ih
        self.width = w
        self.height = ih + 2 * self.padding
        return self.width, self.height

    def draw(self):
        c = self.canv
        c.saveState()
        c.setFillColor(self.fill_color)
        c.setStrokeColor(self.stroke_color)
        c.setLineWidth(self.stroke_width)
        c.roundRect(0, 0, self.width, self.height, self.radius, fill=1, stroke=1)
        c.restoreState()
        self.inner.drawOn(c, self.padding, self.padding)


class DashedLine(Flowable):
    """Custom Flowable für gestrichelte Linien."""
    def __init__(self, width, height, color, dash_array=[3, 2], horizontal=True):
        Flowable.__init__(self)
        self.width = width
        self.height = height
        self.color = color
        self.dash_array = dash_array
        self.horizontal = horizontal
    
    def draw(self):
        """Zeichnet eine gestrichelte Linie."""
        self.canv.saveState()
        self.canv.setStrokeColor(self.color)
        self.canv.setDash(self.dash_array)
        self.canv.setLineWidth(0.5)
        
        if self.horizontal:
            # Horizontale Linie
            self.canv.line(0, self.height / 2, self.width, self.height / 2)
        else:
            # Vertikale Linie
            self.canv.line(self.width / 2, 0, self.width / 2, self.height)
        
        self.canv.restoreState()


def _normalize_color_sequence(stripe_colors):
    """Normalisiert eine einzelne Hex-Farbe oder Farbsequenz zu einer Liste von ReportLab-Colors."""
    if isinstance(stripe_colors, (list, tuple)):
        raw_list = list(stripe_colors)
    elif stripe_colors:
        raw_list = [stripe_colors]
    else:
        raw_list = []

    parsed = []
    for hex_val in raw_list:
        try:
            parsed.append(colors.HexColor(hex_val))
        except Exception:
            parsed.append(colors.HexColor('#888888'))
    return parsed or [colors.HexColor('#888888')]


def _draw_color_boxes_band(canvas, x, y, width, height, color_list, *, box_gap=1.6,
                           border_color=None):
    """Zeichnet 1..N klar getrennte Farbkästchen nebeneinander."""
    n = len(color_list)
    if n <= 0 or width <= 0 or height <= 0:
        return
    stroke_col = border_color or colors.HexColor('#D0D5DD')
    total_gap = box_gap * (n - 1)
    box_w = max(2.0, (width - total_gap) / n)
    canvas.setStrokeColor(stroke_col)
    canvas.setLineWidth(0.5)
    for idx, col in enumerate(color_list):
        bx = x + idx * (box_w + box_gap)
        canvas.setFillColor(col)
        canvas.rect(bx, y, box_w, height, fill=1, stroke=1)


class CableLabelFlowable(Flowable):
    """
    Kabel-Fahnenetikett: [FARBKÄSTCHEN][QR weiß/schwarz][TEXT weiß/schwarz][FARBKÄSTCHEN]
    Kann um ein Kabel gefaltet werden – eine Seite QR, andere Seite Text.
    """
    def __init__(self, product, qr_bytes, stripe_colors, label_width, label_height, header_text=''):
        Flowable.__init__(self)
        self.product = product
        self.qr_bytes = qr_bytes
        self.header_text = (header_text or '').strip()[:24]
        self.color_list = _normalize_color_sequence(stripe_colors)
        self.stripe_color = self.color_list[0]
        self.width = label_width
        self.height = label_height

    def draw(self):
        c = self.canv
        lw = self.width
        lh = self.height
        n_boxes = len(self.color_list)
        sw = 1.45 * cm if n_boxes >= 3 else 1.2 * cm  # Streifenbereich für 1..4 Kästchen
        pad = 0.08 * cm

        # Schwarzer Hintergrund (inkl. Zwischenräume zwischen Kästchen)
        c.setFillColor(colors.black)
        c.rect(0, 0, lw, lh, fill=1, stroke=0)

        # Linke & rechte Farbkästchen
        box_area_w = sw - 2 * pad
        box_h = lh - 2 * pad
        _draw_color_boxes_band(c, pad, pad, box_area_w, box_h, self.color_list, box_gap=1.6)
        _draw_color_boxes_band(c, lw - sw + pad, pad, box_area_w, box_h, self.color_list, box_gap=1.6)

        # QR-Code (weiß auf schwarz) – quadratisch, füllt fast die volle Höhe
        qr_margin = 3
        qr_size = lh - 2 * qr_margin
        qr_x = sw + qr_margin
        qr_y = qr_margin
        c.drawImage(ImageReader(BytesIO(self.qr_bytes)), qr_x, qr_y, qr_size, qr_size)

        # Textbereich (weiß auf schwarz)
        c.setFillColor(colors.white)
        text_x = sw + qr_size + qr_margin * 2 + 4

        # Erste Zeile (fett): konfigurierter kurzer Kopftext oder Produktname
        top_text = self.header_text or self.product.name or str(self.product.id)
        if len(top_text) > 16:
            top_text = top_text[:15] + u'…'
        c.setFont('Helvetica-Bold', 8)
        c.drawString(text_x, lh * 0.70, top_text)

        # Inventar-Nr. bzw. Portal-Produkt-ID (ohne "ID:")
        display_id = _get_product_display_id(self.product)
        c.setFont('Helvetica', 7)
        c.drawString(text_x, lh * 0.46, display_id)

        # Länge mit Farbkästchen-Indikatoren
        if self.product.length:
            length_str = _format_length(self.product.length)
            dot_size = 5.5
            dot_gap = 1.5
            dot_y = lh * 0.19
            c.setStrokeColor(colors.HexColor('#D0D5DD'))
            c.setLineWidth(0.4)
            for idx, col in enumerate(self.color_list):
                c.setFillColor(col)
                c.rect(text_x + idx * (dot_size + dot_gap), dot_y, dot_size, dot_size, fill=1, stroke=1)
            text_offset = len(self.color_list) * (dot_size + dot_gap) + 3
            c.setFillColor(colors.white)
            c.setFont('Helvetica-Bold', 8)
            c.drawString(text_x + text_offset, lh * 0.17, length_str)

        # Gestrichelter Schnittrahmen
        c.setStrokeColor(colors.HexColor('#aaaaaa'))
        c.setDash([2, 2])
        c.setLineWidth(0.4)
        c.rect(0, 0, lw, lh, fill=0, stroke=1)
        c.setDash([])


class CableWrapLabelFlowable(Flowable):
    """
    Kabel-Wickeletikett (kompakt, invertiert, 2 Stück nebeneinander):
    [FARBKÄSTCHEN][Länge & Kopftext & ID + weißer Code-128 Barcode auf Schwarz]
    """
    def __init__(self, product, barcode_value, stripe_colors, label_width, label_height, header_text=''):
        Flowable.__init__(self)
        self.product = product
        self.barcode_value = barcode_value
        self.header_text = (header_text or '').strip()[:24]
        self.color_list = _normalize_color_sequence(stripe_colors)
        self.stripe_color = self.color_list[0]
        self.width = label_width
        self.height = label_height

    def draw(self):
        from reportlab.graphics.barcode import createBarcodeDrawing

        c = self.canv
        lw = self.width
        lh = self.height
        n_boxes = len(self.color_list)
        outer_pad = 0.08 * cm
        box_gap = 0.06 * cm
        box_w = 0.65 * cm if n_boxes == 1 else 0.46 * cm
        sw = outer_pad * 2 + n_boxes * box_w + max(0, n_boxes - 1) * box_gap

        # Schwarzer Hintergrund (invertiert)
        c.setFillColor(colors.black)
        c.rect(0, 0, lw, lh, fill=1, stroke=0)

        # Farbkästchen nur auf der linken Seite
        box_area_w = sw - 2 * outer_pad
        box_y = 0.12 * cm
        box_h = lh - 2 * box_y
        _draw_color_boxes_band(c, outer_pad, box_y, box_area_w, box_h, self.color_list, box_gap=box_gap)

        # Beschriftung oben in einer Zeile: Länge | mittiger Text | Produkt-ID / Inventar-Nr.
        pad_x = 0.15 * cm
        inner_left = sw + pad_x
        inner_right = lw - 0.18 * cm
        inner_w = inner_right - inner_left
        text_y = lh - 0.50 * cm

        c.setFillColor(colors.white)
        display_id = _get_product_display_id(self.product)
        left_w = 0.0
        right_w = 0.0
        if self.product.length:
            length_str = _format_length(self.product.length)
            c.setFont('Helvetica-Bold', 8.5)
            c.drawString(inner_left, text_y, length_str)
            left_w = c.stringWidth(length_str, 'Helvetica-Bold', 8.5)
            c.setFont('Helvetica-Bold', 8)
            c.drawRightString(inner_right, text_y, display_id)
            right_w = c.stringWidth(display_id, 'Helvetica-Bold', 8)
        elif self.header_text:
            c.setFont('Helvetica-Bold', 8)
            c.drawRightString(inner_right, text_y, display_id)
            right_w = c.stringWidth(display_id, 'Helvetica-Bold', 8)
        else:
            c.setFont('Helvetica-Bold', 8.5)
            c.drawCentredString(inner_left + inner_w / 2, text_y, display_id)

        if self.header_text:
            header_size = 7.5 if len(self.header_text) <= 14 else 6.5
            max_header_w = max(0.0, inner_w - left_w - right_w - 8)
            header_to_draw = self.header_text
            while header_to_draw and c.stringWidth(header_to_draw, 'Helvetica-Bold', header_size) > max_header_w:
                if len(header_to_draw) <= 2:
                    header_to_draw = ''
                    break
                header_to_draw = header_to_draw[:-2] + u'…'
            if header_to_draw:
                center_x = inner_left + left_w + (inner_w - left_w - right_w) / 2
                c.setFont('Helvetica-Bold', header_size)
                c.drawCentredString(center_x, text_y, header_to_draw)

        # Weißer 1D-Barcode (Code-128) auf schwarzem Grund
        barcode_h = min(1.30 * cm, lh - 0.80 * cm)
        barcode_w = min(inner_w, 5.8 * cm)
        drawing = createBarcodeDrawing(
            'Code128',
            value=self.barcode_value,
            barHeight=barcode_h,
            width=barcode_w,
            humanReadable=False,
            barFillColor=colors.white,
        )
        barcode_x = inner_left + max(0, (inner_w - float(drawing.width)) / 2)
        barcode_y = 0.18 * cm
        drawing.drawOn(c, barcode_x, barcode_y)

        # Gestrichelter Schnittrahmen
        c.setStrokeColor(colors.HexColor('#aaaaaa'))
        c.setDash([2, 2])
        c.setLineWidth(0.4)
        c.rect(0, 0, lw, lh, fill=0, stroke=1)
        c.setDash([])


def _format_length(value):
    """Gibt eine konsistente Meter-Darstellung zurück."""
    meters = parse_length_to_meters(value)
    if meters is None:
        return value or '-'
    formatted = format_length_from_meters(meters)
    return formatted or (value or '-')


def get_logo_path():
    """Holt den Pfad zum Portal-Logo aus SystemSettings oder Konfiguration."""
    # Try to get portal logo from SystemSettings first
    try:
        from app.models.settings import SystemSettings
        portal_logo_setting = SystemSettings.query.filter_by(key='portal_logo').first()
        if portal_logo_setting and portal_logo_setting.value:
            # Portal logo is stored in uploads/system/
            project_root = os.path.dirname(current_app.root_path)
            logo_path = os.path.join(project_root, current_app.config['UPLOAD_FOLDER'], 'system', portal_logo_setting.value)
            if os.path.exists(logo_path):
                return logo_path
    except:
        pass
    
    # Fallback to config
    logo_path = current_app.config.get('APP_LOGO', 'static/img/logo.png')
    
    # Wenn der Pfad mit 'static/' beginnt, entferne es (Flask fügt es automatisch hinzu)
    if logo_path.startswith('static/'):
        logo_path = logo_path[7:]
    
    # Konvertiere zu absolutem Pfad
    static_folder = current_app.static_folder
    full_path = os.path.join(static_folder, logo_path)
    
    # Prüfe ob Logo existiert
    if os.path.exists(full_path):
        return full_path
    return None


def get_portal_name():
    """Portalname aus SystemSettings, sonst APP_NAME."""
    try:
        from app.models.settings import SystemSettings
        portal_name_setting = SystemSettings.query.filter_by(key='portal_name').first()
        if portal_name_setting and portal_name_setting.value and portal_name_setting.value.strip():
            return portal_name_setting.value.strip()
    except Exception:
        pass
    return current_app.config.get('APP_NAME', 'Prismateams')


def build_standard_header(title, subtitle=None, pagesize=A4, logo_size=2.0 * cm,
                          content_width=None, show_logo=True, show_accent=True,
                          logo_align='left', module_key=None, custom_logo_path=None):
    """
    Einheitlicher PDF-Kopf: Portal-Logo und Titel (optional Untertitel),
    darunter dezente Akzentlinie. show_logo=False für QR-Bögen.
    logo_align: 'left' (Standard) oder 'right' (z. B. Protokolle).
    """
    if show_logo and module_key:
        from app.utils.pdf_letterhead import should_render_pdf_letterhead
        if should_render_pdf_letterhead(module_key):
            show_logo = False

    ps = pdf_paragraph_styles()
    usable_width = content_width if content_width is not None else (pagesize[0] - 4 * cm)

    text_block = [Paragraph(title, ps['title'])]
    if subtitle:
        text_block.append(Paragraph(subtitle, ps['subtitle']))

    logo_cell = ''
    if show_logo:
        logo_path = (
            custom_logo_path
            if (custom_logo_path and os.path.isfile(custom_logo_path))
            else get_logo_path()
        )
        if logo_path:
            try:
                logo_cell = Image(logo_path, width=logo_size, height=logo_size, kind='proportional')
            except Exception:
                logo_cell = ''

    if show_logo and logo_cell != '':
        logo_col = logo_size + 0.6 * cm
        text_col = max(usable_width - logo_col, 8 * cm)
        if logo_align == 'right':
            header = Table([[text_block, logo_cell]], colWidths=[text_col, logo_col])
            header.setStyle(TableStyle([
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('ALIGN', (0, 0), (0, 0), 'LEFT'),
                ('ALIGN', (1, 0), (1, 0), 'RIGHT'),
                ('LEFTPADDING', (0, 0), (-1, -1), 0),
                ('RIGHTPADDING', (0, 0), (-1, -1), 0),
                ('TOPPADDING', (0, 0), (-1, -1), 0),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
            ]))
        else:
            header = Table([[logo_cell, text_block]], colWidths=[logo_col, text_col])
            header.setStyle(TableStyle([
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
                ('LEFTPADDING', (0, 0), (-1, -1), 0),
                ('RIGHTPADDING', (0, 0), (-1, -1), 0),
                ('TOPPADDING', (0, 0), (-1, -1), 0),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
            ]))
    else:
        header = Table([[text_block]], colWidths=[usable_width])
        header.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
            ('TOPPADDING', (0, 0), (-1, -1), 0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
        ]))

    if not show_accent:
        return header

    parts = [header, Spacer(1, 0.22 * cm), AccentLine(usable_width)]
    return KeepTogether(parts)


def standard_table_style(header=True):
    """
    Moderner Portal-Tabellenstil: weicher Header, LINEBELOW statt hartem Grid,
    pill-ähnliches Padding — kein vollflächiges Blau.
    """
    style = [
        ('BOX', (0, 0), (-1, -1), 0.6, PDF_COLORS['line']),
        ('LINEBELOW', (0, 0), (-1, -2), 0.4, PDF_COLORS['line_soft']),
        ('FONTSIZE', (0, 0), (-1, -1), 9),
        ('LEADING', (0, 0), (-1, -1), 12),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 7),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 7),
        ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ('RIGHTPADDING', (0, 0), (-1, -1), 8),
        ('FONTNAME', (0, 0), (-1, -1), 'Helvetica'),
        ('TEXTCOLOR', (0, 0), (-1, -1), PDF_COLORS['text']),
        ('BACKGROUND', (0, 1), (-1, -1), PDF_COLORS['white']),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [PDF_COLORS['white'], PDF_COLORS['zebra']]),
    ]
    if header:
        style.extend([
            ('BACKGROUND', (0, 0), (-1, 0), PDF_COLORS['header_bg']),
            ('TEXTCOLOR', (0, 0), (-1, 0), PDF_COLORS['text']),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('LINEBELOW', (0, 0), (-1, 0), 1.0, PDF_COLORS['line']),
        ])
    return TableStyle(style)


def inventory_table_style(header=True):
    """Alias für Abwärtskompatibilität — nutzt standard_table_style."""
    return standard_table_style(header=header)


def meta_kv_table_style():
    """Key/Value-Metadaten (Ausleihe, Rückgabe, Inventur)."""
    return TableStyle([
        ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
        ('FONTNAME', (1, 0), (1, -1), 'Helvetica'),
        ('FONTSIZE', (0, 0), (-1, -1), 10),
        ('TEXTCOLOR', (0, 0), (0, -1), PDF_COLORS['text_secondary']),
        ('TEXTCOLOR', (1, 0), (1, -1), PDF_COLORS['text']),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ('LINEBELOW', (0, 0), (-1, -2), 0.3, PDF_COLORS['line_soft']),
    ])


def _qr_block(qr_payload, label='QR-Code', size=4.0 * cm):
    """Zentrierter QR in weicher Karte für Inventar-Belege."""
    ps = pdf_paragraph_styles()
    label_style = ParagraphStyle(
        'InvQrLabel',
        parent=ps['section'],
        fontSize=10,
        alignment=TA_CENTER,
        spaceAfter=0.15 * cm,
        spaceBefore=0,
    )
    caption_style = ParagraphStyle(
        'InvQrCaption',
        parent=ps['caption'],
        fontSize=7,
        leading=9,
    )
    qr_bytes = generate_qr_code_bytes(qr_payload, box_size=8, border=2)
    qr_image = Image(BytesIO(qr_bytes), width=size, height=size)
    inner = Table(
        [[Paragraph(label, label_style)], [qr_image], [Paragraph(str(qr_payload), caption_style)]],
        colWidths=[size + 0.6 * cm],
    )
    inner.setStyle(TableStyle([
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 2),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
        ('LEFTPADDING', (0, 0), (-1, -1), 2),
        ('RIGHTPADDING', (0, 0), (-1, -1), 2),
    ]))
    return RoundedBox(
        inner,
        width=size + 1.4 * cm,
        padding=8,
        radius=10,
        fill_color=PDF_COLORS['zebra'],
        stroke_color=PDF_COLORS['line'],
    )


class StandardFooterCanvas(pdf_canvas.Canvas):
    """Canvas mit Fußzeile und Seitenzahl im Format X/Y."""

    def __init__(self, *args, **kwargs):
        pdf_canvas.Canvas.__init__(self, *args, **kwargs)
        self._saved_page_states = []
        self.pdf_created_at = datetime.now().strftime('%d.%m.%Y %H:%M')
        self.pdf_portal_name = 'Prismateams'
        self.pdf_left_margin = 2 * cm
        self.pdf_right_margin = 2 * cm

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        page_count = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_footer(page_count)
            pdf_canvas.Canvas.showPage(self)
        pdf_canvas.Canvas.save(self)

    def _draw_footer(self, page_count):
        page_width, _ = self._pagesize
        left = self.pdf_left_margin
        right = page_width - self.pdf_right_margin
        y = 1.15 * cm
        line_y = y + 0.4 * cm

        self.saveState()
        self.setStrokeColor(PDF_COLORS['line'])
        self.setLineWidth(0.5)
        self.line(left, line_y, right, line_y)

        self.setFillColor(PDF_COLORS['footer'])
        self.setFont('Helvetica', 8)
        self.drawString(left, y, f"Erstellt am {self.pdf_created_at}")
        self.drawCentredString(page_width / 2.0, y, f"© {self.pdf_portal_name}")
        self.drawRightString(right, y, f"{self._pageNumber}/{page_count}")
        self.restoreState()


def draw_standard_footer(canvas, doc):
    """
    Einheitlicher PDF-Fuß (Fallback ohne Gesamtseitenzahl).
    Bevorzugt StandardFooterCanvas über build_standard_pdf nutzen.
    """
    canvas.saveState()
    page_width, _ = doc.pagesize
    left = doc.leftMargin
    right = page_width - doc.rightMargin
    y = 1.15 * cm
    line_y = y + 0.4 * cm

    canvas.setStrokeColor(PDF_COLORS['line'])
    canvas.setLineWidth(0.5)
    canvas.line(left, line_y, right, line_y)

    canvas.setFillColor(PDF_COLORS['footer'])
    canvas.setFont('Helvetica', 8)

    created_at = getattr(doc, 'pdf_created_at', None) or datetime.now().strftime('%d.%m.%Y %H:%M')
    portal_name = getattr(doc, 'pdf_portal_name', None) or 'Prismateams'
    page_count = getattr(doc, 'pdf_page_count', None)

    canvas.drawString(left, y, f"Erstellt am {created_at}")
    canvas.drawCentredString(page_width / 2.0, y, f"© {portal_name}")
    page_label = (
        f"{canvas.getPageNumber()}/{page_count}"
        if page_count
        else str(canvas.getPageNumber())
    )
    canvas.drawRightString(right, y, page_label)
    canvas.restoreState()


def build_standard_pdf(story, pagesize=A4, leftMargin=2 * cm, rightMargin=2 * cm,
                       topMargin=1.5 * cm, bottomMargin=2 * cm, output=None,
                       module_key=None, force_letterhead=False):
    """Baut PDF mit Standard-Footer und Seitenzahl X/Y auf jeder Seite."""
    if output is None:
        output = BytesIO()

    if module_key or force_letterhead:
        from app.utils.pdf_letterhead import prepend_pdf_letterhead
        story = prepend_pdf_letterhead(
            story,
            pagesize,
            leftMargin,
            rightMargin,
            module_key,
            top_margin=topMargin,
            force=force_letterhead,
        )

    doc = SimpleDocTemplate(
        output,
        pagesize=pagesize,
        leftMargin=leftMargin,
        rightMargin=rightMargin,
        topMargin=topMargin,
        bottomMargin=bottomMargin,
    )
    created_at = datetime.now().strftime('%d.%m.%Y %H:%M')
    try:
        portal_name = get_portal_name()
    except Exception:
        portal_name = 'Prismateams'

    doc.pdf_created_at = created_at
    doc.pdf_portal_name = portal_name

    def _canvas_maker(filename, **kwargs):
        canvas_obj = StandardFooterCanvas(filename, **kwargs)
        canvas_obj.pdf_created_at = created_at
        canvas_obj.pdf_portal_name = portal_name
        canvas_obj.pdf_left_margin = leftMargin
        canvas_obj.pdf_right_margin = rightMargin
        return canvas_obj

    doc.build(story, canvasmaker=_canvas_maker)

    if isinstance(output, BytesIO):
        output.seek(0)
    return output


def generate_music_wish_pdf(public_url, output=None):
    """
    Generiert eine A5-PDF für Musikwünsche mit QR-Code und Link.
    Einheitliches Layout: Standard-Kopf, Footer, Portal-Look.
    """
    if output is None:
        output = BytesIO()

    usable = A5[0] - 3 * cm
    ps = pdf_paragraph_styles()
    story = [
        build_standard_header(
            "Musikwünsche?",
            subtitle="Hier scannen und suchen",
            pagesize=A5,
            logo_size=2.0 * cm,
            content_width=usable,
            module_key='module_music',
        ),
        Spacer(1, 0.7 * cm),
    ]

    qr_bytes = generate_qr_code_bytes(public_url, box_size=8, border=3)
    qr_size = 5.5 * cm
    qr_image = Image(BytesIO(qr_bytes), width=qr_size, height=qr_size)
    qr_inner = Table([[qr_image]], colWidths=[qr_size])
    qr_inner.setStyle(TableStyle([
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ('TOPPADDING', (0, 0), (-1, -1), 0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
    ]))
    story.append(RoundedBox(
        qr_inner,
        width=usable,
        padding=14,
        radius=12,
        fill_color=PDF_COLORS['zebra'],
        stroke_color=PDF_COLORS['line'],
    ))
    story.append(Spacer(1, 0.55 * cm))

    link_style = ParagraphStyle(
        'MusicWishLink',
        parent=ps['muted'],
        fontSize=9,
        alignment=TA_CENTER,
        leading=12,
        wordWrap='CJK',
    )
    story.append(Paragraph(public_url, link_style))

    return build_standard_pdf(
        story,
        pagesize=A5,
        leftMargin=1.5 * cm,
        rightMargin=1.5 * cm,
        topMargin=1.3 * cm,
        bottomMargin=1.8 * cm,
        output=output,
        module_key='module_music',
    )


def generate_guest_credentials_pdf(full_name, username, password, login_url, output=None):
    """
    A5-PDF mit Gast-Zugangsdaten: Portal-Kopf, Credentials-Karte, QR + Login-Link.
    """
    if output is None:
        output = BytesIO()

    usable = A5[0] - 3 * cm
    ps = pdf_paragraph_styles()
    portal = get_portal_name()
    display_name = (full_name or '').strip() or 'Gast'

    story = [
        build_standard_header(
            "Gast-Zugang",
            subtitle=portal,
            pagesize=A5,
            logo_size=2.0 * cm,
            content_width=usable,
        ),
        Spacer(1, 0.45 * cm),
        Paragraph(
            f"Zugangsdaten für <b>{display_name}</b>",
            ParagraphStyle(
                'GuestCredIntro',
                parent=ps['body'],
                fontSize=11,
                leading=14,
                alignment=TA_CENTER,
            ),
        ),
        Spacer(1, 0.4 * cm),
    ]

    label_style = ParagraphStyle(
        'GuestCredLabel',
        parent=ps['caption'],
        fontSize=8,
        textColor=PDF_COLORS['text_muted'],
        spaceAfter=1,
    )
    value_style = ParagraphStyle(
        'GuestCredValue',
        parent=ps['body'],
        fontName='Courier',
        fontSize=11,
        leading=14,
        spaceAfter=8,
    )
    password_style = ParagraphStyle(
        'GuestCredPassword',
        parent=value_style,
        fontName='Courier-Bold',
        fontSize=14,
        leading=17,
        spaceAfter=0,
    )

    cred_inner = Table(
        [
            [Paragraph('Benutzername / E-Mail', label_style)],
            [Paragraph(str(username or ''), value_style)],
            [Paragraph('Passwort', label_style)],
            [Paragraph(str(password or ''), password_style)],
        ],
        colWidths=[usable - 1.2 * cm],
    )
    cred_inner.setStyle(TableStyle([
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ('TOPPADDING', (0, 0), (-1, -1), 0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
    ]))
    story.append(RoundedBox(
        cred_inner,
        width=usable,
        padding=14,
        radius=12,
        fill_color=PDF_COLORS['zebra'],
        stroke_color=PDF_COLORS['line'],
    ))
    story.append(Spacer(1, 0.45 * cm))

    qr_bytes = generate_qr_code_bytes(login_url, box_size=8, border=2)
    qr_size = 4.2 * cm
    qr_image = Image(BytesIO(qr_bytes), width=qr_size, height=qr_size)
    qr_label = ParagraphStyle(
        'GuestQrLabel',
        parent=ps['section'],
        fontSize=10,
        alignment=TA_CENTER,
        spaceAfter=0.15 * cm,
    )
    qr_caption = ParagraphStyle(
        'GuestQrCaption',
        parent=ps['caption'],
        fontSize=7,
        leading=9,
        alignment=TA_CENTER,
        wordWrap='CJK',
    )
    qr_inner = Table(
        [
            [Paragraph('Zur Website / Login', qr_label)],
            [qr_image],
            [Paragraph(str(login_url or ''), qr_caption)],
        ],
        colWidths=[usable - 1.2 * cm],
    )
    qr_inner.setStyle(TableStyle([
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), 2),
        ('RIGHTPADDING', (0, 0), (-1, -1), 2),
        ('TOPPADDING', (0, 0), (-1, -1), 2),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
    ]))
    story.append(RoundedBox(
        qr_inner,
        width=usable,
        padding=12,
        radius=12,
        fill_color=PDF_COLORS['card_bg'],
        stroke_color=PDF_COLORS['line'],
    ))
    story.append(Spacer(1, 0.35 * cm))
    story.append(Paragraph(
        'Zugangsdaten sicher aufbewahren und nicht weitergeben.',
        ParagraphStyle(
            'GuestCredNote',
            parent=ps['muted'],
            fontSize=8,
            alignment=TA_CENTER,
            leading=10,
        ),
    ))

    return build_standard_pdf(
        story,
        pagesize=A5,
        leftMargin=1.5 * cm,
        rightMargin=1.5 * cm,
        topMargin=1.3 * cm,
        bottomMargin=1.8 * cm,
        output=output,
        module_key='module_music',
    )


def generate_borrow_receipt_pdf(borrow_transactions, output=None):
    """
    Generiert einen Ausleihschein-PDF für Checkout oder Legacy-BorrowTransactions.
    Einheitliches Layout: Logo, Titel, Tabelle, QR, Standard-Footer.
    """
    from app.models.inventory import Checkout

    styles = getSampleStyleSheet()
    ps = pdf_paragraph_styles()
    stand = datetime.now().strftime('%d.%m.%Y')

    # --- Checkout path ---
    if isinstance(borrow_transactions, Checkout):
        checkout = borrow_transactions
        story = [
            build_standard_header(
                "Ausleihschein / Packliste",
                subtitle=f"Stand: {stand}",
                pagesize=A4,
                logo_size=2.0 * cm,
                module_key='module_inventory',
            ),
            Spacer(1, 0.4 * cm),
        ]

        details_data = [
            ['Ausleihdatum', checkout.start_date.strftime('%d.%m.%Y %H:%M') if checkout.start_date else '—'],
            ['Vorgangsnummer', checkout.checkout_number],
            ['Projekt / Veranstaltung', checkout.event_name or '—'],
            ['Verantwortlicher', checkout.borrower_name or '—'],
            ['Kontakt-E-Mail', checkout.contact_email or '—'],
            ['Rückgabe bis', checkout.end_date.strftime('%d.%m.%Y %H:%M') if checkout.end_date else '—'],
            ['Status', checkout.status or '—'],
        ]
        details_table = Table(details_data, colWidths=[5.2 * cm, 6.3 * cm])
        details_table.setStyle(meta_kv_table_style())

        qr_payload = checkout.qr_code_data or generate_borrow_qr_code(checkout.checkout_number)
        top = Table([[details_table, _qr_block(qr_payload, 'Rückgabe-QR')]], colWidths=[11.8 * cm, 5.4 * cm])
        top.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('ALIGN', (1, 0), (1, 0), 'RIGHT'),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ]))
        story.append(top)
        story.append(Spacer(1, 0.5 * cm))
        story.append(Paragraph("Ausgeliehene Artikel", ps['section']))

        items_data = [['Nr.', 'Produktname', 'ID', 'Länge', 'Zurück']]
        for idx, item in enumerate(checkout.items, 1):
            product = item.product
            length_str = _format_length(product.length) if product and product.length else '—'
            items_data.append([
                str(idx),
                Paragraph(product.name if product else '—', styles['Normal']),
                str(product.id) if product else '—',
                length_str,
                item.returned_at.strftime('%d.%m.%Y') if item.returned_at else 'unterwegs',
            ])
        items_table = Table(items_data, colWidths=[1.1 * cm, 7.2 * cm, 2.2 * cm, 2.5 * cm, 3.2 * cm], repeatRows=1)
        items_table.setStyle(standard_table_style())
        story.append(items_table)
        story.append(Spacer(1, 0.35 * cm))
        end_txt = checkout.end_date.strftime('%d.%m.%Y %H:%M') if checkout.end_date else '—'
        story.append(Paragraph(
            f"Bitte beachten Sie das Rückgabedatum: <b>{end_txt}</b>. "
            f"Der QR-Code dient zur schnellen Rückgabe am Scanner.",
            ps['muted'],
        ))
        return build_standard_pdf(story, pagesize=A4, output=output, module_key='module_inventory')

    # --- Legacy BorrowTransaction list ---
    if not isinstance(borrow_transactions, list):
        borrow_transactions = [borrow_transactions]
    if not borrow_transactions:
        raise ValueError("Keine Ausleihvorgänge zum Generieren des PDFs vorhanden.")

    first_transaction = borrow_transactions[0]
    borrower = first_transaction.borrower
    display_ref = first_transaction.borrow_group_id or first_transaction.transaction_number

    story = [
        build_standard_header("Ausleihschein", subtitle=f"Stand: {stand}", pagesize=A4, logo_size=2.0 * cm, module_key='module_inventory'),
        Spacer(1, 0.4 * cm),
    ]

    details_data = [
        ['Ausleihdatum', first_transaction.borrow_date.strftime('%d.%m.%Y %H:%M')],
        ['Vorgangsnummer', display_ref],
        ['Voraussichtliche Rückgabe', first_transaction.expected_return_date.strftime('%d.%m.%Y')],
        ['Ausleiher', f"{borrower.first_name} {borrower.last_name}" if borrower else '—'],
    ]
    if borrower and borrower.email:
        details_data.append(['E-Mail', borrower.email])

    details_table = Table(details_data, colWidths=[5.2 * cm, 6.3 * cm])
    details_table.setStyle(meta_kv_table_style())

    qr_data = generate_borrow_qr_code(first_transaction.transaction_number)
    top = Table([[details_table, _qr_block(qr_data, 'Rückgabe-QR')]], colWidths=[11.8 * cm, 5.4 * cm])
    top.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ALIGN', (1, 0), (1, 0), 'RIGHT'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
    ]))
    story.append(top)
    story.append(Spacer(1, 0.5 * cm))
    story.append(Paragraph("Ausgeliehene Artikel", ps['section']))

    items_data = [['Nr.', 'Produktname', 'Produkt-ID', 'Länge']]
    for idx, transaction in enumerate(borrow_transactions, 1):
        product = transaction.product
        length_str = _format_length(product.length) if product and product.length else '—'
        items_data.append([
            str(idx),
            Paragraph(product.name if product else '—', styles['Normal']),
            str(product.id) if product else '—',
            length_str,
        ])
    items_table = Table(items_data, colWidths=[1.5 * cm, 8.5 * cm, 3 * cm, 3.2 * cm], repeatRows=1)
    items_table.setStyle(standard_table_style())
    story.append(items_table)
    story.append(Spacer(1, 0.35 * cm))
    story.append(Paragraph(
        f"Bitte beachten Sie das voraussichtliche Rückgabedatum: "
        f"<b>{first_transaction.expected_return_date.strftime('%d.%m.%Y')}</b>.",
        ps['muted'],
    ))
    return build_standard_pdf(story, pagesize=A4, output=output, module_key='module_inventory')


def _append_device_style_qr_grid(story, items, *, stand, styles, get_qr_payload, get_name, continuation_title):
    """Geräte-Raster: kompakt, Logo im QR, nur Name darunter, Outline-Karten."""
    from reportlab.platypus import PageBreak

    # 4×5 = 20 Badges/Seite (vorher 3×4 = 12)
    qr_size = 2.35 * cm
    items_per_row = 4
    items_per_col = 5
    items_per_page = items_per_row * items_per_col
    col_w = 4.55 * cm
    cell_w = 4.3 * cm
    name_style = ParagraphStyle(
        'DeviceQrName', parent=styles['Normal'], fontSize=7, leading=8.5,
        alignment=TA_CENTER, fontName='Helvetica-Bold', textColor=PDF_COLORS['text'],
    )

    logo_path = get_logo_path()

    for page_start in range(0, len(items), items_per_page):
        if page_start > 0:
            story.append(PageBreak())
            story.append(build_standard_header(
                continuation_title,
                subtitle=f"Stand: {stand} · Fortsetzung",
                pagesize=A4,
                show_logo=False,
                content_width=A4[0] - 2.4 * cm,
            ))
            story.append(Spacer(1, 0.2 * cm))

        page_items = items[page_start:page_start + items_per_page]
        qr_data = []
        for row in range(items_per_col):
            row_cells = []
            for col in range(items_per_row):
                idx = row * items_per_row + col
                if idx < len(page_items):
                    item = page_items[idx]
                    qr_payload = get_qr_payload(item)
                    if logo_path:
                        qr_bytes = generate_qr_code_with_logo_bytes(
                            qr_payload, logo_path, box_size=8, border=1, logo_ratio=0.22
                        )
                    else:
                        qr_bytes = generate_qr_code_bytes(qr_payload, box_size=8, border=1)
                    qr_image = Image(BytesIO(qr_bytes), width=qr_size, height=qr_size)
                    item_name = (get_name(item) or '—')[:32]
                    name_para = Paragraph(item_name, name_style)
                    cell_inner = Table(
                        [[qr_image], [Spacer(1, 0.06 * cm)], [name_para]],
                        colWidths=[cell_w - 0.3 * cm],
                    )
                    cell_inner.setStyle(TableStyle([
                        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
                        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                        ('LEFTPADDING', (0, 0), (-1, -1), 0),
                        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
                        ('TOPPADDING', (0, 0), (-1, -1), 0),
                        ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
                    ]))
                    row_cells.append(RoundedBox(
                        cell_inner,
                        width=cell_w,
                        padding=4,
                        radius=7,
                        fill_color=PDF_COLORS['white'],
                        stroke_color=PDF_COLORS['line'],
                    ))
                else:
                    row_cells.append('')
            qr_data.append(row_cells)

        qr_table = Table(
            qr_data,
            colWidths=[col_w] * items_per_row,
            rowHeights=[3.55 * cm] * items_per_col,
        )
        qr_table.setStyle(TableStyle([
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('LEFTPADDING', (0, 0), (-1, -1), 2),
            ('RIGHTPADDING', (0, 0), (-1, -1), 2),
            ('TOPPADDING', (0, 0), (-1, -1), 2),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
        ]))
        story.append(qr_table)


def _get_product_display_id(product):
    """Liefert die angezeigte ID: eigene Inventar-Nr. (external_barcode) oder Portal-Produkt-ID."""
    ext = (getattr(product, 'external_barcode', None) or '').strip()
    return ext or str(product.id)


def _get_inventory_label_header_text():
    """Liest den optionalen kurzen Kopftext für Kabel-Wicklungs-Etiketten aus SystemSettings."""
    try:
        from app.models.settings import SystemSettings
        setting = SystemSettings.query.filter_by(key='inventory_label_header_text').first()
        if setting and setting.value:
            return setting.value.strip()[:24]
    except Exception:
        pass
    return ''


def _get_product_barcode_value(product):
    """Liefert den 1D-Barcode-Wert: eigene Inventar-Nr. oder Portal-Code PROD-{id}."""
    code = (getattr(product, 'external_barcode', None) or '').strip()
    if code:
        return code
    return f'PROD-{int(product.id)}'


def _get_cable_colors(product):
    """Ermittelt die Farbkästchen-Sequenz für eine Kabellänge (Fallback: Grau)."""
    if getattr(product, 'length', None):
        try:
            seq = get_color_sequence_for_length(product.length)
            if seq:
                return seq
        except Exception:
            pass
    return ['#888888']


def _get_cable_stripe_hex(product):
    """Ermittelt den primären Farbcode-Hexwert für eine Kabellänge (Fallback: Grau)."""
    return _get_cable_colors(product)[0]


def _append_cable_label_grid(story, products, *, label_w, label_h, labels_per_row, gap, build_label):
    """Baut ein einheitliches Etiketten-Tabellenraster für Kabeletiketten."""
    try:
        initialize_color_mappings()
    except Exception:
        pass

    rows = []
    row_data = []
    for product in products:
        row_data.append(build_label(product, _get_cable_colors(product)))
        if len(row_data) == labels_per_row:
            rows.append(list(row_data))
            row_data = []

    if row_data:
        while len(row_data) < labels_per_row:
            row_data.append('')
        rows.append(row_data)

    col_widths = [label_w + gap] * labels_per_row
    row_heights = [label_h + gap] * len(rows)
    table = Table(rows, colWidths=col_widths, rowHeights=row_heights)
    table.setStyle(TableStyle([
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ('TOPPADDING', (0, 0), (-1, -1), 0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
    ]))
    story.append(table)


def generate_qr_code_sheet_pdf(products=None, output=None, label_type='cable', sets=None):
    """
    Generiert einen QR-Code-Druckbogen für Produkte und/oder Sets.
    Footer Pflicht; Seitenkopf ohne Logo; Etiketten darunter.
    """
    products = list(products or [])
    sets = list(sets or [])
    if not products and not sets:
        raise ValueError("Keine Produkte oder Sets zum Generieren des QR-Code-Druckbogens vorhanden.")

    styles = getSampleStyleSheet()
    stand = datetime.now().strftime('%d.%m.%Y')
    parts = []
    if products:
        parts.append(f"{len(products)} Artikel")
    if sets:
        parts.append(f"{len(sets)} Sets")
    if label_type == 'cable' and products:
        title = "QR-Codes (Kabel – Fahne)"
    elif label_type == 'cable_wrap' and products:
        title = "Barcodes (Kabel – Wicklung)"
    elif products and not sets:
        title = "QR-Codes (Geräte)"
    elif sets and not products:
        title = "QR-Codes (Sets)"
    else:
        title = "QR-Codes"
    content_w = A4[0] - 2.4 * cm
    story = [
        build_standard_header(
            title,
            subtitle=f"Stand: {stand} · {' · '.join(parts)}",
            pagesize=A4,
            show_logo=True,
            content_width=content_w,
        ),
        Spacer(1, 0.3 * cm),
    ]

    if products and label_type == 'cable':
        label_w = 8.6 * cm
        label_h = 3.0 * cm
        header_text = _get_inventory_label_header_text()
        _append_cable_label_grid(
            story,
            products,
            label_w=label_w,
            label_h=label_h,
            labels_per_row=2,
            gap=0.3 * cm,
            build_label=lambda p, stripe_hex: CableLabelFlowable(
                p,
                generate_qr_code_inverted_bytes(generate_product_qr_code(p.id), box_size=6, border=2),
                stripe_hex,
                label_w,
                label_h,
                header_text=header_text,
            ),
        )
    elif products and label_type == 'cable_wrap':
        label_w = 9.0 * cm
        label_h = 2.4 * cm
        header_text = _get_inventory_label_header_text()
        _append_cable_label_grid(
            story,
            products,
            label_w=label_w,
            label_h=label_h,
            labels_per_row=2,
            gap=0.3 * cm,
            build_label=lambda p, stripe_colors: CableWrapLabelFlowable(
                p,
                _get_product_barcode_value(p),
                stripe_colors,
                label_w,
                label_h,
                header_text=header_text,
            ),
        )
    elif products:
        _append_device_style_qr_grid(
            story,
            products,
            stand=stand,
            styles=styles,
            get_qr_payload=lambda p: generate_product_qr_code(p.id),
            get_name=lambda p: p.name or f"ID {p.id}",
            continuation_title=title,
        )

    if sets:
        if products:
            from reportlab.platypus import PageBreak
            story.append(PageBreak())
            story.append(build_standard_header(
                "QR-Codes (Sets)",
                subtitle=f"Stand: {stand} · {len(sets)} Sets",
                pagesize=A4,
                show_logo=True,
                content_width=content_w,
            ))
            story.append(Spacer(1, 0.25 * cm))
        _append_device_style_qr_grid(
            story,
            sets,
            stand=stand,
            styles=styles,
            get_qr_payload=lambda s: generate_set_qr_code(s.id),
            get_name=lambda s: s.name or f"Set {s.id}",
            continuation_title="QR-Codes (Sets)",
        )

    return build_standard_pdf(
        story,
        pagesize=A4,
        leftMargin=0.7 * cm,
        rightMargin=0.7 * cm,
        topMargin=1.2 * cm,
        bottomMargin=2.0 * cm,
        output=output,
    )


def generate_inventory_barcode_label_pdf(product, output=None):
    """
    Einzelnes Thermodirekt-Etikett (~56×30 mm) mit Code-128.
    Inhalt: Inventar-Nr. (scannbar) + lesbare Inventar-Nr. + Produktname.
    Kein Logo, nur Schwarz/Weiß — geeignet für Brother TD-2020A.
    """
    from reportlab.graphics.barcode import createBarcodeDrawing

    code = (getattr(product, 'external_barcode', None) or '').strip()
    if not code:
        pid = getattr(product, 'id', None)
        if pid is None:
            raise ValueError("Keine Inventar-Nr. für Etikett vorhanden.")
        code = f'PROD-{int(pid)}'

    name = (getattr(product, 'name', None) or '').strip() or f'ID {getattr(product, "id", "")}'
    if len(name) > 42:
        name = name[:39] + '…'

    page_w = 56 * mm
    page_h = 30 * mm
    margin_x = 2 * mm
    usable_w = page_w - 2 * margin_x

    buffer = output if output is not None else BytesIO()
    c = pdf_canvas.Canvas(buffer, pagesize=(page_w, page_h))

    barcode_h = 11 * mm
    drawing = createBarcodeDrawing(
        'Code128',
        value=code,
        barHeight=barcode_h,
        width=usable_w,
        humanReadable=False,
    )
    barcode_y = page_h - margin_x - barcode_h - 0.5 * mm
    barcode_x = margin_x + max(0, (usable_w - float(drawing.width)) / 2)
    drawing.drawOn(c, barcode_x, barcode_y)

    c.setFillColor(colors.black)
    c.setFont('Helvetica-Bold', 9)
    code_y = barcode_y - 3.2 * mm
    c.drawCentredString(page_w / 2, code_y, code)

    c.setFont('Helvetica', 7)
    name_y = code_y - 3.0 * mm
    c.drawCentredString(page_w / 2, name_y, name)

    c.showPage()
    c.save()
    if output is None:
        buffer.seek(0)
    return buffer


def generate_inventory_list_pdf(products, output=None):
    """Inventurliste als PDF im Standard-Layout."""
    styles = getSampleStyleSheet()
    products = products or []
    stand = datetime.now().strftime('%d.%m.%Y')
    story = [
        build_standard_header(
            "Inventurliste",
            subtitle=f"Stand: {stand} · {len(products)} Produkte",
            pagesize=A4,
            logo_size=2.0 * cm,
            module_key='module_inventory',
        ),
        Spacer(1, 0.35 * cm),
    ]

    if not products:
        story.append(Paragraph("Keine Produkte vorhanden.", styles['Normal']))
        return build_standard_pdf(story, pagesize=A4, output=output, module_key='module_inventory')

    table_data = [["#", "Name", "ID", "Kategorie", "Standort", "Status"]]
    for idx, product in enumerate(products, 1):
        table_data.append([
            str(idx),
            Paragraph(getattr(product, "name", None) or "—", styles['Normal']),
            str(getattr(product, "id", "—")),
            getattr(product, "category", None) or "—",
            Paragraph(getattr(product, "location", None) or "—", styles['Normal']),
            getattr(product, "status", None) or "—",
        ])

    table = Table(table_data, colWidths=[1 * cm, 5.5 * cm, 1.8 * cm, 3.2 * cm, 3.5 * cm, 2.2 * cm], repeatRows=1)
    table.setStyle(standard_table_style())
    story.append(table)
    return build_standard_pdf(story, pagesize=A4, output=output, module_key='module_inventory')


def generate_inventory_tool_pdf(inventory, items, output=None):
    """Inventur-Export als PDF im Standard-Layout."""
    styles = getSampleStyleSheet()
    items = items or []
    stand = datetime.now().strftime('%d.%m.%Y')
    title = f"Inventur: {getattr(inventory, 'name', 'Unbenannt')}"
    story = [
        build_standard_header(title, subtitle=f"Stand: {stand}", pagesize=A4, logo_size=2.0 * cm, module_key='module_inventory'),
        Spacer(1, 0.3 * cm),
    ]

    started = getattr(inventory, "started_at", None)
    completed = getattr(inventory, "completed_at", None)
    meta_rows = [
        ["Status", getattr(inventory, "status", None) or "—"],
        ["Gestartet", started.strftime("%d.%m.%Y %H:%M") if started else "—"],
        ["Abgeschlossen", completed.strftime("%d.%m.%Y %H:%M") if completed else "—"],
        ["Positionen", str(len(items))],
    ]
    meta = Table(meta_rows, colWidths=[4 * cm, 12 * cm])
    meta.setStyle(meta_kv_table_style())
    story.extend([meta, Spacer(1, 0.35 * cm)])

    table_data = [["Produkt", "Geprüft", "Neuer Standort", "Neuer Zustand", "Geprüft von"]]
    for item in items:
        product = getattr(item, "product", None)
        checker = getattr(item, "checker", None)
        checker_name = "—"
        if checker:
            checker_name = getattr(checker, "full_name", None) or getattr(checker, "username", "—")
        checked = getattr(item, "checked", None)
        if checked is None:
            checked = getattr(item, "is_counted", False)
        table_data.append([
            Paragraph(getattr(product, "name", None) or "—", styles['Normal']),
            "Ja" if checked else "Nein",
            Paragraph(
                getattr(item, "new_location", None)
                or (getattr(product, "location", None) if product else None)
                or "—",
                styles['Normal'],
            ),
            getattr(item, "new_condition", None)
            or (getattr(product, "condition", None) if product else None)
            or "—",
            checker_name,
        ])

    table = Table(table_data, colWidths=[4.5 * cm, 1.8 * cm, 3.8 * cm, 3 * cm, 3.1 * cm], repeatRows=1)
    table.setStyle(standard_table_style())
    story.append(table)
    return build_standard_pdf(story, pagesize=A4, output=output, module_key='module_inventory')


def generate_return_confirmation_pdf(borrow_transaction, output=None, returned_items=None):
    """Kompakte Rückgabe-Bestätigung im Standard-Layout (optional mit QR + Artikelliste)."""
    from app.utils.common import portal_now_naive

    styles = getSampleStyleSheet()
    ps = pdf_paragraph_styles()
    stand = datetime.now().strftime('%d.%m.%Y')
    story = [
        build_standard_header("Rückgabeschein", subtitle=f"Stand: {stand}", pagesize=A4, logo_size=2.0 * cm, module_key='module_inventory'),
        Spacer(1, 0.35 * cm),
    ]

    # CheckoutItem / Checkout compat
    from app.models.inventory import Checkout, CheckoutItem
    items_for_table = None
    if isinstance(borrow_transaction, Checkout):
        checkout = borrow_transaction
        items_for_table = (
            list(returned_items) if returned_items is not None else list(checkout.returned_items or [])
        )
        return_date = portal_now_naive()
        if items_for_table:
            first_returned = getattr(items_for_table[0], 'returned_at', None)
            if first_returned:
                return_date = first_returned
        rows = [
            ["Vorgangsnummer", checkout.checkout_number],
            ["Projekt", checkout.event_name or "—"],
            ["Verantwortlicher", checkout.borrower_name or "—"],
            ["Status", checkout.status or "—"],
            ["Bestätigt am", return_date.strftime("%d.%m.%Y %H:%M")],
            ["Artikel", str(len(items_for_table))],
        ]
        qr_payload = checkout.qr_code_data or generate_borrow_qr_code(checkout.checkout_number)
    elif isinstance(borrow_transaction, CheckoutItem):
        item = borrow_transaction
        checkout = item.checkout
        product = item.product
        return_date = item.returned_at or portal_now_naive()
        items_for_table = list(returned_items) if returned_items is not None else [item]
        rows = [
            ["Vorgangsnummer", checkout.checkout_number if checkout else "—"],
            ["Produkt", getattr(product, "name", None) or "—"],
            ["Verantwortlicher", checkout.borrower_name if checkout else "—"],
            ["Rückgabedatum", return_date.strftime("%d.%m.%Y %H:%M")],
        ]
        qr_payload = (checkout.qr_code_data if checkout else None) or (
            generate_product_qr_code(product.id) if product else None
        )
    else:
        borrower = getattr(borrow_transaction, "borrower", None)
        product = getattr(borrow_transaction, "product", None)
        borrower_name = getattr(borrower, "full_name", "—") if borrower else "—"
        product_name = getattr(product, "name", "—") if product else "—"
        return_date = getattr(borrow_transaction, "actual_return_date", None) or portal_now_naive()
        txn = getattr(borrow_transaction, "transaction_number", "—")
        rows = [
            ["Vorgangsnummer", txn],
            ["Ausleiher", borrower_name],
            ["Produkt", product_name],
            ["Rückgabedatum", return_date.strftime("%d.%m.%Y %H:%M")],
        ]
        qr_payload = generate_borrow_qr_code(txn) if txn and txn != "—" else None
        if returned_items is not None:
            items_for_table = list(returned_items)

    details = Table(rows, colWidths=[5 * cm, 6.5 * cm])
    details.setStyle(meta_kv_table_style())

    if qr_payload:
        layout = Table([[details, _qr_block(qr_payload, 'Beleg-QR', size=3.6 * cm)]], colWidths=[11.8 * cm, 5.4 * cm])
        layout.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('ALIGN', (1, 0), (1, 0), 'RIGHT'),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ]))
        story.append(layout)
    else:
        story.append(details)

    if items_for_table:
        story.append(Spacer(1, 0.5 * cm))
        story.append(Paragraph("Zurückgegebene Artikel", ps['section']))
        items_data = [['Nr.', 'Produktname', 'ID', 'Länge', 'Rückgabe']]
        for idx, item in enumerate(items_for_table, 1):
            product = getattr(item, 'product', None)
            length_str = (
                _format_length(product.length)
                if product and getattr(product, 'length', None)
                else '—'
            )
            returned_at = getattr(item, 'returned_at', None)
            items_data.append([
                str(idx),
                Paragraph(getattr(product, 'name', None) or '—', styles['Normal']),
                str(getattr(product, 'id', None) or getattr(item, 'product_id', '—')),
                length_str,
                returned_at.strftime('%d.%m.%Y %H:%M') if returned_at else '—',
            ])
        items_table = Table(
            items_data,
            colWidths=[1.1 * cm, 7.2 * cm, 2.2 * cm, 2.5 * cm, 3.2 * cm],
            repeatRows=1,
        )
        items_table.setStyle(standard_table_style())
        story.append(items_table)
        story.append(Spacer(1, 0.35 * cm))
        story.append(Paragraph(
            "Diese Liste enthält die bei diesem Vorgang zurückgegebenen Artikel "
            "(auch bei Teilerückgabe).",
            ps['muted'],
        ))

    return build_standard_pdf(story, pagesize=A4, output=output, module_key='module_inventory')


def _resolve_booking_event_logo_path(event):
    """Löst das hinterlegte Veranstaltungsbild/Logo eines BookingPersonalEvent auf."""
    rel = getattr(event, 'header_image_path', None) if event else None
    if not rel or not isinstance(rel, str):
        return None
    rel = rel.strip()
    if rel.startswith('/uploads/'):
        upload_root = current_app.config.get('UPLOAD_FOLDER', 'uploads')
        disk_path = os.path.join(upload_root, rel[len('/uploads/'):].lstrip('/\\'))
        if os.path.isfile(disk_path):
            return disk_path
    return None


def generate_booking_personal_pdf(event, fields, entries, output=None):
    """
    Exportiert die Booking-Tabelle eines Events als professionelle PDF-Tabelle
    im DIN A4 Querformat (Landscape) mit Portalstandard-Design.
    """
    col_styles = getSampleStyleSheet()
    th_style = ParagraphStyle(
        'BpPdfTh',
        parent=col_styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=8,
        leading=10,
        textColor=PDF_COLORS['text'],
    )
    td_style = ParagraphStyle(
        'BpPdfTd',
        parent=col_styles['Normal'],
        fontName='Helvetica',
        fontSize=7.5,
        leading=9.5,
        textColor=PDF_COLORS['text'],
    )
    td_bold_style = ParagraphStyle(
        'BpPdfTdBold',
        parent=col_styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=7.5,
        leading=9.5,
        textColor=PDF_COLORS['text'],
    )

    from xml.sax.saxutils import escape as _xml_escape
    from reportlab.platypus import KeepTogether

    stand = datetime.now().strftime('%d.%m.%Y %H:%M')
    pagesize = A4
    content_width = 18.6 * cm

    event_logo_path = _resolve_booking_event_logo_path(event)
    story = [
        build_standard_header(
            title=f"Booking: {_xml_escape(str(event.name or ''))}",
            subtitle=f"Stand: {stand} · {len(entries)} Act(s) / Einträge",
            pagesize=pagesize,
            content_width=content_width,
            logo_size=1.6 * cm,
            module_key='module_booking_personal',
            custom_logo_path=event_logo_path,
        ),
        Spacer(1, 0.3 * cm),
    ]

    if not entries:
        story.append(Paragraph("Keine Booking-Einträge vorhanden.", col_styles['Normal']))
        return build_standard_pdf(
            story,
            pagesize=pagesize,
            leftMargin=1.2 * cm,
            rightMargin=1.2 * cm,
            topMargin=1.2 * cm,
            bottomMargin=1.5 * cm,
            output=output,
            module_key='module_booking_personal',
        )

    def _clean_field_val(f, raw_val, entry):
        if raw_val in (None, '', '-', []):
            return ''
        if f.field_type == 'file_upload':
            items = raw_val if isinstance(raw_val, list) else [raw_val]
            names = [str(p).rsplit('/', 1)[-1] for p in items if p and str(p) != '-']
            return f"{len(names)} Datei(en): " + ', '.join(names) if names else ''
        if isinstance(raw_val, list):
            return ', '.join([str(v) for v in raw_val if v and str(v) != '-'])
        return str(raw_val).strip()

    # 1. Kompakte Übersichts-Tabelle (wichtigste Spalten lesbar auf A4 Hochformat)
    overview_header = [
        Paragraph("#", th_style),
        Paragraph("Act / Projekt", th_style),
        Paragraph("Status", th_style),
        Paragraph("Stage / Bereich", th_style),
        Paragraph("Kontakt", th_style),
        Paragraph("Gage", th_style),
        Paragraph("Gesamt", th_style),
    ]
    overview_rows = [overview_header]

    for idx, entry in enumerate(entries, 1):
        if hasattr(entry, 'compute_formula_values'):
            entry.compute_formula_values(fields)
        custom = entry.get_custom_data() if hasattr(entry, 'get_custom_data') else {}
        act_name = str(
            custom.get('project_name')
            or custom.get('auftrittsname_projektname')
            or custom.get('artist_name')
            or getattr(entry, 'name', '')
            or '—'
        )
        status_val = str(custom.get('status_booking') or getattr(entry, 'status', '') or '—')
        area_raw = custom.get('bereich') or custom.get('stage') or custom.get('area') or '—'
        area_val = ', '.join(str(a) for a in area_raw) if isinstance(area_raw, list) else str(area_raw)
        contact_parts = [
            str(custom.get('contact_name') or '').strip(),
            str(custom.get('mail') or getattr(entry, 'email', '') or '').strip(),
            str(custom.get('phone') or getattr(entry, 'phone', '') or '').strip(),
        ]
        contact_val = '<br/>'.join([_xml_escape(p) for p in contact_parts if p and p != '-']) or '—'
        gage_val = str(custom.get('gage') or '—')
        gesamt_val = str(custom.get('gesamt') or gage_val or '—')

        overview_rows.append([
            Paragraph(str(idx), td_style),
            Paragraph(_xml_escape(act_name), td_bold_style),
            Paragraph(_xml_escape(status_val), td_style),
            Paragraph(_xml_escape(area_val), td_style),
            Paragraph(contact_val, td_style),
            Paragraph(_xml_escape(gage_val), td_style),
            Paragraph(_xml_escape(gesamt_val), td_bold_style),
        ])

    ov_widths = [0.7 * cm, 4.0 * cm, 2.7 * cm, 2.6 * cm, 4.8 * cm, 1.9 * cm, 1.9 * cm]
    ov_table = Table(overview_rows, colWidths=ov_widths, repeatRows=1)
    ov_style = standard_table_style(header=True)
    ov_style.add('TOPPADDING', (0, 0), (-1, -1), 4)
    ov_style.add('BOTTOMPADDING', (0, 0), (-1, -1), 4)
    ov_style.add('LEFTPADDING', (0, 0), (-1, -1), 4)
    ov_style.add('RIGHTPADDING', (0, 0), (-1, -1), 4)
    ov_table.setStyle(ov_style)
    story.append(ov_table)

    # 2. Detail-Steckbriefe pro Act (nur ausgefüllte Felder, sauber lesbar)
    detail_title_style = ParagraphStyle(
        'BpPdfActTitle',
        parent=col_styles['Heading3'],
        fontName='Helvetica-Bold',
        fontSize=10,
        leading=13,
        textColor=get_pdf_accent_color(),
        spaceBefore=10,
        spaceAfter=4,
    )
    export_fields = [
        f for f in fields
        if f.field_type not in ('action_accept', 'image_upload', 'form_link')
    ]

    for idx, entry in enumerate(entries, 1):
        custom = entry.get_custom_data() if hasattr(entry, 'get_custom_data') else {}
        act_name = str(
            custom.get('project_name')
            or custom.get('auftrittsname_projektname')
            or custom.get('artist_name')
            or getattr(entry, 'name', '')
            or f'Act {idx}'
        )
        kv_rows = []
        for f in export_fields:
            val_text = _clean_field_val(f, custom.get(f.field_key), entry)
            if not val_text:
                continue
            kv_rows.append([
                Paragraph(_xml_escape(str(f.label or f.field_key)), td_bold_style),
                Paragraph(_xml_escape(val_text).replace('\n', '<br/>'), td_style),
            ])
        if not kv_rows:
            continue
        kv_table = Table(kv_rows, colWidths=[5.4 * cm, content_width - 5.4 * cm])
        kv_style = standard_table_style(header=False)
        kv_style.add('TOPPADDING', (0, 0), (-1, -1), 3)
        kv_style.add('BOTTOMPADDING', (0, 0), (-1, -1), 3)
        kv_style.add('LEFTPADDING', (0, 0), (-1, -1), 5)
        kv_style.add('RIGHTPADDING', (0, 0), (-1, -1), 5)
        kv_table.setStyle(kv_style)
        story.append(KeepTogether([
            Paragraph(f"{idx}. {_xml_escape(act_name)}", detail_title_style),
            kv_table,
        ]))

    return build_standard_pdf(
        story,
        pagesize=pagesize,
        leftMargin=1.2 * cm,
        rightMargin=1.2 * cm,
        topMargin=1.2 * cm,
        bottomMargin=1.5 * cm,
        output=output,
        module_key='module_booking_personal',
    )


_TIMETABLE_SLOT_TYPE_LABELS = {
    'artist': 'Act / Künstler',
    'changeover': 'Umbauzeit',
    'soundcheck': 'Soundcheck',
    'break': 'Pause',
    'custom': 'Freifeld',
}

_TIMETABLE_STAGE_PALETTE = [
    colors.HexColor('#9ef0f7'),  # Cyan
    colors.HexColor('#f9a8d4'),  # Pink / Magenta
    colors.HexColor('#fef08a'),  # Gelb
    colors.HexColor('#bfdbfe'),  # Hellblau
    colors.HexColor('#ddd6fe'),  # Violett
    colors.HexColor('#bbf7d0'),  # Mintgrün
    colors.HexColor('#fed7aa'),  # Pfirsich
]

_TIMETABLE_TYPE_FILLS = {
    'soundcheck': colors.HexColor('#e6c2b8'),
    'changeover': colors.HexColor('#f5e2c4'),
    'break': colors.HexColor('#d9d2e9'),
    'custom': colors.HexColor('#c9e4ca'),
}


def _resolve_timetable_slot_fill(slot, stage_idx):
    """Bestimmt eine gut lesbare Pastell-Hintergrundfarbe für einen Timetable-Slot."""
    raw_color = (getattr(slot, 'color', None) or '').strip()
    if raw_color.startswith('#') and len(raw_color) == 7:
        try:
            c = colors.HexColor(raw_color)
            return colors.Color(
                0.72 + 0.28 * c.red,
                0.72 + 0.28 * c.green,
                0.72 + 0.28 * c.blue,
            )
        except Exception:
            pass
    if slot.slot_type in _TIMETABLE_TYPE_FILLS:
        return _TIMETABLE_TYPE_FILLS[slot.slot_type]
    if slot.slot_type == 'artist' and not getattr(slot, 'entry_id', None):
        return colors.HexColor('#f1f3f5')
    return _TIMETABLE_STAGE_PALETTE[stage_idx % len(_TIMETABLE_STAGE_PALETTE)]


def _format_timetable_slot_html(slot, visible_custom_fields, is_internal, xml_escape, minutes_to_hhmm, continuation=False):
    """Formatiert den Zellinhalt eines Timetable-Slots als ReportLab-HTML."""
    sl_dict = slot.to_dict()
    display_title = sl_dict.get('entry_name') or slot.title or _TIMETABLE_SLOT_TYPE_LABELS.get(slot.slot_type, 'Slot')
    if sl_dict.get('entry_name') and slot.title:
        display_title = f"{sl_dict['entry_name']} ({slot.title})"
    if continuation:
        display_title = f"{display_title} (Forts.)"

    time_str = f"{minutes_to_hhmm(slot.start_minute)}–{minutes_to_hhmm(slot.end_minute)}"
    lines = [
        f"<b>{xml_escape(display_title)}</b>",
        f"<font size='6.5' color='#343a40'>{xml_escape(time_str)}</font>",
    ]

    if slot.public_notes:
        lines.append(f"<font size='6.5'>{xml_escape(slot.public_notes)}</font>")
    if is_internal and slot.internal_notes:
        lines.append(f"<font size='6.5' color='#495057'><i>Intern: {xml_escape(slot.internal_notes)}</i></font>")

    c_vals = slot.get_custom_values()
    for cf in visible_custom_fields:
        val = c_vals.get(cf.field_key)
        if val:
            lines.append(f"<font size='6.5'>{xml_escape(str(cf.label))}: {xml_escape(str(val))}</font>")

    return "<br/>".join(lines)


def _build_timetable_matrix_tables(
    day,
    stage_list,
    slot_index,
    visible_custom_fields,
    is_internal,
    content_width,
    styles,
    use_landscape=True,
):
    """
    Baut eine oder mehrere Matrix-Tabellen (TAG | ZEIT | Stage 1 | Stage 2 | ...)
    im 15-Minuten-Raster mit verbundenen Slot-Blöcken (SPAN) ohne Seitenumbruch-Konflikte.
    """
    from xml.sax.saxutils import escape as _xml_escape
    from app.models.booking_personal import minutes_to_hhmm

    # Inaktive Stages für diesen Tag ausfiltern
    active_stages = []
    for st in stage_list:
        if hasattr(st, 'get_schedule_hours'):
            cfg = (st.get_schedule_hours() or {}).get(str(day.id))
            if isinstance(cfg, dict) and cfg.get('active') is False:
                continue
        active_stages.append(st)
    if not active_stages:
        return []
    stage_list = active_stages

    day_slots = []
    for st in stage_list:
        day_slots.extend(slot_index.get((day.id, st.id), []))
    if not day_slots:
        return []

    step_min = 15
    min_start = min(sl.start_minute for sl in day_slots)
    max_end = max(sl.end_minute for sl in day_slots)

    day_start_min = max(0, int(day.start_hour) * 60) if day.start_hour is not None else 0
    raw_end_hour = int(day.end_hour) if day.end_hour is not None else 24

    if len(stage_list) == 1 and hasattr(stage_list[0], 'get_schedule_hours'):
        st_cfg = (stage_list[0].get_schedule_hours() or {}).get(str(day.id))
        if isinstance(st_cfg, dict):
            day_start_min = max(0, int(st_cfg.get('start_hour', 0)) * 60)
            raw_end_hour = int(st_cfg.get('end_hour', 24))
    elif len(stage_list) > 1:
        st_starts = []
        st_ends = []
        for st in stage_list:
            if hasattr(st, 'get_schedule_hours'):
                cfg = (st.get_schedule_hours() or {}).get(str(day.id))
                if isinstance(cfg, dict):
                    st_starts.append(max(0, int(cfg.get('start_hour', 0)) * 60))
                    eh_val = int(cfg.get('end_hour', 24))
                    st_ends.append(24 * 60 if eh_val <= 0 else min(24 * 60, eh_val * 60))
        if len(st_starts) == len(stage_list) and st_starts and st_ends:
            day_start_min = min(st_starts)
            raw_end_hour = max(st_ends) // 60

    if raw_end_hour <= 0 or raw_end_hour <= (day_start_min // 60):
        day_end_min = 24 * 60
    else:
        day_end_min = min(24 * 60, raw_end_hour * 60)

    grid_start = min((min_start // 60) * 60, day_start_min)
    grid_end = max(((max_end + 59) // 60) * 60, day_end_min)
    if grid_end <= grid_start:
        grid_end = grid_start + 60

    total_rows = (grid_end - grid_start) // step_min

    placements = []
    for s_idx, st in enumerate(stage_list):
        for sl in slot_index.get((day.id, st.id), []):
            r_start = max(0, (sl.start_minute - grid_start) // step_min)
            r_end = min(total_rows, max(r_start + 1, (sl.end_minute - grid_start + step_min - 1) // step_min))
            placements.append((s_idx, r_start, r_end, sl))

    if not use_landscape:
        # Einzelne Stage (Hochformat A4): gesamten Tag immer auf 1 Seite zusammenfassen
        chunks = [(0, total_rows)]
    elif total_rows <= 48:
        # Alle Stages (Querformat A4) mit <= 12 Stunden: immer auf 1 Seite
        chunks = [(0, total_rows)]
    else:
        # Alle Stages (Querformat A4) mit > 12 Stunden (z. B. 0-0): halber Tag (48 Zeilen = 12h) pro Seite
        max_chunk_rows = 48
        chunks = []
        cur = 0
        while cur < total_rows:
            if total_rows - cur <= max_chunk_rows:
                chunks.append((cur, total_rows))
                break
            target = cur + max_chunk_rows
            best_split = None
            for cand in range(target, cur + 32, -1):
                if not any(r_s < cand < r_e for _, r_s, r_e, _ in placements):
                    best_split = cand
                    break
            if best_split is None:
                best_split = target
            chunks.append((cur, best_split))
            cur = best_split

    num_stages = max(len(stage_list), 1)
    tag_w = 1.25 * cm
    time_w = 1.35 * cm
    stage_w = (content_width - tag_w - time_w) / num_stages
    col_widths = [tag_w, time_w] + [stage_w] * num_stages

    compact = num_stages >= 6
    dense_rows = total_rows > 56
    cell_font_size = 5.8 if dense_rows else (6.5 if compact else 7.5)
    cell_leading = 6.6 if dense_rows else (8.0 if compact else 9.5)
    time_font_size = 5.5 if dense_rows else 7.0
    time_muted_size = 5.0 if dense_rows else 6.5

    cell_style = ParagraphStyle(
        'BpTtMatrixCell',
        parent=styles['td'],
        fontSize=cell_font_size,
        leading=cell_leading,
    )
    th_center_style = ParagraphStyle(
        'BpTtMatrixTh',
        parent=styles['th'],
        fontSize=7.5 if compact else 8.5,
        leading=9.5 if compact else 10.5,
    )
    time_bold_style = ParagraphStyle(
        'BpTtMatrixTimeBold',
        parent=styles['td_bold'],
        fontSize=time_font_size,
        leading=time_font_size + 1.2,
        alignment=1,
    )
    time_muted_style = ParagraphStyle(
        'BpTtMatrixTimeMuted',
        parent=styles['td'],
        fontSize=time_muted_size,
        leading=time_muted_size + 1.2,
        textColor=PDF_COLORS['text_secondary'],
        alignment=1,
    )

    short_day = str(day.label or 'Tag').strip()
    if len(short_day) > 10:
        short_day = short_day[:10]

    tag_bg = colors.HexColor('#cfe2f3')
    time_bg = colors.HexColor('#dce9f5')
    header_bg = colors.HexColor('#e9ecef')
    box_border = colors.HexColor('#343a40')

    tables = []
    for chunk_start, chunk_end in chunks:
        chunk_rows = chunk_end - chunk_start
        header_row = [
            Paragraph("TAG", th_center_style),
            Paragraph("ZEIT", th_center_style),
        ] + [Paragraph(_xml_escape(str(st.name or 'Stage')), th_center_style) for st in stage_list]

        table_data = [header_row]
        for r_rel in range(chunk_rows):
            r_abs = chunk_start + r_rel
            minute_val = grid_start + r_abs * step_min
            is_hour = (minute_val % 60 == 0)
            tag_cell = Paragraph(_xml_escape(short_day), time_bold_style) if r_rel == 0 else ''
            time_cell = Paragraph(
                _xml_escape(minutes_to_hhmm(minute_val)),
                time_bold_style if is_hour else time_muted_style,
            )
            row = [tag_cell, time_cell] + [''] * num_stages
            table_data.append(row)

        avail_h = (22.0 * cm) if not use_landscape else (14.4 * cm)
        header_h = 16.0
        row_h = max(5.6 if not use_landscape else 7.2, min(13.5, (avail_h - header_h) / max(chunk_rows, 1)))
        v_pad = 0.3 if row_h < 7.5 else (0.8 if row_h < 10.5 else 1.5)

        tbl_cmds = [
            ('GRID', (0, 0), (-1, -1), 0.35, PDF_COLORS['line']),
            ('BOX', (0, 0), (-1, -1), 0.8, PDF_COLORS['text_secondary']),
            ('BACKGROUND', (0, 0), (-1, 0), header_bg),
            ('LINEBELOW', (0, 0), (-1, 0), 1.0, PDF_COLORS['text_secondary']),
            ('BACKGROUND', (0, 1), (0, -1), tag_bg),
            ('BACKGROUND', (1, 1), (1, -1), time_bg),
            ('SPAN', (0, 1), (0, chunk_rows)),
            ('VALIGN', (0, 0), (-1, 0), 'MIDDLE'),
            ('VALIGN', (0, 1), (1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, 0), 3.5),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 3.5),
            ('TOPPADDING', (0, 1), (-1, -1), v_pad),
            ('BOTTOMPADDING', (0, 1), (-1, -1), v_pad),
            ('LEFTPADDING', (0, 0), (-1, -1), 3),
            ('RIGHTPADDING', (0, 0), (-1, -1), 3),
        ]

        occupied = {}
        cell_htmls = {}

        for s_idx, r_s, r_e, sl in placements:
            if r_e <= chunk_start or r_s >= chunk_end:
                continue
            loc_s = max(0, r_s - chunk_start)
            loc_e = min(chunk_rows, r_e - chunk_start)
            is_cont = r_s < chunk_start
            col_idx = 2 + s_idx

            slot_html = _format_timetable_slot_html(
                sl, visible_custom_fields, is_internal, _xml_escape, minutes_to_hhmm, continuation=is_cont
            )

            overlap_anchor = None
            for rr in range(loc_s, loc_e):
                if (col_idx, rr) in occupied:
                    overlap_anchor = occupied[(col_idx, rr)]
                    break

            if overlap_anchor is not None:
                cell_htmls.setdefault((col_idx, overlap_anchor), []).append(slot_html)
                continue

            for rr in range(loc_s, loc_e):
                occupied[(col_idx, rr)] = loc_s
            cell_htmls.setdefault((col_idx, loc_s), []).append(slot_html)

            tbl_row_s = loc_s + 1
            tbl_row_e = loc_e
            if tbl_row_e > tbl_row_s:
                tbl_cmds.append(('SPAN', (col_idx, tbl_row_s), (col_idx, tbl_row_e)))

            fill_color = _resolve_timetable_slot_fill(sl, s_idx)
            tbl_cmds.append(('BACKGROUND', (col_idx, tbl_row_s), (col_idx, tbl_row_e), fill_color))
            tbl_cmds.append(('BOX', (col_idx, tbl_row_s), (col_idx, tbl_row_e), 0.75, box_border))
            tbl_cmds.append(('VALIGN', (col_idx, tbl_row_s), (col_idx, tbl_row_e), 'TOP'))
            tbl_cmds.append(('TOPPADDING', (col_idx, tbl_row_s), (col_idx, tbl_row_e), 2.5))
            tbl_cmds.append(('BOTTOMPADDING', (col_idx, tbl_row_s), (col_idx, tbl_row_e), 2.5))

        for (col_idx, loc_s), html_parts in cell_htmls.items():
            table_data[loc_s + 1][col_idx] = Paragraph("<br/>".join(html_parts), cell_style)

        tbl = Table(
            table_data,
            colWidths=col_widths,
            rowHeights=[header_h] + [row_h] * chunk_rows,
            repeatRows=1,
        )
        tbl.setStyle(TableStyle(tbl_cmds))
        tables.append(tbl)

    return tables


def generate_booking_timetable_pdf(
    event,
    stages,
    days,
    slots,
    custom_fields=None,
    mode='public',
    selected_stage=None,
    per_stage_pages=False,
    output=None,
):
    """
    Exportiert den Timetable eines Booking-Events im übersichtlichen Timetable-Matrix-Format
    (Zeit-Raster x Stage-Spalten, ähnlich Excel-Timetable) als DIN A4 PDF.
    """
    from xml.sax.saxutils import escape as _xml_escape

    col_styles = getSampleStyleSheet()
    day_title_style = ParagraphStyle(
        'BpTtDayTitle',
        parent=col_styles['Heading2'],
        fontName='Helvetica-Bold',
        fontSize=11,
        leading=14,
        textColor=PDF_COLORS['text'],
        spaceBefore=4,
        spaceAfter=3,
    )
    stage_title_style = ParagraphStyle(
        'BpTtStageTitle',
        parent=col_styles['Heading3'],
        fontName='Helvetica-Bold',
        fontSize=10,
        leading=13,
        textColor=get_pdf_accent_color(),
        spaceBefore=4,
        spaceAfter=3,
    )
    note_style = ParagraphStyle(
        'BpTtNote',
        parent=col_styles['Normal'],
        fontName='Helvetica-Oblique',
        fontSize=8,
        leading=10,
        textColor=PDF_COLORS['text_muted'],
        spaceAfter=4,
    )
    th_style = ParagraphStyle(
        'BpTtTh',
        parent=col_styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=8,
        leading=10,
        textColor=PDF_COLORS['text'],
    )
    td_style = ParagraphStyle(
        'BpTtTd',
        parent=col_styles['Normal'],
        fontName='Helvetica',
        fontSize=8,
        leading=10,
        textColor=PDF_COLORS['text'],
    )
    td_bold_style = ParagraphStyle(
        'BpTtTdBold',
        parent=col_styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=8,
        leading=10,
        textColor=PDF_COLORS['text'],
    )
    matrix_styles = {'th': th_style, 'td': td_style, 'td_bold': td_bold_style}

    is_internal = (mode == 'internal')
    use_landscape = (selected_stage is None and not per_stage_pages and len(stages) > 1)
    pagesize = landscape(A4) if use_landscape else A4
    content_width = 27.3 * cm if use_landscape else 18.6 * cm
    stand = datetime.now().strftime('%d.%m.%Y %H:%M')

    title_str = f"Timetable: {_xml_escape(str(event.name or ''))}"
    if selected_stage is not None:
        title_str += f" – {_xml_escape(str(selected_stage.name or ''))}"
    mode_label = "Interner Timetable (inkl. Umbauzeiten & Notizen)" if is_internal else "Öffentlicher Timetable"

    event_logo_path = _resolve_booking_event_logo_path(event)

    def _append_header(target_story, header_title):
        target_story.append(build_standard_header(
            title=header_title,
            subtitle=f"{mode_label} · Stand: {stand}",
            pagesize=pagesize,
            content_width=content_width,
            logo_size=1.4 * cm,
            module_key='module_booking_personal',
            custom_logo_path=event_logo_path,
        ))
        target_story.append(Spacer(1, 0.2 * cm))

    story = []
    _append_header(story, title_str)

    custom_fields = list(custom_fields or [])
    visible_custom_fields = custom_fields if is_internal else [cf for cf in custom_fields if not cf.is_internal]

    slot_index = {}
    for sl in slots:
        if not is_internal and (not sl.is_public or sl.slot_type in ('changeover', 'soundcheck')):
            continue
        slot_index.setdefault((sl.day_id, sl.stage_id), []).append(sl)

    for key in slot_index:
        slot_index[key].sort(key=lambda s: (s.start_minute, s.end_minute, s.id))

    if not days or not stages:
        story.append(Paragraph("Keine Timetable-Daten vorhanden.", td_style))
    elif per_stage_pages:
        for s_idx, stage in enumerate(stages):
            if s_idx > 0:
                story.append(PageBreak())
                _append_header(story, f"Timetable: {_xml_escape(str(event.name or ''))} – {_xml_escape(str(stage.name or ''))}")
            story.append(Paragraph(_xml_escape(str(stage.name or 'Stage')), stage_title_style))
            if is_internal and getattr(stage, 'notes', None):
                story.append(Paragraph(f"Stage-Anweisungen / Notiz: {_xml_escape(str(stage.notes))}", note_style))

            for day in days:
                story.append(Paragraph(_xml_escape(str(day.label or 'Tag')), day_title_style))
                tables = _build_timetable_matrix_tables(
                    day, [stage], slot_index, visible_custom_fields, is_internal, content_width, matrix_styles,
                    use_landscape=False,
                )
                if not tables:
                    story.append(Paragraph("Keine Einträge für diesen Tag.", note_style))
                    continue
                for t_idx, tbl in enumerate(tables):
                    if t_idx > 0:
                        story.append(PageBreak())
                    story.append(tbl)
                story.append(Spacer(1, 0.2 * cm))
    else:
        for d_idx, day in enumerate(days):
            if d_idx > 0:
                story.append(PageBreak())
                _append_header(story, title_str)
            story.append(Paragraph(_xml_escape(str(day.label or 'Tag')), day_title_style))
            if is_internal:
                stage_notes = [
                    f"{_xml_escape(str(st.name))}: {_xml_escape(str(st.notes))}"
                    for st in stages if getattr(st, 'notes', None)
                ]
                if stage_notes:
                    story.append(Paragraph("Stage-Notizen: " + " · ".join(stage_notes), note_style))

            tables = _build_timetable_matrix_tables(
                day, stages, slot_index, visible_custom_fields, is_internal, content_width, matrix_styles,
                use_landscape=use_landscape,
            )
            if not tables:
                story.append(Paragraph("Keine Einträge für diesen Tag.", note_style))
                continue
            for t_idx, tbl in enumerate(tables):
                if t_idx > 0:
                    story.append(PageBreak())
                story.append(tbl)

    return build_standard_pdf(
        story,
        pagesize=pagesize,
        leftMargin=1.2 * cm,
        rightMargin=1.2 * cm,
        topMargin=1.2 * cm,
        bottomMargin=1.5 * cm,
        output=output,
        module_key='module_booking_personal',
    )

