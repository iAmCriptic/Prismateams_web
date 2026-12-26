from datetime import datetime
from app import db


class Calendar(db.Model):
    """Kalender-Container: personal, public, events, imported oder team."""
    __tablename__ = 'calendars'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    calendar_type = db.Column(db.String(20), nullable=False, index=True)  # personal | public | events | imported | team
    owner_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, index=True)
    team_id = db.Column(db.Integer, db.ForeignKey('teams.id', ondelete='SET NULL'), nullable=True, index=True)
    sync_source_id = db.Column(db.Integer, db.ForeignKey('calendar_sync_sources.id'), nullable=True, unique=True)
    color = db.Column(db.String(7), nullable=False, default='#0d6efd')
    is_default = db.Column(db.Boolean, default=False, nullable=False)
    hidden_from_others = db.Column(db.Boolean, default=False, nullable=False)
    storage_backend = db.Column(db.String(20), nullable=False, default='local', index=True)
    remote_url = db.Column(db.String(1024), nullable=True, index=True)
    remote_ctag = db.Column(db.String(255), nullable=True)
    remote_read_only = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    owner = db.relationship('User', foreign_keys=[owner_id], backref=db.backref('owned_calendars', lazy='dynamic'))
    team = db.relationship('Team', foreign_keys=[team_id], backref=db.backref('calendars', lazy='dynamic'))
    sync_source = db.relationship(
        'CalendarSyncSource',
        back_populates='calendar',
        foreign_keys=[sync_source_id],
        uselist=False,
    )
    events = db.relationship(
        'CalendarEvent',
        back_populates='calendar',
        lazy='dynamic',
        foreign_keys='CalendarEvent.calendar_id',
    )

    def __repr__(self):
        return f'<Calendar {self.id} {self.calendar_type} {self.name}>'


class CalendarEvent(db.Model):
    __tablename__ = 'calendar_events'
    
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=True)
    start_time = db.Column(db.DateTime, nullable=False, index=True)
    end_time = db.Column(db.DateTime, nullable=False, index=True)
    location = db.Column(db.String(255), nullable=True)
    event_color = db.Column(db.String(7), nullable=False, default='#0d6efd')
    
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    calendar_id = db.Column(db.Integer, db.ForeignKey('calendars.id'), nullable=True, index=True)
    
    # Wiederkehrende Termine
    recurrence_type = db.Column(db.String(20), default='none', nullable=False, index=True)  # 'none', 'daily', 'weekly', 'monthly', 'yearly'
    recurrence_end_date = db.Column(db.DateTime, nullable=True)
    recurrence_interval = db.Column(db.Integer, default=1, nullable=False)  # z.B. alle 2 Wochen
    recurrence_days = db.Column(db.String(50), nullable=True)  # Wochentage für wöchentliche Wiederholung (z.B. "1,3,5" für Mo,Mi,Fr)
    parent_event_id = db.Column(db.Integer, db.ForeignKey('calendar_events.id'), nullable=True, index=True)
    is_recurring_instance = db.Column(db.Boolean, default=False, nullable=False, index=True)
    recurrence_sequence = db.Column(db.Integer, nullable=True)  # Sequenznummer für Instanzen
    
    # Öffentliche iCal-Feeds
    public_ical_token = db.Column(db.String(64), unique=True, nullable=True)
    is_public = db.Column(db.Boolean, default=False, nullable=False)
    
    # Buchungsmodul-Integration
    booking_request_id = db.Column(db.Integer, db.ForeignKey('booking_requests.id'), nullable=True, index=True)

    # Inbound-Sync (externe Kalender-URLs / Nextcloud CalDAV)
    sync_source_id = db.Column(db.Integer, db.ForeignKey('calendar_sync_sources.id'), nullable=True, index=True)
    ical_uid = db.Column(db.String(255), nullable=True, index=True)
    remote_href = db.Column(db.String(1024), nullable=True, index=True)
    remote_etag = db.Column(db.String(255), nullable=True)
    remote_attendees_json = db.Column(db.Text, nullable=True)
    
    # Relationships
    creator = db.relationship('User', back_populates='created_events')
    participants = db.relationship('EventParticipant', back_populates='event', cascade='all, delete-orphan')
    parent_event = db.relationship('CalendarEvent', remote_side=[id], backref='recurring_instances')
    sync_source = db.relationship('CalendarSyncSource', back_populates='events', foreign_keys=[sync_source_id])
    calendar = db.relationship('Calendar', back_populates='events', foreign_keys=[calendar_id])

    __table_args__ = (
        db.UniqueConstraint('sync_source_id', 'ical_uid', name='unique_sync_source_ical_uid'),
        db.Index('ix_calendar_events_cal_start_end', 'calendar_id', 'start_time', 'end_time'),
    )
    
    def __repr__(self):
        return f'<CalendarEvent {self.title}>'
    
    @property
    def is_master_event(self):
        """Prüft ob dies ein Master-Event für wiederkehrende Termine ist."""
        return self.recurrence_type != 'none' and not self.is_recurring_instance


class EventParticipant(db.Model):
    __tablename__ = 'event_participants'
    
    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(db.Integer, db.ForeignKey('calendar_events.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    status = db.Column(db.String(20), default='pending', nullable=False)  # pending, accepted, declined, removed
    responded_at = db.Column(db.DateTime, nullable=True)
    
    # Relationships
    event = db.relationship('CalendarEvent', back_populates='participants')
    user = db.relationship('User', back_populates='event_participations')
    
    __table_args__ = (
        db.UniqueConstraint('event_id', 'user_id', name='unique_event_participant'),
    )
    
    def __repr__(self):
        return f'<EventParticipant event={self.event_id} user={self.user_id} status={self.status}>'


class PublicCalendarFeed(db.Model):
    __tablename__ = 'public_calendar_feeds'
    
    id = db.Column(db.Integer, primary_key=True)
    token = db.Column(db.String(64), unique=True, nullable=False, index=True)
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    name = db.Column(db.String(200), nullable=True)
    include_all_events = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    last_synced = db.Column(db.DateTime, nullable=True)
    
    # Relationships
    creator = db.relationship('User')
    
    def __repr__(self):
        return f'<PublicCalendarFeed {self.name or self.token}>'


class CalendarSyncSource(db.Model):
    """Externer iCal-Feed, der periodisch synchronisiert wird."""
    __tablename__ = 'calendar_sync_sources'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    url = db.Column(db.String(1000), nullable=False)
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    last_synced_at = db.Column(db.DateTime, nullable=True)
    last_error = db.Column(db.Text, nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False)

    creator = db.relationship('User')
    events = db.relationship(
        'CalendarEvent',
        back_populates='sync_source',
        cascade='all, delete-orphan',
        foreign_keys='CalendarEvent.sync_source_id'
    )
    calendar = db.relationship(
        'Calendar',
        back_populates='sync_source',
        uselist=False,
        foreign_keys='Calendar.sync_source_id',
    )

    def __repr__(self):
        return f'<CalendarSyncSource {self.name}>'
