from datetime import datetime, date, timedelta
from app import db
from app.utils.lengths import parse_length_to_meters


class ProductFolder(db.Model):
    """Ordner für Produkte zur besseren Organisation."""
    __tablename__ = 'product_folders'
    
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False, unique=True, index=True)
    description = db.Column(db.Text, nullable=True)
    color = db.Column(db.String(7), nullable=True)  # Hex-Farbe für visuelle Unterscheidung
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    creator = db.relationship('User', foreign_keys=[created_by])
    products = db.relationship('Product', back_populates='folder')
    
    def __repr__(self):
        return f'<ProductFolder {self.name}>'
    
    @property
    def product_count(self):
        """Anzahl der Produkte in diesem Ordner."""
        return len(self.products)


class Product(db.Model):
    __tablename__ = 'products'
    
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False, index=True)
    description = db.Column(db.Text, nullable=True)
    category = db.Column(db.String(100), nullable=True)  # Eventtechnik-spezifisch
    serial_number = db.Column(db.String(100), nullable=True, index=True)
    condition = db.Column(db.String(50), nullable=True)  # z.B. "Neu", "Gut", "Beschädigt"
    location = db.Column(db.String(255), nullable=True)  # Lagerort
    length = db.Column(db.String(50), nullable=True)  # Länge (z.B. "5m", "120cm")
    purchase_date = db.Column(db.Date, nullable=True)  # Anschaffungsdatum
    status = db.Column(db.String(20), default='available', nullable=False, index=True)  # 'available', 'borrowed', 'missing', 'defective', 'in_repair', 'retired'
    item_type = db.Column(db.String(20), default='asset', nullable=False, index=True)  # 'asset' oder 'consumable'
    min_stock = db.Column(db.Integer, default=0, nullable=False)  # Reorder-Schwelle für Verbrauchsmaterial
    reorder_note = db.Column(db.String(255), nullable=True)
    image_path = db.Column(db.String(500), nullable=True)  # Pfad zum Produktbild
    qr_code_data = db.Column(db.String(255), nullable=True)  # QR-Code-Wert (z.B. "PROD-{id}")
    folder_id = db.Column(db.Integer, db.ForeignKey('product_folders.id'), nullable=True, index=True)  # Ordner-Zuordnung
    # Phase C fields
    weight_kg = db.Column(db.Float, nullable=True)
    width_cm = db.Column(db.Float, nullable=True)
    height_cm = db.Column(db.Float, nullable=True)
    depth_cm = db.Column(db.Float, nullable=True)
    purchase_price = db.Column(db.Numeric(12, 2), nullable=True)
    replacement_value = db.Column(db.Numeric(12, 2), nullable=True)
    dguv_last_check = db.Column(db.Date, nullable=True)
    dguv_next_check = db.Column(db.Date, nullable=True)
    dguv_interval_months = db.Column(db.Integer, nullable=True)
    external_barcode = db.Column(db.String(100), nullable=True, index=True)
    damage_image_path = db.Column(db.String(500), nullable=True)
    # Eigentümer: Portalnutzer und/oder Freitext-Label (Vorschläge aus bestehenden Labels)
    owner_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, index=True)
    owner_label = db.Column(db.String(255), nullable=True)
    
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    creator = db.relationship('User', foreign_keys=[created_by])
    owner_user = db.relationship('User', foreign_keys=[owner_user_id])
    folder = db.relationship('ProductFolder', back_populates='products')
    borrow_transactions = db.relationship('BorrowTransaction', back_populates='product', cascade='all, delete-orphan')
    checkout_items = db.relationship('CheckoutItem', back_populates='product', cascade='all, delete-orphan')
    lots = db.relationship('ProductLot', back_populates='product', cascade='all, delete-orphan')
    status_history = db.relationship('ProductStatusHistory', back_populates='product', cascade='all, delete-orphan')
    stock_movements = db.relationship('StockMovement', back_populates='product', cascade='all, delete-orphan')
    
    def __repr__(self):
        return f'<Product {self.name}>'
    
    @property
    def is_available(self):
        """Prüft ob das Produkt verfügbar ist."""
        return self.status == 'available'
    
    @property
    def is_missing(self):
        """Prüft ob das Produkt als fehlend markiert ist."""
        return self.status == 'missing'
    
    @property
    def length_meters(self):
        """Gibt die Länge als Meter-Wert zurück (float)."""
        return parse_length_to_meters(self.length)
    
    @property
    def current_borrow(self):
        """Gibt die aktuelle aktive Ausleihe zurück, falls vorhanden."""
        return BorrowTransaction.query.filter_by(
            product_id=self.id,
            status='active'
        ).first()

    @property
    def total_on_hand(self):
        """Summierter physischer Bestand über alle Lots."""
        if self.item_type != 'consumable':
            return 1 if self.status not in {'retired'} else 0
        return int(sum((lot.quantity_on_hand or 0) for lot in self.lots))

    @property
    def total_reserved(self):
        """Reservierter Bestand über alle Lots."""
        if self.item_type != 'consumable':
            return 0
        return int(sum((lot.quantity_reserved or 0) for lot in self.lots))

    @property
    def total_available(self):
        """Verfügbarer Bestand nach Reservierungen."""
        if self.item_type != 'consumable':
            return 1 if self.status == 'available' else 0
        return max(0, self.total_on_hand - self.total_reserved)

    @property
    def needs_reorder(self):
        """Ob Verbrauchsmaterial unter Mindestbestand liegt."""
        if self.item_type != 'consumable':
            return False
        return self.total_available <= max(0, self.min_stock or 0)


class BorrowTransaction(db.Model):
    __tablename__ = 'borrow_transactions'
    
    id = db.Column(db.Integer, primary_key=True)
    transaction_number = db.Column(db.String(50), unique=True, nullable=False, index=True)  # Ausleihvorgangsnummer
    borrow_group_id = db.Column(db.String(50), nullable=True, index=True)  # Gruppierungs-ID für Mehrfachausleihen
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=False)
    borrower_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)  # Wer leiht aus
    borrowed_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)  # Wer registriert die Ausleihe
    borrow_date = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    expected_return_date = db.Column(db.Date, nullable=False)
    actual_return_date = db.Column(db.Date, nullable=True)
    status = db.Column(db.String(20), default='active', nullable=False, index=True)  # 'active', 'returned'
    qr_code_data = db.Column(db.String(255), nullable=True)  # QR-Code für den Ausleihvorgang (z.B. "BORROW-{transaction_number}")
    
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    product = db.relationship('Product', back_populates='borrow_transactions')
    borrower = db.relationship('User', foreign_keys=[borrower_id])
    borrowed_by = db.relationship('User', foreign_keys=[borrowed_by_id])
    
    def __repr__(self):
        return f'<BorrowTransaction {self.transaction_number}>'
    
    @property
    def is_overdue(self):
        """Prüft ob die Ausleihe überfällig ist."""
        if self.status == 'returned':
            return False
        return date.today() > self.expected_return_date
    
    def mark_as_returned(self):
        """Markiert die Ausleihe als zurückgegeben."""
        self.status = 'returned'
        self.actual_return_date = date.today()
        if self.product:
            self.product.status = 'available'


class Checkout(db.Model):
    """Ausleihvorgang (Kopf): mehrere Artikel in einem Checkout."""
    __tablename__ = 'checkouts'

    id = db.Column(db.Integer, primary_key=True)
    checkout_number = db.Column(db.String(50), unique=True, nullable=False, index=True)
    event_name = db.Column(db.String(255), nullable=False)
    borrower_name = db.Column(db.String(255), nullable=False)
    borrower_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, index=True)
    contact_email = db.Column(db.String(255), nullable=True)
    start_date = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    end_date = db.Column(db.DateTime, nullable=False)
    status = db.Column(db.String(30), default='active', nullable=False, index=True)  # active | partially_returned | completed
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    qr_code_data = db.Column(db.String(255), nullable=True)
    legacy_borrow_group_id = db.Column(db.String(50), nullable=True, index=True)
    event_id = db.Column(db.Integer, db.ForeignKey('events.id'), nullable=True, index=True)
    event_appointment_id = db.Column(db.Integer, db.ForeignKey('event_appointments.id'), nullable=True, index=True)
    receipt_email_sent = db.Column(db.Boolean, default=False, nullable=False)
    return_email_sent = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    borrower = db.relationship('User', foreign_keys=[borrower_id])
    creator = db.relationship('User', foreign_keys=[created_by])
    items = db.relationship('CheckoutItem', back_populates='checkout', cascade='all, delete-orphan')
    event = db.relationship('Event', foreign_keys=[event_id])
    event_appointment = db.relationship('EventAppointment', foreign_keys=[event_appointment_id])

    def __repr__(self):
        return f'<Checkout {self.checkout_number}>'

    @property
    def active_items(self):
        return [item for item in self.items if item.returned_at is None]

    @property
    def returned_items(self):
        return [item for item in self.items if item.returned_at is not None]

    @property
    def is_overdue(self):
        if self.status == 'completed':
            return False
        end = self.end_date.date() if isinstance(self.end_date, datetime) else self.end_date
        return date.today() > end and len(self.active_items) > 0

    def refresh_status(self):
        total = len(self.items)
        if total == 0:
            self.status = 'completed'
            return self.status
        returned = len(self.returned_items)
        if returned == 0:
            self.status = 'active'
        elif returned >= total:
            self.status = 'completed'
        else:
            self.status = 'partially_returned'
        return self.status


class CheckoutItem(db.Model):
    """Einzelner Artikel in einem Checkout."""
    __tablename__ = 'checkout_items'

    id = db.Column(db.Integer, primary_key=True)
    checkout_id = db.Column(db.Integer, db.ForeignKey('checkouts.id'), nullable=False, index=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=False, index=True)
    source_set_id = db.Column(db.Integer, db.ForeignKey('product_sets.id'), nullable=True, index=True)
    returned_at = db.Column(db.DateTime, nullable=True)
    return_email_sent = db.Column(db.Boolean, default=False, nullable=False)
    legacy_transaction_id = db.Column(db.Integer, nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    checkout = db.relationship('Checkout', back_populates='items')
    product = db.relationship('Product', back_populates='checkout_items')
    source_set = db.relationship('ProductSet', foreign_keys=[source_set_id])

    def __repr__(self):
        return f'<CheckoutItem checkout={self.checkout_id} product={self.product_id}>'

    @property
    def is_out(self):
        return self.returned_at is None


class ProductSet(db.Model):
    """Produktset - mehrere Produkte zu einem Set zusammengefasst."""
    __tablename__ = 'product_sets'
    
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False, index=True)
    description = db.Column(db.Text, nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    creator = db.relationship('User', foreign_keys=[created_by])
    items = db.relationship('ProductSetItem', back_populates='set', cascade='all, delete-orphan')
    
    def __repr__(self):
        return f'<ProductSet {self.name}>'
    
    @property
    def product_count(self):
        """Anzahl der Produkte im Set."""
        return len(self.items)


class ProductSetItem(db.Model):
    """Einzelnes Produkt in einem Set."""
    __tablename__ = 'product_set_items'
    
    id = db.Column(db.Integer, primary_key=True)
    set_id = db.Column(db.Integer, db.ForeignKey('product_sets.id'), nullable=False, index=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=False, index=True)
    quantity = db.Column(db.Integer, default=1, nullable=False)
    
    # Relationships
    set = db.relationship('ProductSet', back_populates='items')
    product = db.relationship('Product')
    
    def __repr__(self):
        return f'<ProductSetItem {self.product_id} in Set {self.set_id}>'
    
    __table_args__ = (
        db.UniqueConstraint('set_id', 'product_id', name='uq_set_product'),
    )


class ProductDocument(db.Model):
    """Dokumente für Produkte (Handbücher, Datenblätter, etc.).

    Entweder eine hochgeladene Datei (file_path) und/oder eine Verknüpfung
    zu einer Bedienungsanleitung (manual_id). Mindestens eines von beiden
    muss gesetzt sein (App-Validierung).
    """
    __tablename__ = 'product_documents'
    
    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=False, index=True)
    manual_id = db.Column(db.Integer, db.ForeignKey('manuals.id'), nullable=True, index=True)
    # Nullable: reine Manual-Verknüpfung ohne lokale Datei
    file_path = db.Column(db.String(500), nullable=True)
    file_name = db.Column(db.String(255), nullable=True)
    # handbook|datasheet|invoice|warranty|dguv|other
    file_type = db.Column(db.String(50), nullable=False)
    file_size = db.Column(db.Integer, nullable=True)
    uploaded_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    
    # Relationships
    product = db.relationship('Product', backref='documents')
    manual = db.relationship('Manual', foreign_keys=[manual_id])
    uploader = db.relationship('User', foreign_keys=[uploaded_by])

    @property
    def has_file(self):
        return bool(self.file_path)

    @property
    def display_name(self):
        if self.file_name:
            return self.file_name
        if self.manual is not None:
            return self.manual.title
        return f'Document #{self.id}'
    
    def __repr__(self):
        return f'<ProductDocument {self.display_name} for Product {self.product_id}>'


class DguvExamination(db.Model):
    """Unveränderlicher DGUV-V3-Prüfeintrag (append-only)."""
    __tablename__ = 'dguv_examinations'

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=False, index=True)
    examiner_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    examiner_name = db.Column(db.String(255), nullable=False)
    examiner_email = db.Column(db.String(255), nullable=False)

    device_name = db.Column(db.String(255), nullable=False)
    device_serial = db.Column(db.String(100), nullable=True)
    device_calibration_date = db.Column(db.Date, nullable=True)

    visual_ok = db.Column(db.Boolean, nullable=False)
    r_pe_ohm = db.Column(db.Float, nullable=True)
    r_iso_mohm = db.Column(db.Float, nullable=True)
    i_pe_ma = db.Column(db.Float, nullable=True)
    i_touch_ma = db.Column(db.Float, nullable=True)
    function_ok = db.Column(db.Boolean, nullable=False)

    r_pe_limit = db.Column(db.Float, nullable=False, default=0.3)
    r_iso_limit = db.Column(db.Float, nullable=False, default=1.0)
    r_pe_pass = db.Column(db.Boolean, nullable=True)
    r_iso_pass = db.Column(db.Boolean, nullable=True)

    # passed | deficient | failed
    overall_result = db.Column(db.String(20), nullable=False, index=True)
    interval_months = db.Column(db.Integer, nullable=False)
    exam_date = db.Column(db.Date, nullable=False, index=True)
    next_exam_date = db.Column(db.Date, nullable=False)

    pdf_sha256 = db.Column(db.String(64), nullable=False)
    pdf_document_id = db.Column(db.Integer, db.ForeignKey('product_documents.id'), nullable=True)
    signature_serial = db.Column(db.String(64), nullable=True)
    signed_at = db.Column(db.DateTime, nullable=False)
    otp_verified_at = db.Column(db.DateTime, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    product = db.relationship('Product', backref=db.backref('dguv_examinations', lazy='dynamic'))
    examiner = db.relationship('User', foreign_keys=[examiner_user_id])
    pdf_document = db.relationship('ProductDocument', foreign_keys=[pdf_document_id])

    def __repr__(self):
        return f'<DguvExamination {self.id} product={self.product_id} result={self.overall_result}>'


class SavedFilter(db.Model):
    """Gespeicherte Filter für Produktsuche."""
    __tablename__ = 'saved_filters'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    name = db.Column(db.String(100), nullable=False)
    filter_data = db.Column(db.Text, nullable=False)  # JSON als String
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    
    # Relationships
    user = db.relationship('User', foreign_keys=[user_id])
    
    def __repr__(self):
        return f'<SavedFilter {self.name} by User {self.user_id}>'


class ProductFavorite(db.Model):
    """Favoriten - Benutzer können Produkte als Favoriten markieren."""
    __tablename__ = 'product_favorites'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    
    # Relationships
    user = db.relationship('User', foreign_keys=[user_id])
    product = db.relationship('Product')
    
    def __repr__(self):
        return f'<ProductFavorite User {self.user_id} -> Product {self.product_id}>'
    
    __table_args__ = (
        db.UniqueConstraint('user_id', 'product_id', name='uq_user_product_favorite'),
    )


class Inventory(db.Model):
    """Inventur-Session - Verwaltet eine Inventur-Session."""
    __tablename__ = 'inventories'
    
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    description = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(20), default='active', nullable=False, index=True)  # 'active', 'completed'
    started_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    started_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    completed_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    starter = db.relationship('User', foreign_keys=[started_by])
    items = db.relationship('InventoryItem', back_populates='inventory', cascade='all, delete-orphan')
    
    def __repr__(self):
        return f'<Inventory {self.name} ({self.status})>'
    
    @property
    def checked_count(self):
        """Anzahl der inventierten Produkte."""
        from sqlalchemy import inspect as sa_inspect
        if 'items' not in sa_inspect(self).unloaded:
            return sum(1 for item in self.items if item.checked)
        return InventoryItem.query.filter_by(inventory_id=self.id, checked=True).count()
    
    @property
    def total_count(self):
        """Gesamtanzahl der Produkte in dieser Inventur."""
        return len(self.items)


class InventoryItem(db.Model):
    """Einzelne Produkt-Einträge in einer Inventur."""
    __tablename__ = 'inventory_items'
    
    id = db.Column(db.Integer, primary_key=True)
    inventory_id = db.Column(db.Integer, db.ForeignKey('inventories.id'), nullable=False, index=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=False, index=True)
    checked = db.Column(db.Boolean, default=False, nullable=False)
    notes = db.Column(db.Text, nullable=True)
    counted_quantity = db.Column(db.Integer, nullable=True)  # Gezählte Menge (z.B. gleiche Kabel)
    location_changed = db.Column(db.Boolean, default=False, nullable=False)
    new_location = db.Column(db.String(255), nullable=True)
    condition_changed = db.Column(db.Boolean, default=False, nullable=False)
    new_condition = db.Column(db.String(50), nullable=True)
    checked_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    checked_at = db.Column(db.DateTime, nullable=True)
    version = db.Column(db.Integer, default=1, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    inventory = db.relationship('Inventory', back_populates='items')
    product = db.relationship('Product')
    checker = db.relationship('User', foreign_keys=[checked_by])
    
    # Unique constraint: Ein Produkt kann nur einmal pro Inventur vorkommen
    __table_args__ = (db.UniqueConstraint('inventory_id', 'product_id', name='uq_inventory_product'),)
    
    def __repr__(self):
        return f'<InventoryItem Inventory {self.inventory_id} -> Product {self.product_id} (checked: {self.checked})>'


class LengthColorMapping(db.Model):
    """Zuordnung von Längen zu Farben für QR-Code-Labels."""
    __tablename__ = 'length_color_mappings'
    
    id = db.Column(db.Integer, primary_key=True)
    length_meters = db.Column(db.Float, nullable=False, unique=True, index=True)  # Länge in Metern
    color_hex = db.Column(db.String(7), nullable=False)  # Hex-Farbe (z.B. "#FF0000")
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    
    def __repr__(self):
        return f'<LengthColorMapping {self.length_meters}m -> {self.color_hex}>'


class ProductLot(db.Model):
    """Chargen-/Bestandslot für Verbrauchsmaterial."""
    __tablename__ = 'product_lots'

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=False, index=True)
    lot_code = db.Column(db.String(100), nullable=True, index=True)
    supplier = db.Column(db.String(255), nullable=True)
    expiration_date = db.Column(db.Date, nullable=True)
    quantity_on_hand = db.Column(db.Integer, default=0, nullable=False)
    quantity_reserved = db.Column(db.Integer, default=0, nullable=False)
    unit_cost_cents = db.Column(db.Integer, nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    product = db.relationship('Product', back_populates='lots')
    creator = db.relationship('User', foreign_keys=[created_by])
    movements = db.relationship('StockMovement', back_populates='lot', cascade='all, delete-orphan')

    def __repr__(self):
        return f'<ProductLot product={self.product_id} lot={self.lot_code or self.id}>'


class StockMovement(db.Model):
    """Bestandsbewegung für nachvollziehbare Mengenänderungen."""
    __tablename__ = 'stock_movements'

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=False, index=True)
    lot_id = db.Column(db.Integer, db.ForeignKey('product_lots.id'), nullable=True, index=True)
    movement_type = db.Column(db.String(20), nullable=False, index=True)  # IN, OUT, ADJUST, CONSUME, RETURN, RESERVE, RELEASE
    quantity_delta = db.Column(db.Integer, nullable=False)
    quantity_after = db.Column(db.Integer, nullable=True)
    reason = db.Column(db.String(255), nullable=True)
    context_type = db.Column(db.String(50), nullable=True)  # borrow, inventory, maintenance, manual
    context_id = db.Column(db.String(64), nullable=True)
    performed_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    product = db.relationship('Product', back_populates='stock_movements')
    lot = db.relationship('ProductLot', back_populates='movements')
    performer = db.relationship('User', foreign_keys=[performed_by])

    def __repr__(self):
        return f'<StockMovement product={self.product_id} type={self.movement_type} delta={self.quantity_delta}>'


class ProductStatusHistory(db.Model):
    """Historie von Statuswechseln (Lifecycle)."""
    __tablename__ = 'product_status_history'

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=False, index=True)
    old_status = db.Column(db.String(20), nullable=True, index=True)
    new_status = db.Column(db.String(20), nullable=False, index=True)
    reason = db.Column(db.String(255), nullable=True)
    note = db.Column(db.Text, nullable=True)
    changed_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    changed_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)

    product = db.relationship('Product', back_populates='status_history')
    changer = db.relationship('User', foreign_keys=[changed_by])

    def __repr__(self):
        return f'<ProductStatusHistory product={self.product_id} {self.old_status}->{self.new_status}>'


class InventoryItemLock(db.Model):
    """Soft-Lock für kollaborative Inventur."""
    __tablename__ = 'inventory_item_locks'

    id = db.Column(db.Integer, primary_key=True)
    inventory_id = db.Column(db.Integer, db.ForeignKey('inventories.id'), nullable=False, index=True)
    product_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=False, index=True)
    locked_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    lock_reason = db.Column(db.String(120), nullable=True)
    expires_at = db.Column(db.DateTime, nullable=False, index=True)
    last_heartbeat_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    inventory = db.relationship('Inventory')
    product = db.relationship('Product')
    locker = db.relationship('User', foreign_keys=[locked_by])

    __table_args__ = (
        db.UniqueConstraint('inventory_id', 'product_id', name='uq_inventory_product_lock'),
    )

    @property
    def is_active(self):
        return self.expires_at > datetime.utcnow()

    def refresh(self, ttl_seconds=90):
        now = datetime.utcnow()
        self.last_heartbeat_at = now
        self.expires_at = now + timedelta(seconds=ttl_seconds)

    def __repr__(self):
        return f'<InventoryItemLock inv={self.inventory_id} product={self.product_id} by={self.locked_by}>'