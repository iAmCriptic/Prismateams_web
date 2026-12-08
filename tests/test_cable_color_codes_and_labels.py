from io import BytesIO
from types import SimpleNamespace

from app import db
from app.models.inventory import LengthColorMapping, Product
from app.models.user import User
from app.utils.color_mapping import (
    PORTAL_BASE_COLORS,
    STANDARD_LENGTH_COLOR_CODES,
    get_all_color_code_sequences,
    get_color_for_length,
    get_color_sequence_for_length,
)
from app.utils.pdf_generator import (
    CableLabelFlowable,
    CableWrapLabelFlowable,
    generate_qr_code_sheet_pdf,
)
from app.utils.pdf_generator_color_table import generate_color_code_table_pdf


def test_standard_color_code_sequences(app):
    """Alle 17 Standardlängen liefern die exakte Farbkästchen-Sequenz."""
    expected = {
        '1m': [PORTAL_BASE_COLORS['orange']],
        '1,5m': [PORTAL_BASE_COLORS['white']],
        '2m': [PORTAL_BASE_COLORS['black']],
        '3m': [PORTAL_BASE_COLORS['red']],
        '4m': [PORTAL_BASE_COLORS['grey']],
        '5m': [PORTAL_BASE_COLORS['green']],
        '7m': [PORTAL_BASE_COLORS['yellow']],
        '10m': [PORTAL_BASE_COLORS['blue']],
        '15m': [PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['green']],
        '20m': [PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue']],
        '25m': [PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['green']],
        '30m': [PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue']],
        '35m': [PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['green']],
        '40m': [PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue']],
        '50m': [PORTAL_BASE_COLORS['brown']],
        '100m': [PORTAL_BASE_COLORS['brown'], PORTAL_BASE_COLORS['brown']],
        '150m': [PORTAL_BASE_COLORS['brown'], PORTAL_BASE_COLORS['brown'], PORTAL_BASE_COLORS['brown']],
    }
    assert len(STANDARD_LENGTH_COLOR_CODES) == len(expected)
    for label, seq in expected.items():
        assert get_color_sequence_for_length(label) == seq
        assert get_color_for_length(label) == seq[0]


def test_extra_lengths_get_generated_portal_color(app):
    """Nicht in der Standardtabelle enthaltene Längen erhalten einen generierten Extra-Farbcode."""
    seq_6m = get_color_sequence_for_length('6m')
    seq_12m = get_color_sequence_for_length('12m')

    assert len(seq_6m) == 1
    assert len(seq_12m) == 1
    assert seq_6m[0].startswith('#') and len(seq_6m[0]) == 7
    assert seq_12m[0].startswith('#') and len(seq_12m[0]) == 7
    assert LengthColorMapping.query.filter_by(length_meters=6.0).first() is not None
    assert LengthColorMapping.query.filter_by(length_meters=12.0).first() is not None

    # Standardlängen bleiben unverändert
    assert get_color_sequence_for_length('35m') == [
        PORTAL_BASE_COLORS['blue'],
        PORTAL_BASE_COLORS['blue'],
        PORTAL_BASE_COLORS['blue'],
        PORTAL_BASE_COLORS['green'],
    ]

    all_seqs = get_all_color_code_sequences()
    assert 6.0 in all_seqs
    assert 12.0 in all_seqs
    assert 35.0 in all_seqs


def test_cable_wrap_and_flag_pdfs_and_color_table(app):
    """Druckvorlagen (Wicklung 2 nebeneinander, Fahne, Farbcodes-Tabelle) erzeugen gültige PDFs."""
    user = User(email='cable@example.com', first_name='Cable', last_name='Tester')
    user.set_password('TestPass123!')
    db.session.add(user)
    db.session.flush()

    products = []
    for idx, (name, length) in enumerate([
        ('XLR 1,5m', '1.5m'),
        ('XLR 35m', '35m'),
        ('Speakon 40m', '40m'),
        ('DMX 12m', '12m'),
    ], start=1):
        p = Product(name=name, length=length, external_barcode=f'INV-{idx:04d}', created_by=user.id)
        db.session.add(p)
        products.append(p)
    db.session.commit()

    wrap_buf = BytesIO()
    generate_qr_code_sheet_pdf(products=products, output=wrap_buf, label_type='cable_wrap')
    assert wrap_buf.getvalue().startswith(b'%PDF-')

    flag_buf = BytesIO()
    generate_qr_code_sheet_pdf(products=products, output=flag_buf, label_type='cable')
    assert flag_buf.getvalue().startswith(b'%PDF-')

    table_buf = BytesIO()
    generate_color_code_table_pdf(output=table_buf)
    assert table_buf.getvalue().startswith(b'%PDF-')


def test_cable_label_flowables_accept_multi_box_sequences(app):
    """Flowables verarbeiten Multi-Box-Sequenzen ohne Fehler."""
    dummy = SimpleNamespace(id=99, name='Testkabel', length='35m', external_barcode='K-0099')
    seq = get_color_sequence_for_length('35m')
    wrap = CableWrapLabelFlowable(dummy, 'K-0099', seq, 250, 68, header_text='VERLEIH FIRMA GMBH')
    flag = CableLabelFlowable(dummy, b'', seq, 240, 85, header_text='VERLEIH FIRMA GMBH')
    assert len(wrap.color_list) == 4
    assert len(flag.color_list) == 4
