"""Farbzuordnungs-Logik für Längen in QR-Code- und Barcode-Labels.

Verwendet ein mehrstufiges Farbkästchen-System (1 bis 4 Kästchen je Länge).
Nicht in der Standardtabelle enthaltene Längen erhalten einen vom Portal
generierten Extra-Farbcode im selben Kästchen-System.
"""

import colorsys
from typing import Dict, List, Optional

from app import db
from app.models.inventory import Product, LengthColorMapping
from app.utils.lengths import parse_length_to_meters


GOLDEN_ANGLE = 137.50776405003785  # Grad

# Portal-Standardfarben für das Kästchen-System
PORTAL_BASE_COLORS: Dict[str, str] = {
    'orange': '#F59E0B',
    'white': '#FFFFFF',
    'black': '#111111',
    'red': '#E53935',
    'grey': '#9E9E9E',
    'green': '#2E9E5B',
    'yellow': '#FACC15',
    'blue': '#1E88E5',
    'brown': '#9C6635',
}

# Standard-Farbcodierung des Portals nach Länge in Metern (1 bis 4 Kästchen)
STANDARD_LENGTH_COLOR_CODES: Dict[float, List[str]] = {
    1.0: [PORTAL_BASE_COLORS['orange']],
    1.5: [PORTAL_BASE_COLORS['white']],
    2.0: [PORTAL_BASE_COLORS['black']],
    3.0: [PORTAL_BASE_COLORS['red']],
    4.0: [PORTAL_BASE_COLORS['grey']],
    5.0: [PORTAL_BASE_COLORS['green']],
    7.0: [PORTAL_BASE_COLORS['yellow']],
    10.0: [PORTAL_BASE_COLORS['blue']],
    15.0: [PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['green']],
    20.0: [PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue']],
    25.0: [PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['green']],
    30.0: [PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue']],
    35.0: [PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['green']],
    40.0: [PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue'], PORTAL_BASE_COLORS['blue']],
    50.0: [PORTAL_BASE_COLORS['brown']],
    100.0: [PORTAL_BASE_COLORS['brown'], PORTAL_BASE_COLORS['brown']],
    150.0: [PORTAL_BASE_COLORS['brown'], PORTAL_BASE_COLORS['brown'], PORTAL_BASE_COLORS['brown']],
}


def _collect_sorted_lengths(extra: Optional[float] = None) -> List[float]:
    all_lengths_meters = list(STANDARD_LENGTH_COLOR_CODES.keys())
    for length_tuple in db.session.query(Product.length).distinct().all():
        if length_tuple[0]:
            meters = parse_length_to_meters(length_tuple[0])
            if meters is not None:
                all_lengths_meters.append(round(meters, 2))
    for mapping in LengthColorMapping.query.all():
        all_lengths_meters.append(round(float(mapping.length_meters), 2))
    if extra is not None:
        all_lengths_meters.append(round(float(extra), 2))
    return sorted(set(all_lengths_meters))


def generate_color_for_slot(slot: int, total: int) -> str:
    """Farbe für Slot in einer maximierten Hue-Verteilung (Start im Violett-Bereich)."""
    if total <= 0:
        return "#000000"
    # Golden-angle Walk mit Start-Offset 275° (Violett/Magenta), damit Extra-Längen
    # sich klar von den Standardfarben (Orange/Rot/Grün/Blau/Braun) abheben.
    hue = (275.0 + slot * GOLDEN_ANGLE) % 360.0
    saturation = 0.78 + (slot % 3) * 0.06  # 0.78–0.90
    lightness = 0.44 + (slot % 2) * 0.08   # 0.44 / 0.52
    r, g, b = colorsys.hls_to_rgb(hue / 360.0, lightness, saturation)
    return f"#{int(r * 255):02X}{int(g * 255):02X}{int(b * 255):02X}"


def assign_colors_for_sorted_lengths(sorted_lengths: List[float]) -> Dict[float, str]:
    """
    Ordnet sortierten Längen Farben zu:
    - Standardlängen erhalten ihre feste Primärfarbe aus dem Kästchen-System.
    - Alle anderen Längen erhalten einen vom Portal generierten Extra-Farbcode.
    """
    result: Dict[float, str] = {}
    extra_lengths: List[float] = []
    for length in sorted_lengths:
        rounded = round(float(length), 2)
        if rounded in STANDARD_LENGTH_COLOR_CODES:
            result[rounded] = STANDARD_LENGTH_COLOR_CODES[rounded][0]
        else:
            extra_lengths.append(rounded)

    n = len(extra_lengths)
    for i, length in enumerate(extra_lengths):
        slot = (i * 2) % n if n > 1 else 0
        if i % 2 == 1 and n > 1:
            slot = (slot + n // 2) % n
        result[length] = generate_color_for_slot(slot if n > 1 else i, max(n, 1))
    return result


def generate_color_for_index(index: int, total: int) -> str:
    """Compat-Alias."""
    return generate_color_for_slot(index, total)


def reassign_all_color_mappings(extra: Optional[float] = None) -> Dict[float, str]:
    """Berechnet alle Farben neu und speichert sie (benachbarte Längen = großer Hue-Abstand)."""
    sorted_lengths = _collect_sorted_lengths(extra=extra)
    color_map = assign_colors_for_sorted_lengths(sorted_lengths)
    from sqlalchemy.exc import IntegrityError

    try:
        with db.session.no_autoflush:
            existing_by_length = {
                row.length_meters: row
                for row in LengthColorMapping.query.all()
            }
            for length_meters, color in color_map.items():
                existing = existing_by_length.get(length_meters)
                if existing:
                    existing.color_hex = color
                else:
                    row = LengthColorMapping(length_meters=length_meters, color_hex=color)
                    db.session.add(row)
                    existing_by_length[length_meters] = row
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        for length_meters, color in color_map.items():
            existing = LengthColorMapping.query.filter_by(length_meters=length_meters).first()
            if existing:
                existing.color_hex = color
            else:
                try:
                    db.session.add(LengthColorMapping(length_meters=length_meters, color_hex=color))
                    db.session.commit()
                except IntegrityError:
                    db.session.rollback()
    return color_map


def get_or_create_color_mapping(length_meters: float) -> str:
    """Holt die Farbe für eine Länge oder erstellt/aktualisiert die Zuordnung."""
    if length_meters is None:
        return "#000000"

    length_meters = round(float(length_meters), 2)
    if length_meters in STANDARD_LENGTH_COLOR_CODES:
        return STANDARD_LENGTH_COLOR_CODES[length_meters][0]

    mapping = LengthColorMapping.query.filter_by(length_meters=length_meters).first()
    if mapping:
        return mapping.color_hex

    # Neue Extra-Länge: alle Extra-Farben neu verteilen, damit Abstände stimmen
    color_map = reassign_all_color_mappings(extra=length_meters)
    return color_map.get(length_meters, "#000000")


def get_color_sequence_for_length(length: Optional[str]) -> List[str]:
    """Liefert die Farbkästchen-Sequenz (1..4 Hex-Farben) für eine Kabellänge."""
    if not length:
        return []
    meters = parse_length_to_meters(length)
    if meters is None:
        return []
    rounded = round(float(meters), 2)
    if rounded in STANDARD_LENGTH_COLOR_CODES:
        return list(STANDARD_LENGTH_COLOR_CODES[rounded])
    return [get_or_create_color_mapping(rounded)]


def get_color_for_length(length: Optional[str]) -> Optional[str]:
    seq = get_color_sequence_for_length(length)
    return seq[0] if seq else None


def get_all_color_code_sequences() -> Dict[float, List[str]]:
    """Liefert alle Längen mit ihrer Farbkästchen-Sequenz (Standard + Extra-Portal-Farben)."""
    sequences: Dict[float, List[str]] = {
        length: list(colors_list) for length, colors_list in STANDARD_LENGTH_COLOR_CODES.items()
    }
    for mapping in LengthColorMapping.query.order_by(LengthColorMapping.length_meters).all():
        rounded = round(float(mapping.length_meters), 2)
        if rounded not in sequences:
            sequences[rounded] = [mapping.color_hex]
    return dict(sorted(sequences.items()))


def get_all_color_mappings() -> Dict[float, str]:
    mappings = LengthColorMapping.query.order_by(LengthColorMapping.length_meters).all()
    return {mapping.length_meters: mapping.color_hex for mapping in mappings}


def initialize_color_mappings():
    """Initialisiert bzw. aktualisiert Farbzuordnungen für alle Längen."""
    from flask import current_app
    try:
        reassign_all_color_mappings()
    except Exception as e:
        db.session.rollback()
        current_app.logger.warning(f"Fehler beim Initialisieren der Farbzuordnungen: {e}")
        raise
