from datetime import datetime
from flask_login import UserMixin
from argon2 import PasswordHasher
from app import db
import json

ph = PasswordHasher()


class User(UserMixin, db.Model):
    __tablename__ = 'users'
    
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    first_name = db.Column(db.String(50), nullable=False)
    last_name = db.Column(db.String(50), nullable=False)
    phone = db.Column(db.String(20), nullable=True)
    
    # User status and role
    is_active = db.Column(db.Boolean, default=False, nullable=False)
    is_admin = db.Column(db.Boolean, default=False, nullable=False)
    is_super_admin = db.Column(db.Boolean, default=False, nullable=False)  # Hauptadministrator - kann Admin-Rechte nicht entzogen bekommen
    
    # Email confirmation
    confirmation_code = db.Column(db.String(6), nullable=True)
    confirmation_code_expires = db.Column(db.DateTime, nullable=True)
    is_email_confirmed = db.Column(db.Boolean, default=False, nullable=False)
    
    # Password reset (stores SHA-256 hex of token_urlsafe secret)
    password_reset_code = db.Column(db.String(128), nullable=True)
    password_reset_code_expires = db.Column(db.DateTime, nullable=True)
    
    # Profile settings
    profile_picture = db.Column(db.String(255), nullable=True)
    accent_color = db.Column(db.String(7), default='#0d6efd')  # Bootstrap primary blue
    accent_gradient = db.Column(db.String(255), nullable=True)  # CSS gradient string
    dark_mode = db.Column(db.Boolean, default=False)
    oled_mode = db.Column(db.Boolean, default=False)  # OLED Dark Mode mit echtem Schwarz
    language = db.Column(db.String(10), default='de', nullable=False)
    preferred_layout = db.Column(db.String(20), default='auto', nullable=False)  # 'auto', 'mobile', 'desktop'
    
    # Timestamps
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    last_login = db.Column(db.DateTime, nullable=True)
    last_seen = db.Column(db.DateTime, nullable=True)  # Last activity timestamp for online status
    
    # Localization
    language = db.Column(db.String(10), default='de', nullable=False)
    
    # Push Notifications
    push_subscription = db.Column(db.Text, nullable=True)  # JSON string of push subscription
    notifications_enabled = db.Column(db.Boolean, default=True, nullable=False)
    chat_notifications = db.Column(db.Boolean, default=True, nullable=False)
    email_notifications = db.Column(db.Boolean, default=True, nullable=False)
    
    can_borrow = db.Column(db.Boolean, default=True, nullable=False)
    
    # Guest Account Fields
    is_guest = db.Column(db.Boolean, default=False, nullable=False)  # Kennzeichnet Gast-Accounts
    guest_expires_at = db.Column(db.DateTime, nullable=True)  # Ablaufzeit für Gast-Accounts
    guest_username = db.Column(db.String(100), nullable=True)  # Gast-Benutzername (Login: {username}@{guest_email_domain})

    # Invite Account Lifecycle (optional max active date from TeamInviteCode)
    account_active_until = db.Column(db.Date, nullable=True)  # Letztes Datum (inkl.), an dem der Account aktiv bleiben darf
    auto_deactivated_at = db.Column(db.DateTime, nullable=True)  # Zeitpunkt (UTC) der automatischen Deaktivierung nach Ablauf
    
    # Module Access Control
    has_full_access = db.Column(db.Boolean, default=False, nullable=False)  # Vollzugriff auf alle Module
    files_folder_restricted = db.Column(db.Boolean, default=False, nullable=False)  # Nur ausgewählte Ordner statt ganzes Dateien-Modul

    # Content space access (Public / Team / Private sections)
    can_access_public = db.Column(db.Boolean, default=True, nullable=False)
    can_access_team = db.Column(db.Boolean, default=True, nullable=False)
    can_access_private = db.Column(db.Boolean, default=True, nullable=False)
    
    # Password change requirement
    must_change_password = db.Column(db.Boolean, default=False, nullable=False)  # Muss Passwort beim ersten Login ändern
    
    # Two-Factor Authentication (2FA)
    totp_secret = db.Column(db.String(255), nullable=True)  # Verschlüsseltes TOTP-Secret
    totp_enabled = db.Column(db.Boolean, default=False, nullable=False)
    # SHA-256-Hex des Klartext-Recovery-Codes (früher 6-stellig Klartext)
    totp_recovery_code = db.Column(db.String(128), nullable=True)
    totp_recovery_code_expires = db.Column(db.DateTime, nullable=True)
    totp_last_used_step = db.Column(db.Integer, nullable=True)

    # DGUV FES: monatliche E-Mail-OTP-Bestätigung (rollierend 30 Tage)
    dguv_signature_confirmed_until = db.Column(db.DateTime, nullable=True)

    # Google Login / Registrierung / Verknüpfung
    google_sub = db.Column(db.String(64), unique=True, nullable=True, index=True)
    google_email = db.Column(db.String(120), nullable=True)
    google_linked_at = db.Column(db.DateTime, nullable=True)
    
    # Password Policy
    password_changed_at = db.Column(db.DateTime, nullable=True)  # Wann wurde das Passwort zuletzt geändert
    
    # Rate Limiting für Login-Versuche
    failed_login_attempts = db.Column(db.Integer, default=0, nullable=False)
    failed_login_until = db.Column(db.DateTime, nullable=True)  # Sperrung bis zu diesem Zeitpunkt
    
    # Dashboard Configuration
    dashboard_config = db.Column(db.Text, nullable=True)
    
    show_update_notifications = db.Column(db.Boolean, default=True, nullable=False)

    # What's New: zuletzt gesehene Versionsnummer (bei Release WHATS_NEW_VERSION bumpen → erneut anzeigen)
    whats_new_seen_version = db.Column(db.String(32), nullable=True)
    # What's New: automatisches Anzeigen beim Dashboard-Start komplett deaktivieren
    disable_whats_new_screen = db.Column(db.Boolean, default=False, nullable=False)

    # Portal-Onboarding: 3-Schritte-Tour nach erstem Login
    portal_onboarding_completed = db.Column(db.Boolean, default=False, nullable=False)
    
    chat_memberships = db.relationship('ChatMember', back_populates='user', cascade='all, delete-orphan')
    sent_messages = db.relationship('ChatMessage', back_populates='sender', cascade='all, delete-orphan')
    uploaded_files = db.relationship('File', foreign_keys='File.uploaded_by', back_populates='uploader', cascade='all, delete-orphan')
    created_events = db.relationship('CalendarEvent', back_populates='creator', cascade='all, delete-orphan')
    event_participations = db.relationship('EventParticipant', back_populates='user', cascade='all, delete-orphan')
    email_permissions = db.relationship('EmailPermission', back_populates='user', uselist=False, cascade='all, delete-orphan')
    team_memberships = db.relationship('TeamMember', back_populates='user', cascade='all, delete-orphan')
    led_teams = db.relationship('Team', foreign_keys='Team.leader_id', back_populates='leader')
    
    def set_password(self, password):
        """Hash and set the user's password."""
        self.password_hash = ph.hash(password)
    
    def check_password(self, password):
        """Verify the user's password."""
        try:
            ph.verify(self.password_hash, password)
        except Exception:
            return False
        if ph.check_needs_rehash(self.password_hash):
            try:
                self.password_hash = ph.hash(password)
                db.session.commit()
            except Exception:
                db.session.rollback()
        return True
    
    @property
    def full_name(self):
        """Return user's full name."""
        return f"{self.first_name} {self.last_name}"

    @property
    def accent_highlight_color(self):
        """Solid color for UI highlights (links, checkboxes).

        When a gradient accent is set, use the first color stop so highlights
        match the accent style instead of a leftover solid blue.
        """
        import re
        if self.accent_gradient:
            matches = re.findall(r'#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})\b', self.accent_gradient)
            if matches:
                raw = matches[0]
                if len(raw) == 3:
                    raw = ''.join(ch * 2 for ch in raw)
                return f'#{raw.lower()}'
        return (self.accent_color or '#0d6efd').lower()
    
    @property
    def accent_style(self):
        """Return the user's accent color or gradient for CSS."""
        if self.accent_gradient:
            return self.accent_gradient
        # For solid colors, create a gradient with the same start and end color
        # This ensures background-clip: text works properly
        return f"linear-gradient(45deg, {self.accent_color}, {self.accent_color})"
    
    def ensure_email_permissions(self):
        """Stellt sicher, dass der Benutzer E-Mail-Berechtigungen hat."""
        from app.models.email import EmailPermission
        
        existing_perm = EmailPermission.query.filter_by(user_id=self.id).first()
        if existing_perm:
            return existing_perm
        
        email_perm = EmailPermission(
            user_id=self.id,
            can_read=True,
            can_send=True
        )
        db.session.add(email_perm)
        db.session.commit()
        return email_perm
    
    def get_dashboard_config(self):
        """Gibt die Dashboard-Konfiguration zurück (inkl. widgets[]-Migration)."""
        raw = None
        if self.dashboard_config:
            try:
                raw = json.loads(self.dashboard_config)
            except Exception:
                raw = None
        needs_persist = (
            not isinstance(raw, dict)
            or not isinstance(raw.get('widgets'), list)
        )
        normalized = self.normalize_dashboard_config(raw)
        if needs_persist:
            # Altes Schema einmalig speichern, damit Widget-IDs stabil bleiben
            self.dashboard_config = json.dumps(normalized)
            try:
                db.session.commit()
            except Exception:
                db.session.rollback()
        return normalized

    @staticmethod
    def _new_widget_instance_id():
        import uuid
        return uuid.uuid4().hex[:10]

    @classmethod
    def normalize_dashboard_config(cls, config):
        """Stellt widgets[] bereit; migriert alte enabled_widgets-Listen."""
        if not isinstance(config, dict):
            config = {}

        quick_access = config.get('quick_access_links')
        if not isinstance(quick_access, list):
            quick_access = ['files', 'credentials', 'manuals']

        mobile_nav = config.get('mobile_nav_slots')
        if not isinstance(mobile_nav, dict):
            mobile_nav = {'left': 'chat', 'right': 'calendar'}

        favorites = config.get('desktop_nav_favorites')
        if not isinstance(favorites, list):
            favorites = []
        seen_favs = set()
        desktop_nav_favorites = []
        for raw in favorites:
            if not isinstance(raw, str):
                continue
            key = raw.strip()
            if not key or key in seen_favs:
                continue
            seen_favs.add(key)
            desktop_nav_favorites.append(key)

        module_order_raw = config.get('dashboard_module_order')
        dashboard_module_order = []
        if isinstance(module_order_raw, list):
            seen_mods = set()
            for raw in module_order_raw:
                if not isinstance(raw, str):
                    continue
                key = raw.strip()
                if not key or key == 'dashboard' or key in seen_mods:
                    continue
                seen_mods.add(key)
                dashboard_module_order.append(key)

        widgets = config.get('widgets')
        if not isinstance(widgets, list):
            widgets = None

        if widgets is None:
            enabled = config.get('enabled_widgets')
            if not isinstance(enabled, list):
                enabled = ['todos', 'nachrichten', 'emails', 'passwoerter']
            widgets = []
            for wtype in enabled:
                if not wtype:
                    continue
                widgets.append({
                    'id': cls._new_widget_instance_id(),
                    'type': str(wtype),
                })

        def _int_list(value, limit=None):
            if not isinstance(value, list):
                return []
            out = []
            for c in value:
                if isinstance(c, int) or (isinstance(c, str) and c.isdigit()):
                    out.append(int(c))
                if limit is not None and len(out) >= limit:
                    break
            return out

        normalized = []
        for item in widgets:
            if not isinstance(item, dict):
                continue
            wtype = item.get('type')
            if not wtype:
                continue
            wid = item.get('id') or cls._new_widget_instance_id()
            entry = {'id': str(wid), 'type': str(wtype)}

            # Layout size: w = columns (1-4), h = rows (1-6, 5.5rem grid)
            try:
                entry['w'] = max(1, min(4, int(item.get('w', 1) or 1)))
            except (TypeError, ValueError):
                entry['w'] = 1
            try:
                h_raw = int(item.get('h', 1) or 1)
                grid_v = int(item.get('grid_v') or 1)
                if grid_v < 2:
                    h_raw = h_raw * 2
                entry['h'] = max(1, min(6, h_raw))
            except (TypeError, ValueError):
                entry['h'] = 1
            entry['grid_v'] = 2
            for pos_key in ('x', 'y'):
                try:
                    pos_val = item.get(pos_key)
                    if pos_val is not None:
                        entry[pos_key] = max(1, int(pos_val))
                except (TypeError, ValueError):
                    pass

            # Mobile layout size: mobile_w = columns (1-2), mobile_h = rows (1-6, 5.5rem grid)
            try:
                mw_raw = item.get('mobile_w')
                entry['mobile_w'] = max(1, min(2, int(mw_raw))) if mw_raw is not None else 2
            except (TypeError, ValueError):
                entry['mobile_w'] = 2
            try:
                mh_raw = item.get('mobile_h')
                if mh_raw is not None:
                    entry['mobile_h'] = max(1, min(6, int(mh_raw)))
                else:
                    entry['mobile_h'] = max(2, min(6, entry['h']))
            except (TypeError, ValueError):
                entry['mobile_h'] = max(2, min(6, entry['h']))
            for mpos_key, mmax in (('mobile_x', 2), ('mobile_y', None)):
                try:
                    mpos_val = item.get(mpos_key)
                    if mpos_val is not None:
                        val = max(1, int(mpos_val))
                        entry[mpos_key] = min(mmax, val) if mmax else val
                except (TypeError, ValueError):
                    pass

            if wtype == 'termine':
                entry['calendar_ids'] = _int_list(item.get('calendar_ids') or [])
            elif wtype == 'kontakte':
                entry['contact_ids'] = _int_list(item.get('contact_ids') or [], limit=5)
            elif wtype == 'emails':
                mid = item.get('mailbox_id', None)
                if mid is None or mid == '' or mid == 'null':
                    entry['mailbox_id'] = None
                elif isinstance(mid, int) or (isinstance(mid, str) and mid.isdigit()):
                    entry['mailbox_id'] = int(mid)
                else:
                    entry['mailbox_id'] = None
            elif wtype == 'passwoerter':
                entry['credential_ids'] = _int_list(item.get('credential_ids') or [], limit=5)
            elif wtype == 'kanban_aenderungen':
                entry['board_ids'] = _int_list(item.get('board_ids') or [])
            normalized.append(entry)

        return {
            'widgets': normalized,
            'enabled_widgets': [w['type'] for w in normalized],
            'quick_access_links': quick_access,
            'mobile_nav_slots': mobile_nav,
            'desktop_nav_favorites': desktop_nav_favorites,
            'dashboard_module_order': dashboard_module_order,
        }

    def set_dashboard_config(self, config):
        """Setzt die Dashboard-Konfiguration (normalisiert)."""
        normalized = self.normalize_dashboard_config(config)
        self.dashboard_config = json.dumps(normalized)
        db.session.commit()
    
    def is_online(self, threshold_minutes=5):
        """Prüft ob der Benutzer online ist (aktiv in den letzten X Minuten)."""
        if not self.last_seen:
            return False
        
        from datetime import timedelta
        threshold = datetime.utcnow() - timedelta(minutes=threshold_minutes)
        return self.last_seen >= threshold
    
    def update_last_seen(self):
        """Aktualisiert den last_seen Timestamp."""
        self.last_seen = datetime.utcnow()
        db.session.commit()
    
    def __repr__(self):
        return f'<User {self.email}>'



