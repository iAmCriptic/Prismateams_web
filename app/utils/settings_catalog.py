"""Searchable catalog of settings pages for the settings sidebar search."""

from __future__ import annotations

from flask import url_for
from flask_login import AnonymousUserMixin

from app.utils.admin_cards import has_admin_card_access, has_any_admin_card_access
from app.utils.common import is_module_enabled
from app.utils.i18n import translate
from app.utils.multi_mailboxes import is_email_multi_enabled, user_is_team_leader


def _entry(title: str, endpoint: str, role: str, keywords: str = '', anchor: str = '', **url_kwargs):
    return {
        'title': title,
        'url': url_for(endpoint, **url_kwargs) + (f'#{anchor}' if anchor else ''),
        'role': role,
        'keywords': keywords.lower(),
    }


def build_settings_catalog(user) -> list[dict]:
    if not user or isinstance(user, AnonymousUserMixin) or not user.is_authenticated:
        return []

    catalog: list[dict] = []

    catalog.append(_entry(
        translate('settings.sidebar.start'),
        'settings.index',
        'user',
        'start übersicht home dashboard',
    ))
    catalog.append(_entry(
        translate('settings.index.cards.profile.title'),
        'settings.profile',
        'user',
        'profil name email telefon bild avatar',
    ))
    catalog.append(_entry(
        translate('settings.profile.delete.heading'),
        'settings.profile',
        'user',
        'konto löschen delete account dsgvo erasure',
        anchor='profile-delete',
    ))
    catalog.append(_entry(
        translate('settings.index.cards.appearance.title'),
        'settings.appearance',
        'user',
        'darstellung theme dark mode sprache akzentfarbe layout',
    ))
    catalog.append(_entry(
        translate('settings.appearance.section_language'),
        'settings.appearance',
        'user',
        'sprache language',
        anchor='appearance-language',
    ))
    catalog.append(_entry(
        translate('settings.appearance.section_theme'),
        'settings.appearance',
        'user',
        'dark mode oled theme',
        anchor='appearance-theme',
    ))
    catalog.append(_entry(
        translate('settings.appearance.section_color'),
        'settings.appearance',
        'user',
        'akzentfarbe gradient farbe accent',
        anchor='appearance-accent',
    ))
    catalog.append(_entry(
        translate('settings.appearance.section_layout'),
        'settings.appearance',
        'user',
        'layout mobile desktop',
        anchor='appearance-layout',
    ))
    catalog.append(_entry(
        translate('settings.index.cards.notifications.title'),
        'settings.notifications',
        'user',
        'benachrichtigungen push chat email kalender',
    ))
    catalog.append(_entry(
        translate('settings.index.cards.security.title'),
        'settings.security',
        'user',
        'sicherheit passwort 2fa zwei faktor geräte session google login',
    ))
    catalog.append(_entry(
        translate('settings.index.cards.privacy.title'),
        'settings.privacy',
        'user',
        'datenschutz privacy export daten download dsgvo gdpr portabilität auskunft',
    ))
    catalog.append(_entry(
        translate('settings.privacy.export.heading'),
        'settings.privacy',
        'user',
        'datenexport zip json persönliche daten herunterladen',
        anchor='privacy-export',
    ))
    catalog.append(_entry(
        translate('settings.index.cards.about.title'),
        'settings.about',
        'user',
        'über about version prismateams',
    ))

    has_cloud_import = is_module_enabled('module_files')
    has_kanban_import = False
    if is_module_enabled('module_kanban'):
        try:
            from app.utils.kanban_access import allowed_import_board_targets
            from app.utils.access_control import has_module_access
            has_kanban_import = bool(has_module_access(user, 'module_kanban') and allowed_import_board_targets(user))
        except Exception:
            has_kanban_import = False

    if has_cloud_import or has_kanban_import:
        catalog.append(_entry(
            translate('settings.imports.nav'),
            'settings.imports',
            'user',
            'importe import cloud nextcloud google drive umzug sync dateien transfer kanban board json csv zip trello',
        ))

    if is_module_enabled('module_email') and is_email_multi_enabled():
        catalog.append(_entry(
            translate('settings.index.cards.my_mailboxes.title'),
            'settings.my_mailboxes',
            'user',
            'postfach mailbox email privat',
        ))

    is_leader = user_is_team_leader(user)
    if is_leader and not has_admin_card_access(user, 'admin_teams'):
        catalog.append(_entry(
            translate('settings.admin.cards.teams.title'),
            'settings.admin_teams',
            'leader',
            'teams mitglieder teamleitung module teameinstellungen aktivieren deaktivieren',
        ))

    if not has_any_admin_card_access(user):
        return catalog

    if has_admin_card_access(user, 'admin_users'):
        catalog.append(_entry(
            translate('settings.admin.cards.user_management.title'),
            'settings.admin_users',
            'admin',
            'benutzer nutzer user rollen gast admin',
        ))
    if has_admin_card_access(user, 'admin_teams'):
        catalog.append(_entry(
            translate('settings.admin.cards.teams.title'),
            'settings.admin_teams',
            'admin',
            'teams mitglieder teamleitung module teameinstellungen aktivieren deaktivieren',
        ))
    if has_admin_card_access(user, 'admin_whitelist'):
        catalog.append(_entry(
            translate('settings.admin.cards.whitelist.title'),
            'settings.admin_whitelist',
            'admin',
            'whitelist freigabe email domain',
        ))
    if has_admin_card_access(user, 'admin_system'):
        catalog.append(_entry(
            translate('settings.admin.cards.system_settings.title'),
            'settings.admin_system',
            'admin',
            'system portal logo name zeitzone suche indexing',
        ))
    if has_admin_card_access(user, 'admin_legal'):
        catalog.append(_entry(
            translate('settings.admin.cards.legal.title'),
            'settings.admin_legal',
            'admin',
            'rechtliches datenschutz impressum nutzungsbedingungen terms privacy',
        ))
    if has_admin_card_access(user, 'admin_modules'):
        catalog.append(_entry(
            translate('settings.admin.cards.modules.title'),
            'settings.admin_modules',
            'admin',
            'module aktivieren deaktivieren private team public sichtbarkeit',
        ))
    if has_admin_card_access(user, 'admin_integrations'):
        catalog.append(_entry(
            translate('settings.integrations.heading'),
            'settings.admin_integrations',
            'admin',
            'verknüpfungen integration google microsoft oauth spotify deezer youtube',
        ))
        catalog.append(_entry(
            'Spotify',
            'settings.admin_integrations',
            'admin',
            'spotify musik oauth client connect',
            anchor='spotify',
        ))
        catalog.append(_entry(
            'Deezer',
            'settings.admin_integrations',
            'admin',
            'deezer musik app id',
            anchor='deezer',
        ))
        catalog.append(_entry(
            'YouTube',
            'settings.admin_integrations',
            'admin',
            'youtube musik google oauth',
            anchor='youtube',
        ))
        catalog.append(_entry(
            'Nextcloud',
            'settings.admin_integrations',
            'admin',
            'nextcloud webdav cloud dateien speicher portalweit',
            anchor='integrations-nextcloud',
        ))
    if has_admin_card_access(user, 'admin_backup'):
        catalog.append(_entry(
            translate('settings.admin.cards.backup.title'),
            'settings.admin_backup',
            'admin',
            'backup import export sicherung',
        ))
    if has_admin_card_access(user, 'admin_updates'):
        catalog.append(_entry(
            translate('settings.admin.cards.updates.title'),
            'settings.admin_updates',
            'admin',
            'updates portal update docker container neustart aktualisieren',
        ))
    if has_admin_card_access(user, 'admin_registration'):
        catalog.append(_entry(
            translate('settings.admin.cards.registration_options.title'),
            'settings.admin_registration',
            'admin',
            'registrierung bot schutz captcha recaptcha turnstile',
        ))

    if is_module_enabled('module_booking') and has_admin_card_access(user, 'admin_booking'):
        catalog.append(_entry(
            translate('booking.admin.cards.booking_forms.title'),
            'settings.booking_forms',
            'admin',
            'booking buchung formulare',
        ))
    if is_module_enabled('module_music') and has_admin_card_access(user, 'admin_music'):
        catalog.append(_entry(
            translate('booking.admin.cards.music_module.title'),
            'settings.admin_music',
            'admin',
            'musik provider musicbrainz reihenfolge',
        ))
    if is_module_enabled('module_email') and has_admin_card_access(user, 'admin_email'):
        catalog.append(_entry(
            translate('settings.sidebar.email_module'),
            'settings.admin_email_module',
            'admin',
            'email postfach footer smtp',
        ))
    if is_module_enabled('module_inventory') and has_admin_card_access(user, 'admin_inventory'):
        catalog.append(_entry(
            translate('settings.sidebar.inventory'),
            'settings.admin_inventory_settings',
            'admin',
            'inventar lager qr ownership',
        ))
    if is_module_enabled('module_calendar') and has_admin_card_access(user, 'admin_calendar'):
        catalog.append(_entry(
            translate('settings.admin.cards.calendar_settings.title'),
            'settings.admin_calendar_settings',
            'admin',
            'kalender export import ical',
        ))
    if is_module_enabled('module_events') and has_admin_card_access(user, 'admin_events'):
        catalog.append(_entry(
            'Veranstaltungen',
            'settings.admin_events_settings',
            'admin',
            'veranstaltungen events felder einstellungen',
        ))
    if is_module_enabled('module_helpers') and has_admin_card_access(user, 'admin_helpers'):
        catalog.append(_entry(
            translate('helpers.heading'),
            'settings.admin_helpers_settings',
            'admin',
            'helferverwaltung helfer schichten bereiche marken einstellungen',
        ))
    if is_module_enabled('module_canvas') and has_admin_card_access(user, 'admin_canvas'):
        catalog.append(_entry(
            translate('settings.admin.cards.canvas.title'),
            'settings.admin_canvas_settings',
            'admin',
            'canvas hycanvas benutzer registrierung speicher kontingent sperren',
        ))
    if is_module_enabled('module_files') and has_admin_card_access(user, 'admin_files'):
        catalog.append(_entry(
            translate('settings.admin.cards.file_settings.title'),
            'settings.admin_file_settings',
            'admin',
            'dateien speicher sharing dropbox onlyoffice eurooffice euro-office format',
        ))

    return catalog
