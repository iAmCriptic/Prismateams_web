from datetime import datetime
import json
import re
import secrets
from app import db


class BookingPersonalEvent(db.Model):
    __tablename__ = 'booking_personal_events'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    slug = db.Column(db.String(200), nullable=True)
    description = db.Column(db.Text, nullable=True)
    start_date = db.Column(db.Date, nullable=True)
    end_date = db.Column(db.Date, nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False, index=True)
    
    # Verknüpftes Postfach aus dem E-Mail-Modul
    mailbox_id = db.Column(db.Integer, db.ForeignKey('mailboxes.id'), nullable=True)

    # Öffentlicher Bewerbungs-Token (für die offene Künstler-/Personal-Anmeldung)
    apply_token = db.Column(db.String(64), unique=True, nullable=True, index=True)
    apply_enabled = db.Column(db.Boolean, default=True, nullable=False)

    # Standard-E-Mail-Vorlagen je Event
    accept_template_subject = db.Column(
        db.String(255),
        default='Zusage für {{ event_name }} - {{ act_name }}',
        nullable=False
    )
    accept_template_body = db.Column(
        db.Text,
        default=(
            'Hallo {{ contact_name }},\n\n'
            'wir freuen uns sehr, euch für {{ event_name }} zu bestätigen!\n\n'
            'Eure vereinbarte Gage beträgt {{ gage }}.\n'
            'Alle Details, Absprachen und Hospitality-Informationen findet ihr '
            'in eurer persönlichen Übersicht:\n'
            '{{ overview_link }}\n\n'
            'Bei Rückfragen könnt ihr einfach auf diese E-Mail antworten.\n\n'
            'Liebe Grüße,\nEuer Booking-Team'
        ),
        nullable=False
    )

    reject_template_subject = db.Column(
        db.String(255),
        default='Rückmeldung zu deiner Bewerbung / Anfrage für {{ event_name }}',
        nullable=False
    )
    reject_template_body = db.Column(
        db.Text,
        default=(
            'Hallo {{ contact_name }},\n\n'
            'vielen Dank für euer Interesse und die Bewerbung für {{ event_name }}.\n\n'
            'Leider können wir euch dieses Jahr aufgrund der begrenzten Slots nicht im Line-Up berücksichtigen.\n\n'
            'Wir wünschen euch weiterhin alles Gute und viel Erfolg mit eurem Projekt!\n\n'
            'Liebe Grüße,\nEuer Booking-Team'
        ),
        nullable=False
    )

    invite_template_subject = db.Column(
        db.String(255),
        default='Künstler-Fragebogen für {{ event_name }} - {{ act_name }}',
        nullable=False
    )
    invite_template_body = db.Column(
        db.Text,
        default=(
            'Hallo {{ contact_name }},\n\n'
            'wir bereiten derzeit alles für {{ event_name }} vor und benötigen noch einige Angaben von euch '
            '(Techrider, Promo-Bilder, Hospitality etc.).\n\n'
            'Bitte füllt unser kurzes Online-Formular unter folgendem Link aus:\n'
            '{{ form_link }}\n\n'
            'Vielen Dank für eure Unterstützung!\n\n'
            'Liebe Grüße,\nEuer Booking-Team'
        ),
        nullable=False
    )

    # Standard-E-Mail-Vorlagen je Event (Englisch)
    accept_template_subject_en = db.Column(
        db.String(255),
        default='Booking Confirmation for {{ event_name }} - {{ act_name }}',
        nullable=True
    )
    accept_template_body_en = db.Column(
        db.Text,
        default=(
            'Hello {{ contact_name }},\n\n'
            'we are thrilled to confirm your performance for {{ event_name }}!\n\n'
            'Your agreed compensation is {{ gage }}.\n'
            'You can find all details, schedule, and hospitality information in your personal overview:\n'
            '{{ overview_link }}\n\n'
            'If you have any questions, feel free to reply directly to this email.\n\n'
            'Best regards,\nYour Booking Team'
        ),
        nullable=True
    )

    reject_template_subject_en = db.Column(
        db.String(255),
        default='Update on your application / inquiry for {{ event_name }}',
        nullable=True
    )
    reject_template_body_en = db.Column(
        db.Text,
        default=(
            'Hello {{ contact_name }},\n\n'
            'thank you very much for your interest and application for {{ event_name }}.\n\n'
            'Unfortunately, due to limited slots, we are unable to offer you a performance slot this year.\n\n'
            'We wish you all the best and continued success with your musical journey!\n\n'
            'Best regards,\nYour Booking Team'
        ),
        nullable=True
    )

    invite_template_subject_en = db.Column(
        db.String(255),
        default='Artist Questionnaire for {{ event_name }} - {{ act_name }}',
        nullable=True
    )
    invite_template_body_en = db.Column(
        db.Text,
        default=(
            'Hello {{ contact_name }},\n\n'
            'we are currently preparing everything for {{ event_name }} and need some details from you '
            '(tech rider, promo pictures, hospitality, travel, etc.).\n\n'
            'Please complete our short online questionnaire at the following link:\n'
            '{{ form_link }}\n\n'
            'Thank you for your support!\n\n'
            'Best regards,\nYour Booking Team'
        ),
        nullable=True
    )

    # Bild / Banner für öffentliche Formulare & E-Mails
    header_image_path = db.Column(db.String(255), nullable=True)

    # Anpassbare Intro-Texte für die öffentlichen Formulare (DE & EN)
    apply_intro_text = db.Column(db.Text, nullable=True)
    apply_intro_text_en = db.Column(db.Text, nullable=True)
    form_intro_text = db.Column(db.Text, nullable=True)
    form_intro_text_en = db.Column(db.Text, nullable=True)
    overview_intro_text = db.Column(db.Text, nullable=True)
    overview_intro_text_en = db.Column(db.Text, nullable=True)

    # Gesamtbudget für Finanzen (optional pro Event eintragbar)
    total_budget = db.Column(db.Float, nullable=True)

    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    fields = db.relationship(
        'BookingPersonalField',
        back_populates='event',
        cascade='all, delete-orphan',
        order_by='BookingPersonalField.field_order'
    )
    entries = db.relationship(
        'BookingPersonalEntry',
        back_populates='event',
        cascade='all, delete-orphan',
        order_by='BookingPersonalEntry.order_index, BookingPersonalEntry.id'
    )
    stages = db.relationship(
        'BookingPersonalStage',
        back_populates='event',
        cascade='all, delete-orphan',
        order_by='BookingPersonalStage.order_index, BookingPersonalStage.id'
    )
    timetable_days = db.relationship(
        'BookingPersonalTimetableDay',
        back_populates='event',
        cascade='all, delete-orphan',
        order_by='BookingPersonalTimetableDay.order_index, BookingPersonalTimetableDay.id'
    )
    timetable_custom_fields = db.relationship(
        'BookingPersonalTimetableCustomField',
        back_populates='event',
        cascade='all, delete-orphan',
        order_by='BookingPersonalTimetableCustomField.order_index, BookingPersonalTimetableCustomField.id'
    )
    timetable_slots = db.relationship(
        'BookingPersonalTimetableSlot',
        back_populates='event',
        cascade='all, delete-orphan',
        order_by='BookingPersonalTimetableSlot.start_minute, BookingPersonalTimetableSlot.id'
    )
    mailbox = db.relationship('Mailbox', foreign_keys=[mailbox_id])
    creator = db.relationship('User', foreign_keys=[created_by])

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if not self.apply_token:
            self.apply_token = secrets.token_urlsafe(32)


    def get_accept_template_subject(self, lang='de'):
        if lang == 'en':
            return self.accept_template_subject_en or 'Booking Confirmation for {{ event_name }} - {{ act_name }}'
        return self.accept_template_subject or 'Zusage für {{ event_name }} - {{ act_name }}'

    def get_accept_template_body(self, lang='de'):
        if lang == 'en':
            return self.accept_template_body_en or (
                'Hello {{ contact_name }},\n\n'
                'we are thrilled to confirm your performance for {{ event_name }}!\n\n'
                'Your agreed compensation is {{ gage }}.\n'
                'You can find all details, schedule, and hospitality information in your personal overview:\n'
                '{{ overview_link }}\n\n'
                'If you have any questions, feel free to reply directly to this email.\n\n'
                'Best regards,\nYour Booking Team'
            )
        return self.accept_template_body or ''

    def get_reject_template_subject(self, lang='de'):
        if lang == 'en':
            return self.reject_template_subject_en or 'Update on your application / inquiry for {{ event_name }}'
        return self.reject_template_subject or 'Rückmeldung zu deiner Bewerbung / Anfrage für {{ event_name }}'

    def get_reject_template_body(self, lang='de'):
        if lang == 'en':
            return self.reject_template_body_en or (
                'Hello {{ contact_name }},\n\n'
                'thank you very much for your interest and application for {{ event_name }}.\n\n'
                'Unfortunately, due to limited slots, we are unable to offer you a performance slot this year.\n\n'
                'We wish you all the best and continued success with your musical journey!\n\n'
                'Best regards,\nYour Booking Team'
            )
        return self.reject_template_body or ''

    def get_invite_template_subject(self, lang='de'):
        if lang == 'en':
            return self.invite_template_subject_en or 'Artist Questionnaire for {{ event_name }} - {{ act_name }}'
        return self.invite_template_subject or 'Künstler-Fragebogen für {{ event_name }} - {{ act_name }}'

    def get_invite_template_body(self, lang='de'):
        if lang == 'en':
            return self.invite_template_body_en or (
                'Hello {{ contact_name }},\n\n'
                'we are currently preparing everything for {{ event_name }} and need some details from you '
                '(tech rider, promo pictures, hospitality, travel, etc.).\n\n'
                'Please complete our short online questionnaire at the following link:\n'
                '{{ form_link }}\n\n'
                'Thank you for your support!\n\n'
                'Best regards,\nYour Booking Team'
            )
        return self.invite_template_body or ''

    def get_apply_token(self):
        if not self.apply_token:
            self.apply_token = secrets.token_urlsafe(32)
            try:
                db.session.commit()
            except Exception:
                pass
        return self.apply_token

    def to_dict(self):
        return {
            'id': self.id,
            'name': self.name,
            'slug': self.slug,
            'description': self.description or '',
            'is_active': self.is_active,
            'mailbox_id': self.mailbox_id,
            'accept_template_subject': self.accept_template_subject or '',
            'accept_template_body': self.accept_template_body or '',
            'reject_template_subject': self.reject_template_subject or '',
            'reject_template_body': self.reject_template_body or '',
            'invite_template_subject': self.invite_template_subject or '',
            'invite_template_body': self.invite_template_body or '',
            'header_image_path': self.header_image_path or '',
            'apply_intro_text': self.apply_intro_text or '',
            'apply_intro_text_en': self.apply_intro_text_en or '',
            'form_intro_text': self.form_intro_text or '',
            'form_intro_text_en': self.form_intro_text_en or '',
            'overview_intro_text': self.overview_intro_text or '',
            'overview_intro_text_en': self.overview_intro_text_en or '',
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'entries_count': len(self.entries) if self.entries else 0,
        }


class BookingPersonalField(db.Model):
    __tablename__ = 'booking_personal_fields'

    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(db.Integer, db.ForeignKey('booking_personal_events.id', ondelete='CASCADE'), nullable=False, index=True)
    field_key = db.Column(db.String(64), nullable=False)
    label = db.Column(db.String(200), nullable=False)
    label_en = db.Column(db.String(200), nullable=True)
    field_type = db.Column(db.String(32), nullable=False)  # text, textarea, number, currency, counter, badge_select, file_upload, image_upload, formula, form_link, action_accept
    field_order = db.Column(db.Integer, default=0, nullable=False)
    width = db.Column(db.Integer, default=160, nullable=False)
    category = db.Column(db.String(100), default='Allgemein', nullable=True)
    is_required = db.Column(db.Boolean, default=False, nullable=False)
    is_external = db.Column(db.Boolean, default=False, nullable=False)  # Über externes Künstler-Formular befüllbar
    is_internal = db.Column(db.Boolean, default=True, nullable=False)   # Vom Team pflegbar
    visible_in_overview = db.Column(db.Boolean, default=True, nullable=False)  # In Zusage-Übersicht für Künstler sichtbar
    options_json = db.Column(db.Text, nullable=True)  # JSON-Array für Badge-Select Optionen z. B. [{"value":"Offen","color":"#ffc107"}]
    formula_definition = db.Column(db.String(255), nullable=True)  # z. B. "gage + booking_fee + travel + lodging + other"
    help_text = db.Column(db.String(255), nullable=True)

    event = db.relationship('BookingPersonalEvent', back_populates='fields')

    def get_options(self):
        if self.options_json:
            try:
                return json.loads(self.options_json)
            except Exception:
                return []
        return []

    def set_options(self, options):
        if options is not None:
            self.options_json = json.dumps(options, ensure_ascii=False)
        else:
            self.options_json = None

    def parse_multi_value(self, val):
        if not val:
            return []
        if isinstance(val, list):
            return [str(x) for x in val if str(x).strip()]
        if isinstance(val, str):
            val_str = val.strip()
            if val_str.startswith('[') and val_str.endswith(']'):
                try:
                    parsed = json.loads(val_str)
                    if isinstance(parsed, list):
                        return [str(x) for x in parsed if str(x).strip()]
                except Exception:
                    pass
            return [x.strip() for x in val_str.split(',') if x.strip()]
        return [str(val)]

    def to_dict(self):
        return {
            'id': self.id,
            'event_id': self.event_id,
            'field_key': self.field_key,
            'label': self.label,
            'label_en': self.label_en or self.label,
            'field_type': self.field_type,
            'field_order': self.field_order,
            'width': self.width,
            'category': self.category or 'Allgemein',
            'is_required': self.is_required,
            'is_external': self.is_external,
            'is_internal': self.is_internal,
            'visible_in_overview': self.visible_in_overview,
            'options': self.get_options(),
            'formula_definition': self.formula_definition or '',
            'help_text': self.help_text or '',
        }


class BookingPersonalEntry(db.Model):
    __tablename__ = 'booking_personal_entries'

    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(db.Integer, db.ForeignKey('booking_personal_events.id', ondelete='CASCADE'), nullable=False, index=True)
    order_index = db.Column(db.Integer, default=0, nullable=False)

    # Schnellzugriffsfelder (auch im Custom Data gepflegt)
    name = db.Column(db.String(200), nullable=True)
    email = db.Column(db.String(255), nullable=True, index=True)
    phone = db.Column(db.String(100), nullable=True)
    status = db.Column(db.String(50), default='Angefragt', nullable=False)

    # Tokens für externe Links
    form_token = db.Column(db.String(64), unique=True, nullable=False, index=True)
    form_submitted_at = db.Column(db.DateTime, nullable=True)
    overview_token = db.Column(db.String(64), unique=True, nullable=False, index=True)
    acceptance_sent_at = db.Column(db.DateTime, nullable=True)
    rejection_sent_at = db.Column(db.DateTime, nullable=True)
    invite_sent_at = db.Column(db.DateTime, nullable=True)

    # Beliebig viele Custom Fields als JSON
    custom_data_json = db.Column(db.Text, nullable=True)

    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    event = db.relationship('BookingPersonalEvent', back_populates='entries')
    files = db.relationship('BookingPersonalFile', back_populates='entry', cascade='all, delete-orphan')

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if not self.form_token:
            self.form_token = secrets.token_urlsafe(32)
        if not self.overview_token:
            self.overview_token = secrets.token_urlsafe(32)

    def get_custom_data(self):
        if self.custom_data_json:
            try:
                return json.loads(self.custom_data_json)
            except Exception:
                return {}
        return {}

    def set_custom_data(self, data):
        if data is not None:
            self.custom_data_json = json.dumps(data, ensure_ascii=False)
        else:
            self.custom_data_json = '{}'

    def get_value(self, field_key, default=None):
        data = self.get_custom_data()
        if field_key in data:
            return data[field_key]
        if field_key in ('project_name', 'auftrittsname') and self.name:
            return self.name
        if field_key in ('mail', 'email') and self.email:
            return self.email
        if field_key in ('phone', 'telefonnummer') and self.phone:
            return self.phone
        if field_key in ('status_booking', 'status') and self.status:
            return self.status
        if hasattr(self, field_key):
            val = getattr(self, field_key)
            if val is not None:
                return val
        return default

    def set_value(self, field_key, value):
        data = self.get_custom_data()
        data[field_key] = value
        self.set_custom_data(data)
        # Synchronisiere Basis-Attribute falls zutreffend
        if field_key in ('name', 'project_name') and value:
            self.name = str(value)
        elif field_key in ('email', 'mail') and value:
            self.email = str(value).strip()
        elif field_key in ('phone', 'telefonnummer') and value:
            self.phone = str(value).strip()
        elif field_key in ('status', 'status_booking') and value:
            self.status = str(value)

    @staticmethod
    def format_currency_value(val):
        """Normalisiert Währungswerte auf das Format €X.XX (oder '' wenn leer)."""
        if val is None:
            return ''
        s = str(val).strip()
        if not s or s == '-':
            return ''
        cleaned = s.replace('€', '').replace(' ', '')
        if '.' in cleaned and ',' in cleaned:
            if cleaned.rfind(',') > cleaned.rfind('.'):
                cleaned = cleaned.replace('.', '').replace(',', '.')
            else:
                cleaned = cleaned.replace(',', '')
        elif ',' in cleaned:
            cleaned = cleaned.replace(',', '.')
        try:
            num = float(cleaned)
            return f'€{num:.2f}'
        except (ValueError, TypeError):
            return s

    @staticmethod
    def _is_truthy(val):
        if isinstance(val, bool):
            return val
        if val is None:
            return False
        return str(val).strip().lower() in ('1', 'true', 'ja', 'yes', 'on')

    @staticmethod
    def _parse_tax_rate(steuersatz_val):
        if not steuersatz_val:
            return 0.0
        match = re.search(r'(\d+(?:[.,]\d+)?)\s*%', str(steuersatz_val))
        if not match:
            return 0.0
        try:
            return float(match.group(1).replace(',', '.')) / 100.0
        except (ValueError, TypeError):
            return 0.0

    @staticmethod
    def _parse_numeric_value(val, allow_percent=False):
        if val is None:
            return 0.0
        s = str(val).strip()
        if not s or s == '-':
            return 0.0
        is_pct = '%' in s
        if is_pct:
            if not allow_percent:
                return 0.0
            match = re.search(r'(-?\d+(?:[.,]\d+)?)\s*%', s)
            if not match:
                return 0.0
            try:
                return float(match.group(1).replace(',', '.')) / 100.0
            except (ValueError, TypeError):
                return 0.0
        cleaned = s.replace('€', '').replace(' ', '')
        if '.' in cleaned and ',' in cleaned:
            if cleaned.rfind(',') > cleaned.rfind('.'):
                cleaned = cleaned.replace('.', '').replace(',', '.')
            else:
                cleaned = cleaned.replace(',', '')
        elif ',' in cleaned:
            cleaned = cleaned.replace(',', '.')
        try:
            return float(cleaned)
        except (ValueError, TypeError):
            return 0.0

    @classmethod
    def _evaluate_formula_expression(cls, expr, data, tax_rate=0.0, apply_gage_tax=False):
        """Wertet eine Formel mit +, -, *, /, Klammern () und Prozent % sicher aus."""
        token_spec = [
            ('NUMBER', r'\d+(?:[.,]\d+)?'),
            ('IDENT', r'[A-Za-z_][A-Za-z0-9_]*'),
            ('OP', r'[+\-*/()%]'),
            ('SKIP', r'\s+'),
        ]
        tok_regex = '|'.join(f'(?P<{name}>{pattern})' for name, pattern in token_spec)
        tokens = []
        referenced_idents = set()
        for m in re.finditer(tok_regex, expr):
            kind = m.lastgroup
            val = m.group()
            if kind == 'SKIP':
                continue
            if kind == 'IDENT':
                referenced_idents.add(val)
            tokens.append((kind, val))

        if not tokens:
            return 0.0

        explicit_tax_ref = 'steuersatz' in referenced_idents
        pos = [0]

        def peek():
            return tokens[pos[0]] if pos[0] < len(tokens) else None

        def consume():
            tok = tokens[pos[0]]
            pos[0] += 1
            return tok

        def parse_expr():
            left = parse_term()
            while (tok := peek()) and tok[0] == 'OP' and tok[1] in ('+', '-'):
                op = consume()[1]
                right = parse_term()
                left = left + right if op == '+' else left - right
            return left

        def parse_term():
            left = parse_factor()
            while (tok := peek()) and tok[0] == 'OP' and tok[1] in ('*', '/'):
                op = consume()[1]
                right = parse_factor()
                if op == '*':
                    left = left * right
                else:
                    left = (left / right) if right != 0 else 0.0
            return left

        def parse_factor():
            tok = peek()
            if tok and tok[0] == 'OP' and tok[1] in ('+', '-'):
                op = consume()[1]
                val = parse_factor()
                return -val if op == '-' else val
            val = parse_primary()
            while (tok := peek()) and tok[0] == 'OP' and tok[1] == '%':
                consume()
                val = val / 100.0
            return val

        def parse_primary():
            tok = peek()
            if not tok:
                raise ValueError('Unerwartetes Formel-Ende')
            kind, val = tok
            if kind == 'NUMBER':
                consume()
                return float(val.replace(',', '.'))
            if kind == 'IDENT':
                consume()
                num = cls._parse_numeric_value(data.get(val), allow_percent=True)
                if val == 'gage' and apply_gage_tax and not explicit_tax_ref and tax_rate > 0:
                    num = num * (1.0 + tax_rate)
                return num
            if kind == 'OP' and val == '(':
                consume()
                inner = parse_expr()
                closing = peek()
                if not closing or closing != ('OP', ')'):
                    raise ValueError('Fehlende schließende Klammer')
                consume()
                return inner
            raise ValueError(f'Unerwartetes Token: {val}')

        result = parse_expr()
        if pos[0] != len(tokens):
            raise ValueError('Ungültige Formel-Syntax')
        return result

    def compute_formula_values(self, fields):
        """Berechnet Formelfelder wie GESAMT (inkl. +, -, *, /, Klammern und %)."""
        data = self.get_custom_data()
        changed = False
        tax_rate = self._parse_tax_rate(data.get('steuersatz'))

        for f in fields:
            if f.field_type == 'formula' and f.formula_definition:
                expr = f.formula_definition.strip()
                if not expr:
                    continue
                try:
                    total = self._evaluate_formula_expression(
                        expr,
                        data,
                        tax_rate=tax_rate,
                        apply_gage_tax=(f.field_key == 'gesamt'),
                    )
                    data[f.field_key] = f"€{total:.2f}"
                    changed = True
                except Exception:
                    pass
        if changed:
            self.set_custom_data(data)

    def to_dict(self):
        return {
            'id': self.id,
            'event_id': self.event_id,
            'order_index': self.order_index,
            'name': self.name or '',
            'email': self.email or '',
            'phone': self.phone or '',
            'status': self.status or 'Angefragt',
            'form_token': self.form_token,
            'form_submitted_at': self.form_submitted_at.isoformat() if self.form_submitted_at else None,
            'overview_token': self.overview_token,
            'acceptance_sent_at': self.acceptance_sent_at.isoformat() if self.acceptance_sent_at else None,
            'rejection_sent_at': self.rejection_sent_at.isoformat() if self.rejection_sent_at else None,
            'invite_sent_at': self.invite_sent_at.isoformat() if self.invite_sent_at else None,
            'custom_data': self.get_custom_data(),
            'files': [f.to_dict() for f in self.files],
        }


class BookingPersonalFile(db.Model):
    __tablename__ = 'booking_personal_files'

    id = db.Column(db.Integer, primary_key=True)
    entry_id = db.Column(db.Integer, db.ForeignKey('booking_personal_entries.id', ondelete='CASCADE'), nullable=False, index=True)
    field_key = db.Column(db.String(64), nullable=False)
    file_path = db.Column(db.String(500), nullable=False)
    file_name = db.Column(db.String(255), nullable=False)
    mime_type = db.Column(db.String(100), nullable=True)
    file_size = db.Column(db.Integer, nullable=True)
    is_image = db.Column(db.Boolean, default=False, nullable=False)
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    entry = db.relationship('BookingPersonalEntry', back_populates='files')

    def to_dict(self):
        return {
            'id': self.id,
            'entry_id': self.entry_id,
            'field_key': self.field_key,
            'file_path': self.file_path,
            'file_name': self.file_name,
            'mime_type': self.mime_type,
            'is_image': self.is_image,
            'uploaded_at': self.uploaded_at.isoformat() if self.uploaded_at else None,
        }


_NUMERIC_OPTION_RE = re.compile(r'^-?\s*€?\s*\d+(?:[.,]\d+)?\s*%?$')


def is_booking_formula_field(field, *, include_formula: bool = False) -> bool:
    """Return True if a BookingPersonalField or template field dict can be used in formulas/placeholders."""
    if isinstance(field, dict):
        ftype = field.get('field_type')
        fkey = field.get('field_key')
        opts = field.get('options') or []
    else:
        ftype = getattr(field, 'field_type', None)
        fkey = getattr(field, 'field_key', None)
        opts = field.get_options() if hasattr(field, 'get_options') else []

    if ftype in ('currency', 'counter', 'number') or fkey == 'steuersatz':
        return True
    if include_formula and ftype == 'formula':
        return True
    if ftype != 'badge_select' or not opts:
        return False

    has_numeric = False
    for opt in opts:
        raw = opt.get('value') if isinstance(opt, dict) else str(opt or '')
        val = (raw or '').strip()
        if not val or val == '-':
            continue
        if not _NUMERIC_OPTION_RE.match(val):
            return False
        has_numeric = True
    return has_numeric


class BookingPersonalTemplate(db.Model):
    __tablename__ = 'booking_personal_templates'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False, unique=True)
    description = db.Column(db.String(500), nullable=True)
    is_system_default = db.Column(db.Boolean, default=False, nullable=False)
    fields_schema_json = db.Column(db.Text, nullable=False)
    # Gesamtbudget für Finanzen (optional pro Event eintragbar)
    total_budget = db.Column(db.Float, nullable=True)

    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    def get_fields(self):
        if self.fields_schema_json:
            try:
                return json.loads(self.fields_schema_json)
            except Exception:
                return []
        return []

    def set_fields(self, fields_list):
        self.fields_schema_json = json.dumps(fields_list, ensure_ascii=False)

    def to_dict(self):
        return {
            'id': self.id,
            'name': self.name,
            'description': self.description or '',
            'is_system_default': self.is_system_default,
            'fields': self.get_fields(),
            'fields_count': len(self.get_fields()),
        }


def minutes_to_hhmm(minutes):
    """Formatiert Minuten ab 00:00 (auch >= 1440 für Folgetag) als HH:MM."""
    if minutes is None:
        return ''
    total = int(minutes) % (24 * 60)
    hh = total // 60
    mm = total % 60
    return f'{hh:02d}:{mm:02d}'


class BookingPersonalStage(db.Model):
    __tablename__ = 'booking_personal_stages'

    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(
        db.Integer,
        db.ForeignKey('booking_personal_events.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    name = db.Column(db.String(120), nullable=False)
    color = db.Column(db.String(32), default='primary', nullable=False)
    budget = db.Column(db.Float, nullable=True)
    notes = db.Column(db.Text, nullable=True)
    schedule_hours_json = db.Column(db.Text, nullable=True)
    order_index = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    event = db.relationship('BookingPersonalEvent', back_populates='stages')
    timetable_slots = db.relationship(
        'BookingPersonalTimetableSlot',
        back_populates='stage',
        cascade='all, delete-orphan',
        order_by='BookingPersonalTimetableSlot.start_minute, BookingPersonalTimetableSlot.id',
    )

    def get_schedule_hours(self):
        if self.schedule_hours_json:
            try:
                parsed = json.loads(self.schedule_hours_json)
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}
        return {}

    def set_schedule_hours(self, mapping):
        def _parse_hhmm(val, default_min):
            if not val or not isinstance(val, str) or ':' not in val:
                return default_min
            try:
                hh, mm = val.strip().split(':', 1)
                h_i = max(0, min(23, int(hh)))
                m_i = max(0, min(59, int(mm)))
                return h_i * 60 + m_i
            except (ValueError, TypeError):
                return default_min

        clean = {}
        for k, v in (mapping or {}).items():
            if not isinstance(v, dict):
                continue
            try:
                if v.get('active') is False or (
                    'start_time' in v and 'end_time' in v
                    and not str(v.get('start_time') or '').strip()
                    and not str(v.get('end_time') or '').strip()
                ):
                    clean[str(k)] = {
                        'active': False,
                        'start_hour': 0,
                        'end_hour': 0,
                        'start_time': '',
                        'end_time': '',
                    }
                    continue
                if 'start_time' in v or 'end_time' in v:
                    raw_st = str(v.get('start_time') or '').strip()
                    raw_et = str(v.get('end_time') or '').strip()
                    if not raw_st and not raw_et:
                        clean[str(k)] = {'active': False, 'start_hour': 0, 'end_hour': 0, 'start_time': '', 'end_time': ''}
                        continue
                    s_min = _parse_hhmm(raw_st or '00:00', 0)
                    e_min = _parse_hhmm(raw_et or '23:59', 23 * 60 + 59)
                    sh = s_min // 60
                    eh = 24 if (e_min >= 23 * 60 + 55 or e_min <= s_min) else ((e_min + 59) // 60)
                    st_str = f'{s_min // 60:02d}:{s_min % 60:02d}'
                    et_str = f'{e_min // 60:02d}:{e_min % 60:02d}'
                else:
                    sh = max(0, min(23, int(v.get('start_hour', 0))))
                    eh_raw = int(v.get('end_hour', 24))
                    eh = 24 if eh_raw == 0 else max(sh + 1, min(24, eh_raw))
                    st_str = f'{sh:02d}:00'
                    et_str = '23:59' if eh >= 24 else f'{eh:02d}:00'
                clean[str(k)] = {
                    'active': True,
                    'start_hour': sh,
                    'end_hour': eh,
                    'start_time': st_str,
                    'end_time': et_str,
                }
            except (ValueError, TypeError):
                continue
        self.schedule_hours_json = json.dumps(clean, ensure_ascii=False)

    def to_dict(self):
        return {
            'id': self.id,
            'event_id': self.event_id,
            'name': self.name,
            'color': self.color or 'primary',
            'budget': self.budget,
            'notes': self.notes or '',
            'schedule_hours': self.get_schedule_hours(),
            'order_index': self.order_index,
        }


class BookingPersonalTimetableDay(db.Model):
    __tablename__ = 'booking_personal_timetable_days'

    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(
        db.Integer,
        db.ForeignKey('booking_personal_events.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    label = db.Column(db.String(80), nullable=False)
    day_date = db.Column(db.Date, nullable=True)
    start_hour = db.Column(db.Integer, default=0, nullable=False)
    end_hour = db.Column(db.Integer, default=24, nullable=False)
    order_index = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    event = db.relationship('BookingPersonalEvent', back_populates='timetable_days')
    slots = db.relationship(
        'BookingPersonalTimetableSlot',
        back_populates='day',
        cascade='all, delete-orphan',
        order_by='BookingPersonalTimetableSlot.start_minute, BookingPersonalTimetableSlot.id',
    )

    def to_dict(self):
        return {
            'id': self.id,
            'event_id': self.event_id,
            'label': self.label,
            'day_date': self.day_date.isoformat() if self.day_date else None,
            'start_hour': self.start_hour,
            'end_hour': self.end_hour,
            'order_index': self.order_index,
        }


class BookingPersonalTimetableCustomField(db.Model):
    __tablename__ = 'booking_personal_timetable_custom_fields'

    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(
        db.Integer,
        db.ForeignKey('booking_personal_events.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    field_key = db.Column(db.String(80), nullable=False)
    label = db.Column(db.String(120), nullable=False)
    field_type = db.Column(db.String(32), default='text', nullable=False)
    is_internal = db.Column(db.Boolean, default=True, nullable=False)
    order_index = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    event = db.relationship('BookingPersonalEvent', back_populates='timetable_custom_fields')

    def to_dict(self):
        return {
            'id': self.id,
            'event_id': self.event_id,
            'field_key': self.field_key,
            'label': self.label,
            'field_type': self.field_type or 'text',
            'is_internal': bool(self.is_internal),
            'order_index': self.order_index,
        }


class BookingPersonalTimetableSlot(db.Model):
    __tablename__ = 'booking_personal_timetable_slots'

    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(
        db.Integer,
        db.ForeignKey('booking_personal_events.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    day_id = db.Column(
        db.Integer,
        db.ForeignKey('booking_personal_timetable_days.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    stage_id = db.Column(
        db.Integer,
        db.ForeignKey('booking_personal_stages.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    entry_id = db.Column(
        db.Integer,
        db.ForeignKey('booking_personal_entries.id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )
    slot_type = db.Column(db.String(32), default='artist', nullable=False)
    title = db.Column(db.String(200), nullable=True)
    start_minute = db.Column(db.Integer, nullable=False)
    end_minute = db.Column(db.Integer, nullable=False)
    is_public = db.Column(db.Boolean, default=True, nullable=False)
    public_notes = db.Column(db.Text, nullable=True)
    internal_notes = db.Column(db.Text, nullable=True)
    custom_values_json = db.Column(db.Text, nullable=True)
    color = db.Column(db.String(32), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    event = db.relationship('BookingPersonalEvent', back_populates='timetable_slots')
    day = db.relationship('BookingPersonalTimetableDay', back_populates='slots')
    stage = db.relationship('BookingPersonalStage', back_populates='timetable_slots')
    entry = db.relationship('BookingPersonalEntry', foreign_keys=[entry_id])

    def get_custom_values(self):
        if self.custom_values_json:
            try:
                parsed = json.loads(self.custom_values_json)
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}
        return {}

    def set_custom_values(self, data_dict):
        self.custom_values_json = json.dumps(data_dict or {}, ensure_ascii=False)

    def format_time_range(self):
        return f'{minutes_to_hhmm(self.start_minute)}–{minutes_to_hhmm(self.end_minute)}'

    def to_dict(self):
        entry_name = None
        entry_status = None
        if self.entry is not None:
            custom = self.entry.get_custom_data()
            entry_name = (
                custom.get('project_name')
                or custom.get('auftrittsname_projektname')
                or custom.get('artist_name')
                or self.entry.name
            )
            entry_status = custom.get('status_booking') or self.entry.status
        return {
            'id': self.id,
            'event_id': self.event_id,
            'day_id': self.day_id,
            'stage_id': self.stage_id,
            'entry_id': self.entry_id,
            'entry_name': entry_name,
            'entry_status': entry_status,
            'slot_type': self.slot_type or 'artist',
            'title': self.title or '',
            'start_minute': self.start_minute,
            'end_minute': self.end_minute,
            'start_time': minutes_to_hhmm(self.start_minute),
            'end_time': minutes_to_hhmm(self.end_minute),
            'time_range': self.format_time_range(),
            'is_public': bool(self.is_public),
            'public_notes': self.public_notes or '',
            'internal_notes': self.internal_notes or '',
            'custom_values': self.get_custom_values(),
            'color': self.color or '',
        }

