"""Models for Key Management (Schlüssel- & Schließanlagenverwaltung, public-only)."""

from __future__ import annotations

from datetime import datetime

from app import db

KEY_STATUS_IN_VAULT = 'in_vault'
KEY_STATUS_ISSUED = 'issued'
KEY_STATUS_LOST = 'lost'
KEY_STATUS_DEFECTIVE = 'defective'
KEY_STATUSES = (
    KEY_STATUS_IN_VAULT,
    KEY_STATUS_ISSUED,
    KEY_STATUS_LOST,
    KEY_STATUS_DEFECTIVE,
)

HANDOVER_TYPE_ISSUE = 'issue'
HANDOVER_TYPE_RETURN = 'return'
HANDOVER_TYPES = (HANDOVER_TYPE_ISSUE, HANDOVER_TYPE_RETURN)


def _key_label(system_number, serial_number, type_number) -> str:
    label = f'{system_number} · {serial_number}' if system_number else (serial_number or '')
    if type_number:
        label += f' ({type_number})'
    return label


class KeyFolder(db.Model):
    """Nested folder for organizing keys / locking systems on site."""

    __tablename__ = 'key_folders'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, index=True)
    color = db.Column(db.String(16), nullable=False, default='#6c757d')
    description = db.Column(db.Text, nullable=True)
    parent_id = db.Column(
        db.Integer,
        db.ForeignKey('key_folders.id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )
    position = db.Column(db.Integer, nullable=False, default=0)
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    parent = db.relationship(
        'KeyFolder',
        remote_side=[id],
        backref=db.backref('children', order_by='KeyFolder.position, KeyFolder.name'),
    )
    creator = db.relationship('User', foreign_keys=[created_by])
    keys = db.relationship('KeyItem', back_populates='folder', order_by='KeyItem.serial_number')

    @property
    def ancestors(self) -> list['KeyFolder']:
        """Ordered list from root folder down to self (cycle-safe)."""
        chain: list[KeyFolder] = []
        seen: set[int] = set()
        curr: KeyFolder | None = self
        while curr is not None and curr.id not in seen:
            seen.add(curr.id)
            chain.append(curr)
            curr = curr.parent
        chain.reverse()
        return chain

    @property
    def full_path(self) -> str:
        return ' / '.join(f.name for f in self.ancestors)


class KeyPerson(db.Model):
    """Recipient/holder of keys (either linked portal user or external person)."""

    __tablename__ = 'key_persons'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey('users.id', ondelete='SET NULL'),
        nullable=True,
        unique=True,
        index=True,
    )
    full_name = db.Column(db.String(255), nullable=False, index=True)
    phone = db.Column(db.String(50), nullable=False)
    email = db.Column(db.String(255), nullable=True)
    role_or_org = db.Column(db.String(255), nullable=True)
    notes = db.Column(db.Text, nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    user = db.relationship('User', foreign_keys=[user_id])
    creator = db.relationship('User', foreign_keys=[created_by])
    held_keys = db.relationship(
        'KeyItem',
        back_populates='current_holder',
        order_by='KeyItem.serial_number',
    )
    handovers = db.relationship(
        'KeyHandover',
        back_populates='person',
        order_by='KeyHandover.handover_date.desc(), KeyHandover.id.desc()',
    )

    @property
    def is_portal_user(self) -> bool:
        return self.user_id is not None


class KeyItem(db.Model):
    """Individual physical key identified by its embossed serial number."""

    __tablename__ = 'key_items'

    id = db.Column(db.Integer, primary_key=True)
    locking_system_number = db.Column(db.String(120), nullable=True, index=True)
    serial_number = db.Column(db.String(120), nullable=False, unique=True, index=True)
    type_number = db.Column(db.String(80), nullable=True)
    tag_number = db.Column(db.String(80), nullable=True, index=True)
    locking_authority = db.Column(db.String(255), nullable=False)
    description = db.Column(db.Text, nullable=True)
    vault_location = db.Column(db.String(120), nullable=True)
    status = db.Column(db.String(20), nullable=False, default=KEY_STATUS_IN_VAULT, index=True)
    folder_id = db.Column(
        db.Integer,
        db.ForeignKey('key_folders.id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )
    current_holder_id = db.Column(
        db.Integer,
        db.ForeignKey('key_persons.id', ondelete='SET NULL'),
        nullable=True,
        index=True,
    )
    last_inventory_at = db.Column(db.DateTime, nullable=True)
    last_inventory_by_id = db.Column(
        db.Integer,
        db.ForeignKey('users.id', ondelete='SET NULL'),
        nullable=True,
    )
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    folder = db.relationship('KeyFolder', back_populates='keys')
    current_holder = db.relationship('KeyPerson', back_populates='held_keys')
    last_inventory_by = db.relationship('User', foreign_keys=[last_inventory_by_id])
    creator = db.relationship('User', foreign_keys=[created_by])
    handover_items = db.relationship('KeyHandoverItem', back_populates='key_item')

    @property
    def display_label(self) -> str:
        """Vollständige Kennung: Schließsystem · Seriennummer (Typ-Nr.)."""
        return _key_label(self.locking_system_number, self.serial_number, self.type_number)


class KeyHandover(db.Model):
    """Signed handover or return protocol with stored FES-signed PDF."""

    __tablename__ = 'key_handovers'

    id = db.Column(db.Integer, primary_key=True)
    protocol_number = db.Column(db.String(64), nullable=False, unique=True, index=True)
    handover_type = db.Column(db.String(20), nullable=False, default=HANDOVER_TYPE_ISSUE, index=True)
    person_id = db.Column(
        db.Integer,
        db.ForeignKey('key_persons.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    issuer_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    issuer_name = db.Column(db.String(255), nullable=False)
    handover_date = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)
    notes = db.Column(db.Text, nullable=True)
    liability_accepted = db.Column(db.Boolean, nullable=False, default=True)
    recipient_signature_b64 = db.Column(db.Text, nullable=True)
    issuer_signature_b64 = db.Column(db.Text, nullable=True)
    fes_cert_serial = db.Column(db.String(128), nullable=True)
    fes_signed_at = db.Column(db.DateTime, nullable=True)
    pdf_filename = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    person = db.relationship('KeyPerson', back_populates='handovers')
    issuer_user = db.relationship('User', foreign_keys=[issuer_user_id])
    items = db.relationship(
        'KeyHandoverItem',
        back_populates='handover',
        cascade='all, delete-orphan',
        order_by='KeyHandoverItem.id',
    )


class KeyHandoverItem(db.Model):
    """Snapshot of each physical key included in a handover/return protocol."""

    __tablename__ = 'key_handover_items'

    id = db.Column(db.Integer, primary_key=True)
    handover_id = db.Column(
        db.Integer,
        db.ForeignKey('key_handovers.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    key_item_id = db.Column(
        db.Integer,
        db.ForeignKey('key_items.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    serial_number_snapshot = db.Column(db.String(120), nullable=False)
    locking_authority_snapshot = db.Column(db.String(255), nullable=False)
    locking_system_number_snapshot = db.Column(db.String(120), nullable=True)
    type_number_snapshot = db.Column(db.String(80), nullable=True)
    tag_number_snapshot = db.Column(db.String(80), nullable=True)
    vault_location_snapshot = db.Column(db.String(120), nullable=True)
    description_snapshot = db.Column(db.Text, nullable=True)
    condition_note = db.Column(db.String(255), nullable=True)

    handover = db.relationship('KeyHandover', back_populates='items')
    key_item = db.relationship('KeyItem', back_populates='handover_items')

    @property
    def display_label(self) -> str:
        return _key_label(
            self.locking_system_number_snapshot,
            self.serial_number_snapshot,
            self.type_number_snapshot,
        )
