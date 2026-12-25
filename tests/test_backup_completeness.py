"""Round-trip tests for complete backup export & import across all modules, settings, and files."""

from __future__ import annotations

import json
import os
from datetime import date, datetime, time

from app import db
from app.models import (
    ApiToken,
    AppPassword,
    BookingPersonalEntry,
    BookingPersonalEvent,
    BookingPersonalField,
    BookingPersonalFile,
    BookingPersonalTemplate,
    Chat,
    Checkout,
    CheckoutItem,
    Comment,
    Credential,
    CredentialFavorite,
    CredentialFolder,
    DutyExternalPerson,
    DutyPersonConfig,
    DutyPersonVacationYear,
    DutyTeamVacationYear,
    DutyRoster,
    DutyRosterColumn,
    DutyRosterDay,
    DutyRosterEntry,
    DutyRosterPlanner,
    DutyTimeEntry,
    EmailFolder,
    EmailMessage,
    KanbanActivity,
    KanbanActivityRead,
    KanbanAttachment,
    KanbanBoard,
    KanbanBoardMember,
    KanbanBoardTemplate,
    KanbanBoardView,
    KanbanCard,
    KanbanCardAssignee,
    KanbanCardFieldEnabled,
    KanbanCardFieldValue,
    KanbanCardLabel,
    KanbanCardVote,
    KanbanChecklist,
    KanbanChecklistItem,
    KanbanCustomField,
    KanbanCustomFieldCategory,
    KanbanLabel,
    KanbanList,
    Mailbox,
    MailboxAutoReply,
    MailboxMembership,
    Manual,
    ManualFolder,
    Meeting,
    MeetingInvite,
    Product,
    ProductLot,
    ProductStatusHistory,
    Protocol,
    ProtocolAgendaItem,
    PublicShare,
    StockMovement,
    Survey,
    SurveyAnswer,
    SurveyLogicRule,
    SurveyPage,
    SurveyQuestion,
    SurveyResponse,
    SystemSettings,
    Team,
    TeamInviteCode,
    TeamMember,
    TeamModuleSetting,
    User,
    WhitelistEntry,
)
from app.models.inventory import LengthColorMapping
from app.utils.backup import CATEGORY_DEFINITIONS, SUPPORTED_CATEGORIES, export_backup, import_backup


def test_backup_categories_and_translations_in_sync():
    def_keys = {c['key'] for c in CATEGORY_DEFINITIONS}
    assert def_keys == set(SUPPORTED_CATEGORIES.keys())
    for required in ('teams', 'kanban', 'surveys', 'protocols', 'meetings', 'duty_roster', 'booking_personal', 'canvas', 'todos', 'helpers', 'keys'):
        assert required in def_keys

    for lang in ('de', 'en'):
        with open(f'app/translations/{lang}.json', encoding='utf-8') as f:
            tr = json.load(f)['settings']['admin']['backup']
        for key in def_keys:
            assert key in tr['categories'], f"{key} missing in {lang}.json categories"
            assert key in tr['helps'], f"{key} missing in {lang}.json helps"


def test_full_backup_roundtrip_all_modules_and_kanban(app, tmp_path):
    with app.app_context():
        upload_dir = str(tmp_path / 'uploads')
        app.config['UPLOAD_FOLDER'] = upload_dir
        os.makedirs(upload_dir, exist_ok=True)

        # 1. Users & Settings
        admin = User(
            email='admin@example.com',
            first_name='Admin',
            last_name='User',
            is_active=True,
            is_admin=True,
            is_email_confirmed=True,
            totp_enabled=True,
            totp_secret='JBSWY3DPEHPK3PXP',
            can_access_public=True,
            can_access_team=True,
            can_access_private=False,
            dashboard_config='{"widgets":["kanban"]}',
            portal_onboarding_completed=True,
        )
        admin.set_password('Secret123!')
        db.session.add(admin)
        db.session.flush()

        db.session.add(SystemSettings(key='portal_name', value='PrismaTest', description='Name'))
        db.session.add(WhitelistEntry(entry='@example.com', entry_type='domain', is_active=True))
        db.session.add(ApiToken(user_id=admin.id, token='tok_hash_123', token_prefix='tok_hash', name='CI'))
        db.session.add(AppPassword(user_id=admin.id, username='admin_dav', name='DAV', password_hash='hash_dav'))

        # 2. Teams
        team = Team(name='Technik', description='AV Team', color='#ff5500', leader_id=admin.id)
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=admin.id))
        db.session.add(TeamModuleSetting(team_id=team.id, module_key='kanban', team_section_enabled=True))
        db.session.add(TeamInviteCode(code='TECH2026', team_id=team.id, created_by_id=admin.id, role='team_only'))

        # 3. Chat with avatar in uploads/chat/avatars/
        chat_av_dir = os.path.join(upload_dir, 'chat', 'avatars')
        os.makedirs(chat_av_dir, exist_ok=True)
        with open(os.path.join(chat_av_dir, 'group.png'), 'wb') as f:
            f.write(b'PNGDATA')
        chat = Chat(name='Technik-Chat', is_main_chat=False, team_id=team.id, created_by=admin.id, group_avatar='group.png')
        db.session.add(chat)
        db.session.flush()

        # 4. Credentials & Manuals with folders & team
        cf = CredentialFolder(name='Server', color='#123456', visibility='team', team_id=team.id, created_by=admin.id)
        db.session.add(cf)
        db.session.flush()
        cred = Credential(
            website_url='https://example.org',
            website_name='Example',
            username='root',
            visibility='team',
            team_id=team.id,
            folder_id=cf.id,
            created_by=admin.id,
        )
        from app.blueprints.credentials import get_encryption_key
        cred.set_password('pa$$word', get_encryption_key())
        db.session.add(cred)
        db.session.flush()
        db.session.add(CredentialFavorite(user_id=admin.id, credential_id=cred.id))

        mf = ManualFolder(name='Audio', color='#654321', visibility='team', team_id=team.id, created_by=admin.id)
        db.session.add(mf)
        db.session.flush()
        manuals_dir = os.path.join(upload_dir, 'manuals')
        os.makedirs(manuals_dir, exist_ok=True)
        manual_pdf = os.path.join(manuals_dir, 'mixer.pdf')
        with open(manual_pdf, 'wb') as f:
            f.write(b'%PDF-1.4\nTEST')
        manual = Manual(title='Mixer Guide', filename='mixer.pdf', file_path=manual_pdf, file_size=13, visibility='team', team_id=team.id, folder_id=mf.id, uploaded_by=admin.id)
        db.session.add(manual)

        # 5. Email Mailbox & Message
        mb = Mailbox(name='info@example.com', display_name='Info', mailbox_type='shared', team_id=team.id)
        db.session.add(mb)
        db.session.flush()
        db.session.add(MailboxMembership(mailbox_id=mb.id, user_id=admin.id, can_read=True, can_send=True))
        db.session.add(MailboxAutoReply(mailbox_key='info', mailbox_id=mb.id, enabled=True, subject='OOO', body_html='<p>Away</p>'))
        db.session.add(EmailFolder(name='INBOX', display_name='Posteingang', folder_type='inbox', mailbox_id=mb.id))
        db.session.add(EmailMessage(
            message_id='<m1@example.com>',
            subject='Hallo',
            sender='a@example.com',
            recipients='info@example.com',
            mailbox_id=mb.id,
            color_dot='blue',
            is_flagged=True,
        ))

        # 6. Kanban (all 19 models + files + PublicShare + Comment)
        kb_dir = os.path.join(upload_dir, 'kanban', 'boards')
        os.makedirs(kb_dir, exist_ok=True)
        cover_file = os.path.join(kb_dir, 'cover.png')
        with open(cover_file, 'wb') as f:
            f.write(b'COVERPNG')
        att_file = os.path.join(upload_dir, 'kanban', 'spec.txt')
        with open(att_file, 'wb') as f:
            f.write(b'KANBAN_ATTACHMENT_BYTES')

        board = KanbanBoard(
            public_id='board_pub_1',
            title='Sprint Board',
            description='Roadmap',
            cover_path=cover_file,
            background='ocean',
            visibility='team',
            team_id=team.id,
            created_by=admin.id,
        )
        db.session.add(board)
        db.session.flush()
        db.session.add(KanbanBoardMember(board_id=board.id, user_id=admin.id, role='owner'))
        lbl = KanbanLabel(board_id=board.id, name='Dringend', color='#dc3545', position=0)
        db.session.add(lbl)
        cf_cat = KanbanCustomFieldCategory(board_id=board.id, name='Meta', position=0)
        db.session.add(cf_cat)
        db.session.flush()
        kcf = KanbanCustomField(board_id=board.id, category_id=cf_cat.id, field_type='text', label='Budget', position=0)
        db.session.add(kcf)
        db.session.flush()
        klst = KanbanList(board_id=board.id, title='To Do', position=0)
        klst.set_default_custom_field_ids([kcf.id])
        db.session.add(klst)
        db.session.flush()
        card = KanbanCard(list_id=klst.id, title='Backup prüfen', description='Alles testen', poll_text='OK?', created_by=admin.id)
        db.session.add(card)
        db.session.flush()
        att = KanbanAttachment(
            card_id=card.id,
            filename='spec.txt',
            original_filename='spec.txt',
            mime_type='text/plain',
            file_size=23,
            storage_path=att_file,
            uploaded_by=admin.id,
        )
        db.session.add(att)
        db.session.flush()
        card.cover_attachment_id = att.id
        db.session.add(KanbanCardLabel(card_id=card.id, label_id=lbl.id))
        db.session.add(KanbanCardAssignee(card_id=card.id, user_id=admin.id))
        db.session.add(KanbanCardFieldEnabled(card_id=card.id, field_id=kcf.id))
        db.session.add(KanbanCardFieldValue(card_id=card.id, field_id=kcf.id, value='500€'))
        db.session.add(KanbanCardVote(card_id=card.id, user_id=admin.id))
        chk = KanbanChecklist(card_id=card.id, title='Checks', position=0)
        db.session.add(chk)
        db.session.flush()
        db.session.add(KanbanChecklistItem(checklist_id=chk.id, text='Kanban OK', done=True, assignee_id=admin.id))
        act = KanbanActivity(board_id=board.id, card_id=card.id, user_id=admin.id, action='create', detail='created')
        db.session.add(act)
        db.session.flush()
        db.session.add(KanbanActivityRead(activity_id=act.id, user_id=admin.id))
        db.session.add(KanbanBoardTemplate(name='Standard', payload_json='{"lists":["To Do"]}', created_by=admin.id, is_global=True))
        db.session.add(KanbanBoardView(board_id=board.id, user_id=admin.id))
        db.session.add(PublicShare(resource_type='kanban_board', resource_id=board.id, mode='view', token='kb_tok_1', enabled=True, created_by=admin.id))
        db.session.add(Comment(content_type='kanban_card', content_id=card.id, content='Sieht gut aus', author_id=admin.id))

        # 7. Surveys, Protocols, Meetings, Duty Roster, Booking Personal, Inventory submodels
        surv = Survey(title='Feedback', created_by=admin.id, visibility='team', team_id=team.id, public_token='surv_tok_1')
        db.session.add(surv)
        db.session.flush()
        sp = SurveyPage(survey_id=surv.id, title='Seite 1', page_order=0)
        db.session.add(sp)
        db.session.flush()
        sq = SurveyQuestion(page_id=sp.id, question_type='short_text', label='Wie wars?', is_required=True)
        db.session.add(sq)
        db.session.flush()
        db.session.add(SurveyLogicRule(survey_id=surv.id, source_question_id=sq.id, operator='is_not_empty', action='show_question', target_question_id=sq.id))
        sresp = SurveyResponse(survey_id=surv.id, public_token='resp_tok_1', status='submitted', user_id=admin.id)
        db.session.add(sresp)
        db.session.flush()
        db.session.add(SurveyAnswer(response_id=sresp.id, question_id=sq.id, value_text='Super'))

        prot = Protocol(title='Wochenmeeting', meeting_date=date(2026, 11, 18), start_time=time(10, 0), team_id=team.id, created_by=admin.id)
        db.session.add(prot)
        db.session.flush()
        db.session.add(ProtocolAgendaItem(protocol_id=prot.id, position=0, title='TOP 1', content_html='<p>Backup</p>'))

        mtg = Meeting(title='Sync', room_id='room-sync-1', guest_join_token='gj-1', created_by=admin.id, chat_id=chat.id)
        db.session.add(mtg)
        db.session.flush()
        db.session.add(MeetingInvite(meeting_id=mtg.id, user_id=admin.id))

        ext_p = DutyExternalPerson(team_id=team.id, name='Gast-Tech')
        db.session.add(ext_p)
        db.session.flush()
        db.session.add(DutyPersonConfig(team_id=team.id, user_id=admin.id, weekly_hours_soll=40.0))
        db.session.add(DutyTeamVacationYear(
            team_id=team.id,
            year=2026,
            carryover_deadline=date(2026, 3, 31),
        ))
        db.session.add(DutyPersonVacationYear(
            team_id=team.id,
            user_id=admin.id,
            year=2026,
            vacation_days_total=30.0,
            vacation_days_carryover=3.5,
            carryover_deadline_override=date(2026, 6, 30),
            vacation_days_used=4.0,
        ))
        db.session.add(DutyRosterPlanner(team_id=team.id, user_id=admin.id))
        roster = DutyRoster(team_id=team.id, year=2026, month=11, is_published=True, created_by_id=admin.id)
        db.session.add(roster)
        db.session.flush()
        rday = DutyRosterDay(roster_id=roster.id, date=date(2026, 11, 18), whats_happening='Show')
        rcol = DutyRosterColumn(roster_id=roster.id, external_person_id=ext_p.id, sort_order=0)
        db.session.add_all([rday, rcol])
        db.session.flush()
        db.session.add(DutyRosterEntry(day_id=rday.id, column_id=rcol.id, start_time=time(9, 0), end_time=time(17, 0), entry_type='shift'))
        db.session.add(DutyTimeEntry(user_id=admin.id, team_id=team.id, date=date(2026, 11, 18), start_time=time(9, 0), end_time=time(17, 0)))

        db.session.add(BookingPersonalTemplate(name='Band Template', fields_schema_json='[]', created_by=admin.id))
        bpe = BookingPersonalEvent(name='Festival 2026', mailbox_id=mb.id, apply_token='bp_apply_1', created_by=admin.id)
        db.session.add(bpe)
        db.session.flush()
        db.session.add(BookingPersonalField(event_id=bpe.id, field_key='gage', label='Gage', field_type='currency'))
        bp_entry = BookingPersonalEntry(event_id=bpe.id, name='The Band', email='band@example.com', form_token='bp_f1', overview_token='bp_o1')
        db.session.add(bp_entry)
        db.session.flush()
        bp_dir = os.path.join(upload_dir, 'booking_personal', str(bpe.id))
        os.makedirs(bp_dir, exist_ok=True)
        bp_file_path = os.path.join(bp_dir, 'rider.pdf')
        with open(bp_file_path, 'wb') as f:
            f.write(b'RIDER_PDF')
        db.session.add(BookingPersonalFile(entry_id=bp_entry.id, field_key='rider', file_path=f'/uploads/booking_personal/{bpe.id}/rider.pdf', file_name='rider.pdf'))

        prod = Product(name='XLR 10m', length='10m', created_by=admin.id)
        db.session.add(prod)
        db.session.flush()
        db.session.add(LengthColorMapping(length_meters=10.0, color_hex='#00ff00'))
        ch = Checkout(checkout_number='CHK-001', event_name='Show', borrower_name='Admin User', start_date=datetime(2026, 11, 18), end_date=datetime(2026, 11, 20), created_by=admin.id)
        db.session.add(ch)
        db.session.flush()
        db.session.add(CheckoutItem(checkout_id=ch.id, product_id=prod.id))
        lot = ProductLot(product_id=prod.id, lot_code='LOT-1', quantity_on_hand=5, created_by=admin.id)
        db.session.add(lot)
        db.session.flush()
        db.session.add(StockMovement(product_id=prod.id, lot_id=lot.id, movement_type='in', quantity_delta=5, quantity_after=5, performed_by=admin.id))
        db.session.add(ProductStatusHistory(product_id=prod.id, old_status='available', new_status='borrowed', changed_by=admin.id))

        db.session.commit()

        # Export ALL
        backup_file = str(tmp_path / 'full_backup.prismateams')
        exp_res = export_backup(['all'], backup_file)
        assert exp_res['success'] is True

        # Wipe database and uploads completely
        import shutil
        shutil.rmtree(upload_dir, ignore_errors=True)
        os.makedirs(upload_dir, exist_ok=True)
        db.session.remove()
        db.drop_all()
        db.create_all()

        # Import ALL
        imp_res = import_backup(backup_file, ['all'])
        assert imp_res['success'] is True, imp_res

        # Verify restored data
        restored_admin = User.query.filter_by(email='admin@example.com').first()
        assert restored_admin is not None
        assert restored_admin.totp_secret == 'JBSWY3DPEHPK3PXP'
        assert restored_admin.can_access_private is False
        assert restored_admin.dashboard_config == '{"widgets":["kanban"]}'
        assert SystemSettings.query.filter_by(key='portal_name').first().value == 'PrismaTest'
        assert ApiToken.query.filter_by(name='CI').first() is not None
        assert AppPassword.query.filter_by(username='admin_dav').first() is not None

        restored_team = Team.query.filter_by(name='Technik').first()
        assert restored_team is not None
        assert TeamMember.query.filter_by(team_id=restored_team.id, user_id=restored_admin.id).first() is not None
        assert TeamModuleSetting.query.filter_by(team_id=restored_team.id, module_key='kanban').first().team_section_enabled is True
        assert TeamInviteCode.query.filter_by(code='TECH2026').first() is not None

        restored_chat = Chat.query.filter_by(name='Technik-Chat').first()
        assert restored_chat is not None and restored_chat.team_id == restored_team.id
        assert restored_chat.group_avatar is not None
        assert os.path.isfile(os.path.join(upload_dir, 'chat', 'avatars', restored_chat.group_avatar))

        restored_cred = Credential.query.filter_by(website_name='Example').first()
        assert restored_cred is not None and restored_cred.team_id == restored_team.id and restored_cred.folder_id is not None
        assert CredentialFavorite.query.filter_by(user_id=restored_admin.id, credential_id=restored_cred.id).first() is not None
        restored_manual = Manual.query.filter_by(title='Mixer Guide').first()
        assert restored_manual is not None and restored_manual.team_id == restored_team.id and restored_manual.folder_id is not None

        restored_mb = Mailbox.query.filter_by(name='info@example.com').first()
        assert restored_mb is not None
        restored_email = EmailMessage.query.filter_by(message_id='<m1@example.com>').first()
        assert restored_email.mailbox_id == restored_mb.id and restored_email.color_dot == 'blue' and restored_email.is_flagged is True

        # Verify Kanban + remapped IDs + binary files
        r_board = KanbanBoard.query.filter_by(public_id='board_pub_1').first()
        assert r_board is not None and r_board.team_id == restored_team.id
        assert r_board.cover_path and os.path.isfile(r_board.cover_path)
        assert KanbanBoardMember.query.filter_by(board_id=r_board.id, user_id=restored_admin.id).first() is not None
        r_list = KanbanList.query.filter_by(board_id=r_board.id, title='To Do').first()
        assert r_list is not None and len(r_list.get_default_custom_field_ids()) == 1
        r_card = KanbanCard.query.filter_by(list_id=r_list.id, title='Backup prüfen').first()
        assert r_card is not None and r_card.cover_attachment_id is not None
        r_att = KanbanAttachment.query.get(r_card.cover_attachment_id)
        assert r_att is not None and r_att.storage_path and os.path.isfile(r_att.storage_path)
        with open(r_att.storage_path, 'rb') as f:
            assert f.read() == b'KANBAN_ATTACHMENT_BYTES'
        assert KanbanCardFieldValue.query.filter_by(card_id=r_card.id).first().value == '500€'
        assert KanbanChecklistItem.query.filter_by(text='Kanban OK').first().done is True
        assert KanbanBoardTemplate.query.filter_by(name='Standard').first() is not None
        assert PublicShare.query.filter_by(resource_type='kanban_board', resource_id=r_board.id).first() is not None
        assert Comment.query.filter_by(content_type='kanban_card', content_id=r_card.id).first().content == 'Sieht gut aus'

        # Verify Surveys, Protocols, Meetings, Duty Roster, Booking Personal, Inventory submodels
        assert SurveyAnswer.query.filter_by(value_text='Super').first() is not None
        assert ProtocolAgendaItem.query.filter_by(title='TOP 1').first() is not None
        assert Meeting.query.filter_by(room_id='room-sync-1').first() is not None
        assert DutyRosterEntry.query.count() == 1
        assert DutyTimeEntry.query.count() == 1
        r_team_vac = DutyTeamVacationYear.query.filter_by(year=2026).first()
        assert r_team_vac is not None
        assert r_team_vac.carryover_deadline == date(2026, 3, 31)
        r_vac_year = DutyPersonVacationYear.query.filter_by(year=2026).first()
        assert r_vac_year is not None
        assert r_vac_year.vacation_days_total == 30.0
        assert r_vac_year.vacation_days_carryover == 3.5
        assert r_vac_year.carryover_deadline_override == date(2026, 6, 30)
        assert r_vac_year.vacation_days_used == 4.0
        r_bp_file = BookingPersonalFile.query.filter_by(file_name='rider.pdf').first()
        assert r_bp_file is not None
        assert os.path.isfile(os.path.join(upload_dir, r_bp_file.file_path.replace('/uploads/', '', 1)))
        assert CheckoutItem.query.count() == 1
        assert StockMovement.query.count() == 1
        assert ProductStatusHistory.query.count() == 1
        assert LengthColorMapping.query.filter_by(length_meters=10.0).first() is not None


def test_backup_upload_allows_large_request_body(app):
    from flask import request

    orig_limit = app.config.get('MAX_CONTENT_LENGTH')
    app.config['MAX_CONTENT_LENGTH'] = 1024
    try:
        with app.test_request_context('/settings/admin/backup', method='POST'):
            assert request.max_content_length == 10 * 1024 * 1024 * 1024
        with app.test_request_context('/setup/import-backup', method='POST'):
            assert request.max_content_length == 10 * 1024 * 1024 * 1024
        with app.test_request_context('/files/upload', method='POST'):
            assert request.max_content_length == 1024
    finally:
        app.config['MAX_CONTENT_LENGTH'] = orig_limit


def test_estimate_backup_sizes_and_admin_backup_ui(app, client):
    from app import db
    from app.models import File, User
    from app.utils.backup import CATEGORY_DEFINITIONS, estimate_backup_sizes

    with app.app_context():
        admin = User(
            email='backup_size_admin@example.com',
            first_name='Backup',
            last_name='Admin',
            is_admin=True,
            is_super_admin=True,
            is_active=True,
            is_email_confirmed=True,
        )
        admin.set_password('Secret123!')
        db.session.add(admin)
        db.session.flush()

        sample_file = File(
            name='demo.bin',
            original_name='demo.bin',
            file_path='/tmp/demo.bin',
            file_size=12000,
            mime_type='application/octet-stream',
            uploaded_by=admin.id,
        )
        db.session.add(sample_file)
        db.session.commit()

        sizes = estimate_backup_sizes()
        expected_keys = {c['key'] for c in CATEGORY_DEFINITIONS}
        assert set(sizes.keys()) == expected_keys
        assert all(isinstance(v, int) and v >= 0 for v in sizes.values())
        assert sizes['files'] >= 16000
        assert sizes['users'] > 0

        client.post('/login', data={
            'email': 'backup_size_admin@example.com',
            'password': 'Secret123!',
        }, follow_redirects=False)

        from flask import url_for
        with app.test_request_context():
            backup_url = url_for('settings.admin_backup')
        resp = client.get(backup_url)
        assert resp.status_code == 200, f"Unexpected status {resp.status_code}, Location={resp.headers.get('Location')}"
        html = resp.get_data(as_text=True)
        assert 'id="backupSizeEstimate"' in html
        assert 'id="backupImportOverlay"' in html
        assert 'data-backup-size="' in html


def test_bot_protection_excluded_from_backup_export_and_import(app, tmp_path):
    from app.utils.bot_protection import SETTING_KEYS as BOT_KEYS

    with app.app_context():
        db.session.add(SystemSettings(key='portal_name', value='KeepMe', description='Portal'))
        db.session.add(SystemSettings(key=BOT_KEYS['provider'], value='turnstile', description='Bot'))
        db.session.add(SystemSettings(key=BOT_KEYS['login_enabled'], value='true', description='Login'))
        db.session.add(SystemSettings(key=BOT_KEYS['turnstile_site_key'], value='site-123', description='Site'))
        db.session.add(SystemSettings(key=BOT_KEYS['turnstile_secret_key'], value='secret-456', description='Secret'))
        db.session.commit()

        backup_file = str(tmp_path / 'settings.prismateams')
        res = export_backup(['settings'], backup_file)
        assert res['success'] is True

        with open(backup_file, encoding='utf-8') as f:
            payload = json.load(f)

        exported_keys = {s['key'] for s in payload['data'].get('settings', [])}
        assert 'portal_name' in exported_keys
        for bot_key in BOT_KEYS.values():
            assert bot_key not in exported_keys

        # Simulate an older backup file that still contains bot-protection settings
        payload['data']['settings'].append({
            'key': BOT_KEYS['provider'],
            'value': 'recaptcha',
            'description': 'Legacy bot protection',
        })
        payload['data']['settings'].append({
            'key': BOT_KEYS['login_enabled'],
            'value': 'true',
            'description': 'Legacy login bot protection',
        })
        payload['data']['settings'].append({
            'key': BOT_KEYS['recaptcha_secret_key'],
            'value': 'legacy-secret',
            'description': 'Legacy secret',
        })
        legacy_file = str(tmp_path / 'legacy_with_bot.prismateams')
        with open(legacy_file, 'w', encoding='utf-8') as f:
            json.dump(payload, f)

        SystemSettings.query.delete()
        db.session.commit()

        imp = import_backup(legacy_file, ['settings'])
        assert imp['success'] is True

        restored_keys = {s.key: s.value for s in SystemSettings.query.all()}
        assert restored_keys.get('portal_name') == 'KeepMe'
        for bot_key in BOT_KEYS.values():
            assert bot_key not in restored_keys


def test_canvas_todos_helpers_selective_backup_roundtrip(app, tmp_path):
    from app.models import (
        CanvasDocument,
        Event,
        EventHelperLink,
        Helper,
        HelperArea,
        HelperAreaWish,
        HelperEvent,
        HelperFieldConfig,
        HelperShift,
        HelperVoucherRule,
        TodoItem,
    )

    with app.app_context():
        upload_dir = str(tmp_path / 'uploads')
        app.config['UPLOAD_FOLDER'] = upload_dir
        os.makedirs(upload_dir, exist_ok=True)

        admin = User(
            email='mod_admin@example.com',
            first_name='Mod',
            last_name='Admin',
            is_active=True,
            is_admin=True,
            is_email_confirmed=True,
        )
        admin.set_password('Secret123!')
        db.session.add(admin)
        db.session.flush()

        team = Team(name='Orga', description='Orga Team', color='#112233', leader_id=admin.id)
        db.session.add(team)
        db.session.flush()

        # Canvas with .hyc & thumbnail
        canvas_dir = os.path.join(upload_dir, 'canvas')
        os.makedirs(canvas_dir, exist_ok=True)
        hyc_path = os.path.join(canvas_dir, 'design.hyc')
        thumb_path = os.path.join(canvas_dir, 'thumb.png')
        with open(hyc_path, 'wb') as f:
            f.write(b'HYCDATA')
        with open(thumb_path, 'wb') as f:
            f.write(b'THUMBPNG')
        doc = CanvasDocument(
            name='Bühnenplan',
            design_type='whiteboard',
            preset_key='whiteboard',
            width=1920,
            height=1080,
            hycanvas_design_id='hyc-abc-1',
            file_path=hyc_path,
            thumbnail_path=thumb_path,
            created_by=admin.id,
            visibility='team',
            team_id=team.id,
        )
        db.session.add(doc)

        # TodoItem
        todo = TodoItem(
            title='Mikrofone testen',
            visibility='team',
            team_id=team.id,
            created_by_id=admin.id,
            assignee_id=admin.id,
            due_date=date(2026, 7, 10),
            due_time=time(14, 30),
            is_completed=False,
            position=1,
        )
        db.session.add(todo)

        # Helpers + EventHelperLink
        he = HelperEvent(
            name='Sommerfest 2026',
            slug='sommerfest-2026',
            apply_token='tok-helper-1',
            voucher_calc_mode='per_shift',
        )
        db.session.add(he)
        db.session.flush()
        ha = HelperArea(event_id=he.id, name='Technik', sort_order=1)
        db.session.add(ha)
        db.session.flush()
        hlp = Helper(event_id=he.id, first_name='Max', last_name='Muster', email='max@example.com', tshirt_size='L')
        db.session.add(hlp)
        db.session.flush()
        db.session.add(HelperAreaWish(helper_id=hlp.id, area_id=ha.id, priority=1, available_days=['Freitag']))
        db.session.add(HelperShift(event_id=he.id, area_id=ha.id, helper_id=hlp.id, day_label='Freitag', hours=4.5))
        db.session.add(HelperFieldConfig(event_id=he.id, field_key='driver_license', label='Führerschein', field_type='checkbox'))
        db.session.add(HelperVoucherRule(event_id=he.id, area_id=ha.id, name='Standard', min_hours=2.0, food_count=1, drinks_count=2))

        ev = Event(name='Sommerfest', owner_id=admin.id, created_by=admin.id)
        db.session.add(ev)
        db.session.flush()
        db.session.add(EventHelperLink(event_id=ev.id, helper_event_id=he.id))
        db.session.commit()

        backup_file = str(tmp_path / 'modules.prismateams')
        res = export_backup(['users', 'teams', 'canvas', 'todos', 'helpers', 'events'], backup_file)
        assert res['success'] is True

        # Wipe database
        for model in (
            EventHelperLink, Event,
            HelperVoucherRule, HelperFieldConfig, HelperShift, HelperAreaWish, Helper, HelperArea, HelperEvent,
            TodoItem, CanvasDocument, Team, User,
        ):
            model.query.delete()
        db.session.commit()

        # Selective import: only canvas + todos first (without helpers/events)
        imp1 = import_backup(backup_file, ['users', 'teams', 'canvas', 'todos'])
        assert imp1['success'] is True
        assert CanvasDocument.query.count() == 1
        assert TodoItem.query.count() == 1
        assert HelperEvent.query.count() == 0

        r_doc = CanvasDocument.query.first()
        assert r_doc.name == 'Bühnenplan'
        assert r_doc.hycanvas_design_id == 'hyc-abc-1'
        assert r_doc.file_path and os.path.exists(r_doc.file_path)
        assert r_doc.thumbnail_path and os.path.exists(r_doc.thumbnail_path)

        r_todo = TodoItem.query.first()
        assert r_todo.title == 'Mikrofone testen'
        assert r_todo.due_date == date(2026, 7, 10)
        assert r_todo.due_time == time(14, 30)

        # Now import helpers + events
        imp2 = import_backup(backup_file, ['helpers', 'events'])
        assert imp2['success'] is True
        assert HelperEvent.query.count() == 1
        assert HelperArea.query.count() == 1
        assert Helper.query.count() == 1
        assert HelperAreaWish.query.count() == 1
        assert HelperShift.query.count() == 1
        assert HelperFieldConfig.query.count() == 1
        assert HelperVoucherRule.query.count() == 1
        assert EventHelperLink.query.count() == 1


def test_backup_roundtrip_duty_contacts_inventory_keys(app, tmp_path):
    from decimal import Decimal
    from app.models import (
        Contact,
        ContactFavorite,
        ContactFolder,
        DguvExamination,
        DutyPersonSollHistory,
        DutyPrivatePreference,
        Inventory,
        InventoryItem,
        KeyFolder,
        KeyHandover,
        KeyHandoverItem,
        KeyItem,
        KeyPerson,
        ProductDocument,
    )
    from app.utils.backup import estimate_backup_sizes

    with app.app_context():
        upload_dir = str(tmp_path / 'uploads')
        app.config['UPLOAD_FOLDER'] = upload_dir
        os.makedirs(upload_dir, exist_ok=True)

        admin = User(
            email='audit_admin@example.com',
            first_name='Audit',
            last_name='Admin',
            is_active=True,
            is_admin=True,
            is_email_confirmed=True,
        )
        admin.set_password('Secret123!')
        db.session.add(admin)
        db.session.flush()

        team = Team(name='Logistik', description='Logistik Team', color='#0088ff', leader_id=admin.id)
        db.session.add(team)
        db.session.flush()

        # 1. Dienstplan: Soll-Historie + Private Preference (explicit empty list)
        db.session.add(DutyPersonSollHistory(
            team_id=team.id,
            user_id=admin.id,
            weekly_hours_soll=32.5,
            valid_from=date(2026, 4, 1),
        ))
        pref = DutyPrivatePreference(user_id=admin.id)
        pref.set_visible_team_ids([])
        db.session.add(pref)

        # 2. Kontakte: Nested ContactFolder, Contact mit & ohne E-Mail, Favorit
        cf_root = ContactFolder(
            name='Lieferanten',
            color='#198754',
            visibility='team',
            team_id=team.id,
            position=1,
            created_by=admin.id,
        )
        db.session.add(cf_root)
        db.session.flush()
        cf_child = ContactFolder(
            name='Audio-Verleih',
            color='#0dcaf0',
            parent_id=cf_root.id,
            visibility='team',
            team_id=team.id,
            position=2,
            created_by=admin.id,
        )
        db.session.add(cf_child)
        db.session.flush()

        c_email = Contact(
            salutation='Herr',
            name='Max Sound',
            sort_name='Sound, Max',
            email='max@sound.example',
            phone='+49 123 456',
            notes='Notfallnummer',
            folder_id=cf_child.id,
            visibility='team',
            team_id=team.id,
            created_by=admin.id,
        )
        c_phone_only = Contact(
            salutation='Frau',
            name='Anna Technik',
            sort_name='Technik, Anna',
            email=None,
            phone='+49 987 654',
            notes='Nur Telefon',
            folder_id=cf_root.id,
            visibility='public',
            team_id=None,
            created_by=admin.id,
        )
        db.session.add_all([c_email, c_phone_only])
        db.session.flush()
        db.session.add(ContactFavorite(user_id=admin.id, contact_id=c_phone_only.id))

        # 3. Inventar: Product mit allen neuen Feldern + Schadensbild + InventoryItem + DGUV
        dmg_dir = os.path.join(upload_dir, 'inventory', 'damage_images')
        os.makedirs(dmg_dir, exist_ok=True)
        dmg_path = os.path.join(dmg_dir, 'scratch.png')
        with open(dmg_path, 'wb') as f:
            f.write(b'DAMAGE_IMG_BYTES')

        prod = Product(
            name='Gaffa Tape Schwarz',
            description='50mm Matte',
            category='Verbrauch',
            serial_number='SN-GAFFA-1',
            condition='Gut',
            location='Regal B2',
            length='50m',
            purchase_date=date(2026, 1, 15),
            status='available',
            item_type='consumable',
            min_stock=12,
            reorder_note='Mindestens 2 Kartons bestellen',
            weight_kg=0.45,
            width_cm=5.0,
            height_cm=12.0,
            depth_cm=12.0,
            purchase_price=Decimal('9.95'),
            replacement_value=Decimal('12.50'),
            dguv_last_check=date(2026, 2, 1),
            dguv_next_check=date(2027, 2, 1),
            dguv_interval_months=12,
            external_barcode='4001234567890',
            damage_image_path=dmg_path,
            owner_user_id=admin.id,
            owner_label='Technik-Lager',
            created_by=admin.id,
        )
        db.session.add(prod)
        db.session.flush()

        inv = Inventory(name='Jahresinventur 2026', status='active', started_by=admin.id)
        db.session.add(inv)
        db.session.flush()
        db.session.add(InventoryItem(
            inventory_id=inv.id,
            product_id=prod.id,
            checked=True,
            counted_quantity=18,
            version=3,
            checked_by=admin.id,
            checked_at=datetime(2026, 6, 1, 12, 0),
        ))
        db.session.add(DguvExamination(
            product_id=prod.id,
            examiner_user_id=admin.id,
            examiner_name='Audit Admin',
            examiner_email='audit_admin@example.com',
            device_name='Benning ST 725',
            visual_ok=True,
            function_ok=True,
            overall_result='passed',
            interval_months=12,
            exam_date=date(2026, 2, 1),
            next_exam_date=date(2027, 2, 1),
            pdf_sha256='a' * 64,
            signed_at=datetime(2026, 2, 1, 10, 0),
            otp_verified_at=datetime(2026, 2, 1, 9, 59),
        ))

        # 4. Schlüsselverwaltung: Ordner (verschachtelt), Personen, Schlüssel, Übergabe + PDF + Items
        kf_root = KeyFolder(name='Hauptgebäude', color='#0d6efd', description='Altbau', position=1, created_by=admin.id)
        db.session.add(kf_root)
        db.session.flush()
        kf_sub = KeyFolder(name='Technikräume', color='#6610f2', parent_id=kf_root.id, position=2, created_by=admin.id)
        db.session.add(kf_sub)
        db.session.flush()

        kp_portal = KeyPerson(
            user_id=admin.id,
            full_name='Audit Admin',
            phone='+49 111 222',
            email='audit_admin@example.com',
            role_or_org='Technikleitung',
            created_by=admin.id,
        )
        kp_ext = KeyPerson(
            user_id=None,
            full_name='Hausmeister Extern',
            phone='+49 333 444',
            role_or_org='Facility GmbH',
            notes='24/7 erreichbar',
            created_by=admin.id,
        )
        db.session.add_all([kp_portal, kp_ext])
        db.session.flush()

        key_item = KeyItem(
            locking_system_number='SYS-2026',
            serial_number='KEY-001',
            type_number='GH1',
            tag_number='TAG-7',
            locking_authority='Generalhauptschlüssel',
            description='Alle Technikräume',
            vault_location='Tresor A-01',
            status='issued',
            folder_id=kf_sub.id,
            current_holder_id=kp_ext.id,
            last_inventory_at=datetime(2026, 5, 1, 8, 30),
            last_inventory_by_id=admin.id,
            created_by=admin.id,
        )
        db.session.add(key_item)
        db.session.flush()

        keys_pdf_dir = os.path.join(upload_dir, 'keys', 'handovers')
        os.makedirs(keys_pdf_dir, exist_ok=True)
        pdf_name = 'KH-2026-0001.pdf'
        with open(os.path.join(keys_pdf_dir, pdf_name), 'wb') as f:
            f.write(b'%PDF-1.4\nKEY_HANDOVER_SIGNED')

        handover = KeyHandover(
            protocol_number='KH-2026-0001',
            handover_type='issue',
            person_id=kp_ext.id,
            issuer_user_id=admin.id,
            issuer_name='Audit Admin',
            handover_date=datetime(2026, 5, 2, 9, 0),
            notes='Übergabe für Saison 2026',
            liability_accepted=True,
            recipient_signature_b64='data:image/png;base64,AAAA',
            issuer_signature_b64='data:image/png;base64,BBBB',
            fes_cert_serial='CERT-999',
            fes_signed_at=datetime(2026, 5, 2, 9, 1),
            pdf_filename=pdf_name,
        )
        db.session.add(handover)
        db.session.flush()
        db.session.add(KeyHandoverItem(
            handover_id=handover.id,
            key_item_id=key_item.id,
            serial_number_snapshot='KEY-001',
            locking_authority_snapshot='Generalhauptschlüssel',
            locking_system_number_snapshot='SYS-2026',
            type_number_snapshot='GH1',
            tag_number_snapshot='TAG-7',
            vault_location_snapshot='Tresor A-01',
            description_snapshot='Alle Technikräume',
            condition_note='Neuwertig',
        ))
        db.session.commit()

        # Check size estimation works for all 4 categories
        sizes = estimate_backup_sizes()
        assert sizes['duty_roster'] > 0
        assert sizes['contacts'] > 0
        assert sizes['inventory'] > 0
        assert sizes['keys'] > 0

        backup_file = str(tmp_path / 'four_modules.prismateams')
        exp_res = export_backup(['all'], backup_file)
        assert exp_res['success'] is True

        # Wipe database and uploads completely
        import shutil
        shutil.rmtree(upload_dir, ignore_errors=True)
        os.makedirs(upload_dir, exist_ok=True)
        db.session.remove()
        db.drop_all()
        db.create_all()

        imp_res = import_backup(backup_file, ['all'])
        assert imp_res['success'] is True, imp_res

        r_admin = User.query.filter_by(email='audit_admin@example.com').first()
        r_team = Team.query.filter_by(name='Logistik').first()
        assert r_admin is not None and r_team is not None

        # Verify Dienstplan
        r_soll = DutyPersonSollHistory.query.filter_by(team_id=r_team.id, user_id=r_admin.id).first()
        assert r_soll is not None
        assert r_soll.weekly_hours_soll == 32.5
        assert r_soll.valid_from == date(2026, 4, 1)
        r_pref = DutyPrivatePreference.query.filter_by(user_id=r_admin.id).first()
        assert r_pref is not None and r_pref.get_visible_team_ids() == []

        # Verify Kontakte (folders, nested parent, team_id remapping, phone-only contact, favorite)
        r_cf_root = ContactFolder.query.filter_by(name='Lieferanten').first()
        r_cf_child = ContactFolder.query.filter_by(name='Audio-Verleih').first()
        assert r_cf_root is not None and r_cf_child is not None
        assert r_cf_child.parent_id == r_cf_root.id
        assert r_cf_root.team_id == r_team.id
        r_c_email = Contact.query.filter_by(email='max@sound.example').first()
        assert r_c_email is not None
        assert r_c_email.folder_id == r_cf_child.id
        assert r_c_email.team_id == r_team.id
        assert r_c_email.visibility == 'team'
        r_c_phone = Contact.query.filter_by(name='Anna Technik').first()
        assert r_c_phone is not None
        assert r_c_phone.email is None
        assert r_c_phone.folder_id == r_cf_root.id
        assert ContactFavorite.query.filter_by(user_id=r_admin.id, contact_id=r_c_phone.id).first() is not None

        # Verify Inventar (all extended Product fields, damage image, InventoryItem counted_quantity/version)
        r_prod = Product.query.filter_by(name='Gaffa Tape Schwarz').first()
        assert r_prod is not None
        assert r_prod.item_type == 'consumable'
        assert r_prod.min_stock == 12
        assert r_prod.reorder_note == 'Mindestens 2 Kartons bestellen'
        assert r_prod.weight_kg == 0.45
        assert r_prod.width_cm == 5.0 and r_prod.height_cm == 12.0 and r_prod.depth_cm == 12.0
        assert r_prod.purchase_price == Decimal('9.95')
        assert r_prod.replacement_value == Decimal('12.50')
        assert r_prod.dguv_last_check == date(2026, 2, 1)
        assert r_prod.dguv_next_check == date(2027, 2, 1)
        assert r_prod.dguv_interval_months == 12
        assert r_prod.external_barcode == '4001234567890'
        assert r_prod.owner_user_id == r_admin.id
        assert r_prod.owner_label == 'Technik-Lager'
        assert r_prod.damage_image_path and os.path.isfile(r_prod.damage_image_path)
        with open(r_prod.damage_image_path, 'rb') as f:
            assert f.read() == b'DAMAGE_IMG_BYTES'
        r_inv_item = InventoryItem.query.filter_by(product_id=r_prod.id).first()
        assert r_inv_item is not None
        assert r_inv_item.counted_quantity == 18
        assert r_inv_item.version == 3
        assert DguvExamination.query.filter_by(product_id=r_prod.id).count() == 1

        # Verify Schlüsselverwaltung (folders, persons, key item, handover, PDF, snapshot item)
        r_kf_root = KeyFolder.query.filter_by(name='Hauptgebäude').first()
        r_kf_sub = KeyFolder.query.filter_by(name='Technikräume').first()
        assert r_kf_root is not None and r_kf_sub is not None
        assert r_kf_sub.parent_id == r_kf_root.id
        r_kp_portal = KeyPerson.query.filter_by(user_id=r_admin.id).first()
        r_kp_ext = KeyPerson.query.filter_by(full_name='Hausmeister Extern').first()
        assert r_kp_portal is not None and r_kp_ext is not None
        r_key = KeyItem.query.filter_by(serial_number='KEY-001').first()
        assert r_key is not None
        assert r_key.locking_system_number == 'SYS-2026'
        assert r_key.type_number == 'GH1'
        assert r_key.tag_number == 'TAG-7'
        assert r_key.folder_id == r_kf_sub.id
        assert r_key.current_holder_id == r_kp_ext.id
        assert r_key.last_inventory_by_id == r_admin.id
        r_ho = KeyHandover.query.filter_by(protocol_number='KH-2026-0001').first()
        assert r_ho is not None
        assert r_ho.person_id == r_kp_ext.id
        assert r_ho.fes_cert_serial == 'CERT-999'
        assert r_ho.pdf_filename is not None
        restored_pdf = os.path.join(upload_dir, 'keys', 'handovers', os.path.basename(r_ho.pdf_filename))
        assert os.path.isfile(restored_pdf)
        with open(restored_pdf, 'rb') as f:
            assert f.read() == b'%PDF-1.4\nKEY_HANDOVER_SIGNED'
        r_hi = KeyHandoverItem.query.filter_by(handover_id=r_ho.id, key_item_id=r_key.id).first()
        assert r_hi is not None
        assert r_hi.condition_note == 'Neuwertig'
        assert r_hi.tag_number_snapshot == 'TAG-7'


def test_booking_backup_roundtrip_and_submodels(app, tmp_path):
    """Regression test for BookingRequest.token / BookingForm.title & full booking round-trip."""
    from app.models.booking import (
        BookingForm,
        BookingFormField,
        BookingFormImage,
        BookingFormRole,
        BookingFormRoleUser,
        BookingRequest,
        BookingRequestApproval,
        BookingRequestField,
        BookingRequestFile,
        BookingRequestMessage,
        BookingRoom,
    )
    from app.models.calendar import Calendar
    from app.utils.backup import estimate_backup_sizes

    upload_dir = str(tmp_path / 'uploads')
    os.makedirs(upload_dir, exist_ok=True)
    app.config['UPLOAD_FOLDER'] = upload_dir

    with app.app_context():
        admin = User(email='booking-admin@example.com', first_name='B', last_name='Admin', is_admin=True)
        admin.set_password('Secret123!')
        db.session.add(admin)
        db.session.flush()

        cal = Calendar(name='Aula-Kalender', calendar_type='public', owner_id=admin.id)
        db.session.add(cal)
        db.session.flush()

        room = BookingRoom(
            name='Große Aula',
            description='Hauptsaal',
            location='Haus A',
            capacity=250,
            color='#2563eb',
            is_active=True,
            calendar_id=cal.id,
        )
        db.session.add(room)
        db.session.flush()

        room_img_dir = os.path.join(upload_dir, 'booking_rooms', str(room.id))
        os.makedirs(room_img_dir, exist_ok=True)
        room_img_path = os.path.join(room_img_dir, 'aula.png')
        with open(room_img_path, 'wb') as f:
            f.write(b'ROOM_PNG_BYTES')
        room.image_path = 'aula.png'

        form = BookingForm(
            title='Raumanfrage Aula',
            description='Formular für externe Anfragen',
            is_active=True,
            created_by=admin.id,
            room_id=room.id,
            allow_room_selection=True,
            allowed_room_ids=json.dumps([room.id]),
            archive_days=45,
            enable_mailbox=True,
            enable_shared_folder=True,
            pdf_application_text='Antragstext',
            pdf_footer_text='Fußzeile',
        )
        db.session.add(form)
        db.session.flush()
        room.default_form_id = form.id

        form_img_dir = os.path.join(upload_dir, 'booking_forms', str(form.id))
        os.makedirs(form_img_dir, exist_ok=True)
        form_img_path = os.path.join(form_img_dir, 'plan.png')
        with open(form_img_path, 'wb') as f:
            f.write(b'FORM_PLAN_PNG')
        db.session.add(BookingFormImage(form_id=form.id, image_path=form_img_path, display_order=1))

        fld = BookingFormField(
            form_id=form.id,
            field_type='select',
            field_name='bestuhlung',
            field_label='Bestuhlung',
            is_required=True,
            field_order=1,
            field_options=json.dumps(['Reihe', 'Parlament']),
            placeholder='Bitte wählen',
        )
        db.session.add(fld)
        db.session.flush()

        role = BookingFormRole(form_id=form.id, role_name='Hausmeister', role_order=1, is_required=True)
        db.session.add(role)
        db.session.flush()
        db.session.add(BookingFormRoleUser(role_id=role.id, user_id=admin.id))

        req_ext = BookingRequest(
            form_id=form.id,
            room_id=room.id,
            booking_type='external',
            event_name='Schulkonzert',
            applicant_name='Max Mustermann',
            email='max@example.com',
            token='tok-ext-12345',
            status='accepted',
            event_date=date(2026, 6, 15),
            event_start_time=time(18, 0),
            event_end_time=time(21, 30),
            accepted_by=admin.id,
            accepted_at=datetime(2026, 5, 1, 10, 0),
        )
        req_int = BookingRequest(
            form_id=None,
            room_id=room.id,
            booking_type='internal',
            booked_by_user_id=admin.id,
            event_name='Interne Probe',
            applicant_name='B Admin',
            email='booking-admin@example.com',
            token=None,
            status='accepted',
            event_date=date(2026, 6, 16),
            event_start_time=time(14, 0),
            event_end_time=time(16, 0),
        )
        db.session.add_all([req_ext, req_int])
        db.session.flush()

        db.session.add(BookingRequestField(request_id=req_ext.id, field_id=fld.id, field_value='Reihe'))
        db.session.add(BookingRequestApproval(
            request_id=req_ext.id,
            role_id=role.id,
            user_id=admin.id,
            status='approved',
            comment='Passt!',
            approved_at=datetime(2026, 5, 1, 9, 30),
        ))
        db.session.add(BookingRequestMessage(
            request_id=req_ext.id,
            direction='inbound',
            subject='Rückfrage zum Konzert',
            body_text='Gibt es Mikrofone?',
            from_email='max@example.com',
            to_email='schule@example.com',
            message_id='<msg-ext-1@example.com>',
            is_read=False,
        ))
        db.session.add(BookingRequestMessage(
            request_id=req_int.id,
            direction='outbound',
            subject='Hinweis Probe',
            body_text='Bühne ist frei.',
            from_email='schule@example.com',
            to_email='booking-admin@example.com',
            message_id='<msg-int-1@example.com>',
            created_by=admin.id,
            is_read=True,
        ))

        req_file_dir = os.path.join(upload_dir, 'bookings', str(req_ext.id))
        os.makedirs(req_file_dir, exist_ok=True)
        req_file_path = os.path.join(req_file_dir, 'rider.pdf')
        with open(req_file_path, 'wb') as f:
            f.write(b'%PDF-1.4\nTECH_RIDER')
        db.session.add(BookingRequestFile(
            request_id=req_ext.id,
            file_path=req_file_path,
            original_filename='rider.pdf',
        ))
        db.session.commit()

        # Verify estimate_backup_sizes works without swallowing AttributeError
        sizes = estimate_backup_sizes()
        assert sizes['booking'] > 0
        assert sizes['appointments'] > 0

        backup_path = str(tmp_path / 'booking_backup.json')
        res_exp = export_backup(['users', 'appointments', 'booking'], backup_path)
        assert res_exp['success'] is True

        # Wipe & re-import
        db.session.remove()
        db.drop_all()
        db.create_all()

        res_imp = import_backup(backup_path, ['users', 'appointments', 'booking'])
        assert res_imp['success'] is True

        r_admin = User.query.filter_by(email='booking-admin@example.com').first()
        assert r_admin is not None

        r_room = BookingRoom.query.filter_by(name='Große Aula').first()
        assert r_room is not None
        assert r_room.capacity == 250
        assert r_room.calendar is not None and r_room.calendar.name == 'Aula-Kalender'
        assert r_room.default_form is not None and r_room.default_form.title == 'Raumanfrage Aula'
        assert r_room.image_path is not None

        r_form = BookingForm.query.filter_by(title='Raumanfrage Aula').first()
        assert r_form is not None
        assert r_form.room_id == r_room.id
        assert r_form.allow_room_selection is True
        assert json.loads(r_form.allowed_room_ids) == [r_room.id]
        assert len(r_form.images) == 1
        assert os.path.isfile(r_form.images[0].image_path)
        with open(r_form.images[0].image_path, 'rb') as f:
            assert f.read() == b'FORM_PLAN_PNG'

        r_fld = BookingFormField.query.filter_by(form_id=r_form.id, field_name='bestuhlung').first()
        assert r_fld is not None
        assert r_fld.get_options() == ['Reihe', 'Parlament']
        assert r_fld.placeholder == 'Bitte wählen'

        r_role = BookingFormRole.query.filter_by(form_id=r_form.id, role_name='Hausmeister').first()
        assert r_role is not None and r_role.is_required is True
        assert BookingFormRoleUser.query.filter_by(role_id=r_role.id, user_id=r_admin.id).first() is not None

        r_ext = BookingRequest.query.filter_by(token='tok-ext-12345').first()
        assert r_ext is not None
        assert r_ext.event_name == 'Schulkonzert'
        assert r_ext.applicant_name == 'Max Mustermann'
        assert r_ext.email == 'max@example.com'
        assert r_ext.room_id == r_room.id
        assert r_ext.form_id == r_form.id
        assert r_ext.event_date == date(2026, 6, 15)
        assert r_ext.event_start_time == time(18, 0)
        assert r_ext.accepted_by == r_admin.id

        r_int = BookingRequest.query.filter_by(event_name='Interne Probe').first()
        assert r_int is not None
        assert r_int.booking_type == 'internal'
        assert r_int.form_id is None
        assert r_int.room_id == r_room.id
        assert r_int.booked_by_user_id == r_admin.id

        r_rf = BookingRequestField.query.filter_by(request_id=r_ext.id, field_id=r_fld.id).first()
        assert r_rf is not None and r_rf.field_value == 'Reihe'

        r_app = BookingRequestApproval.query.filter_by(request_id=r_ext.id, role_id=r_role.id).first()
        assert r_app is not None and r_app.status == 'approved' and r_app.comment == 'Passt!'

        assert BookingRequestMessage.query.filter_by(request_id=r_ext.id, message_id='<msg-ext-1@example.com>').first() is not None
        assert BookingRequestMessage.query.filter_by(request_id=r_int.id, message_id='<msg-int-1@example.com>').first() is not None

        r_bf = BookingRequestFile.query.filter_by(request_id=r_ext.id, original_filename='rider.pdf').first()
        assert r_bf is not None and os.path.isfile(r_bf.file_path)
        with open(r_bf.file_path, 'rb') as f:
            assert f.read() == b'%PDF-1.4\nTECH_RIDER'


def test_music_media_assessment_backup_roundtrip(app, tmp_path):
    """Round-trip test for music, media_downloader, and assessment backups."""
    from app.models import (
        AssessmentAppSetting,
        AssessmentCriterion,
        AssessmentList,
        AssessmentRole,
        AssessmentRoom,
        AssessmentStand,
        AssessmentStandType,
        MediaDownloadJob,
        MusicQueue,
        MusicSettings,
        MusicWish,
    )
    from app.utils.backup import estimate_backup_sizes

    with app.app_context():
        admin = User(email='mma-admin@example.com', first_name='M', last_name='Admin', is_admin=True)
        admin.set_password('Secret123!')
        db.session.add(admin)
        db.session.flush()

        db.session.add(MusicSettings(key='music_enabled', value='true'))
        wish = MusicWish(
            provider='spotify',
            track_id='sp_track_42',
            title='Bohemian Rhapsody',
            artist='Queen',
            album='A Night at the Opera',
            duration_ms=354000,
            added_by_name='DJ Test',
            status='queued',
            wish_count=3,
        )
        db.session.add(wish)
        db.session.flush()
        db.session.add(MusicQueue(wish_id=wish.id, position=1, status='queued', added_by=admin.id))

        db.session.add(MediaDownloadJob(
            user_id=admin.id,
            source_url='https://example.com/video',
            format='mp3',
            title='Beispiel Audio',
            status='completed',
        ))

        db.session.add(AssessmentRole(name='Jury'))
        st = AssessmentStandType(name='Projektstand', sort_order=2, color='#10b981')
        db.session.add(st)
        db.session.add(AssessmentAppSetting(setting_key='event_title', setting_value='Tag der offenen Tür'))
        alst = AssessmentList(name='Hauptwertung', slug='hauptwertung', description='Alle Stände', is_active=True)
        aroom = AssessmentRoom(name='Raum 101')
        db.session.add_all([alst, aroom])
        db.session.flush()
        db.session.add(AssessmentCriterion(list_id=alst.id, name='Kreativität', max_score=15, description='Originalität'))
        db.session.add(AssessmentStand(name='Robotik AG', description='Lego Mindstorms', room_id=aroom.id, stand_type_id=st.id))
        db.session.commit()

        sizes = estimate_backup_sizes()
        assert sizes['music'] > 0
        assert sizes['media_downloader'] > 0
        assert sizes['assessment'] > 0

        backup_path = str(tmp_path / 'mma_backup.json')
        cats = ['users', 'music', 'media_downloader', 'assessment']
        assert export_backup(cats, backup_path)['success'] is True

        db.session.remove()
        db.drop_all()
        db.create_all()

        assert import_backup(backup_path, cats)['success'] is True

        assert MusicSettings.query.filter_by(key='music_enabled', value='true').first() is not None
        r_wish = MusicWish.query.filter_by(provider='spotify', track_id='sp_track_42').first()
        assert r_wish is not None and r_wish.title == 'Bohemian Rhapsody' and r_wish.wish_count == 3
        r_q = MusicQueue.query.filter_by(wish_id=r_wish.id).first()
        assert r_q is not None and r_q.position == 1

        r_job = MediaDownloadJob.query.filter_by(source_url='https://example.com/video').first()
        assert r_job is not None and r_job.format == 'mp3' and r_job.title == 'Beispiel Audio'

        assert AssessmentRole.query.filter_by(name='Jury').first() is not None
        r_st = AssessmentStandType.query.filter_by(name='Projektstand').first()
        assert r_st is not None and r_st.sort_order == 2 and r_st.color == '#10b981'
        r_set = AssessmentAppSetting.query.filter_by(setting_key='event_title').first()
        assert r_set is not None and r_set.setting_value == 'Tag der offenen Tür'
        r_lst = AssessmentList.query.filter_by(slug='hauptwertung').first()
        assert r_lst is not None and r_lst.name == 'Hauptwertung'
        r_crit = AssessmentCriterion.query.filter_by(list_id=r_lst.id, name='Kreativität').first()
        assert r_crit is not None and r_crit.max_score == 15
        r_stand = AssessmentStand.query.filter_by(name='Robotik AG').first()
        assert r_stand is not None and r_stand.stand_type_id == r_st.id and r_stand.room is not None and r_stand.room.name == 'Raum 101'


def test_backup_import_resets_2fa_by_default_and_allows_preserve(app, tmp_path):
    with app.app_context():
        u = User(
            email='twofa@example.com',
            first_name='Two',
            last_name='Factor',
            is_active=True,
            is_email_confirmed=True,
            totp_enabled=True,
            totp_secret='encrypted-secret-value',
            totp_recovery_code='hashed-recovery',
            totp_last_used_step=12345,
        )
        u.set_password('SecretPass123!')
        db.session.add(u)
        db.session.commit()

        backup_path = str(tmp_path / 'twofa_backup.json')
        assert export_backup(['users'], backup_path)['success'] is True

        # Explicit reset_2fa=True (UI default): 2FA fields are cleared on import
        db.session.remove()
        db.drop_all()
        db.create_all()

        assert import_backup(backup_path, ['users'], reset_2fa=True)['success'] is True
        restored = User.query.filter_by(email='twofa@example.com').first()
        assert restored is not None
        assert restored.totp_enabled is False
        assert restored.totp_secret is None
        assert restored.totp_recovery_code is None
        assert restored.totp_last_used_step is None

        # Default (reset_2fa=False): TOTP state is preserved (e.g. same-server restore)
        db.session.remove()
        db.drop_all()
        db.create_all()

        assert import_backup(backup_path, ['users'])['success'] is True
        preserved = User.query.filter_by(email='twofa@example.com').first()
        assert preserved is not None
        assert preserved.totp_enabled is True
        assert preserved.totp_secret == 'encrypted-secret-value'


def test_backup_roundtrip_ai_booking_personal_and_missing_models(app, tmp_path):
    from app.models.booking import BookingForm, BookingRequest, BookingRoom
    from app.models.booking_personal import (
        BookingPersonalStage,
        BookingPersonalTimetableCustomField,
        BookingPersonalTimetableDay,
        BookingPersonalTimetableSlot,
    )
    from app.models.calendar import Calendar, CalendarEvent
    from app.models.chat import ChatMessage, ChatMessageMention
    from app.models.duty_roster import DutyPersonOvertimeYear
    from app.models.event import (
        Event,
        EventKanbanLink,
        EventMaterialCategory,
        EventMaterialItem,
        EventMaterialSupplier,
        EventMaterialTemplate,
        EventMaterialTemplateItem,
    )
    from app.models.file import FileStorageException, Folder, UserFolderAccess
    from app.models.guest import GuestShareAccess
    from app.models.kanban import KanbanBoardNotificationPreference
    from app.models.protocol import ProtocolFolder, ProtocolTemplate, ProtocolTemplateAgendaItem
    from app.models.role import UserAdminCardPermission
    from app.utils.ai_providers import (
        SETTING_AI_API_KEYS,
        SETTING_AI_AVATAR,
        dump_encrypted_api_keys,
        load_encrypted_api_keys,
    )

    with app.app_context():
        app.config['UPLOAD_FOLDER'] = str(tmp_path / 'uploads')
        os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
        app.config['SECRET_KEY'] = 'old-instance-secret-key'

        admin = User(
            email='roundtrip@example.com',
            first_name='Round',
            last_name='Trip',
            is_active=True,
            is_admin=True,
            is_email_confirmed=True,
        )
        admin.set_password('Secret123!')
        db.session.add(admin)
        db.session.flush()

        # AI settings: encrypted API keys + avatar file
        avatar_dir = os.path.join(app.instance_path, 'ai_avatars')
        os.makedirs(avatar_dir, exist_ok=True)
        with open(os.path.join(avatar_dir, 'bot.png'), 'wb') as f:
            f.write(b'AIAVATARBYTES')
        db.session.add(SystemSettings(
            key=SETTING_AI_API_KEYS,
            value=dump_encrypted_api_keys({'groq': 'gsk_test_123', 'openai': 'sk-test-456'}),
        ))
        db.session.add(SystemSettings(key=SETTING_AI_AVATAR, value='bot.png'))

        # UserAdminCardPermission, FileStorageException, UserFolderAccess, GuestShareAccess
        db.session.add(UserAdminCardPermission(user_id=admin.id, card_key='backup'))
        db.session.add(FileStorageException(user_id=admin.id, max_file_size_bytes=1024, quota_bytes=2048))
        folder = Folder(name='BookingAblage', created_by=admin.id, space='public')
        db.session.add(folder)
        db.session.flush()
        db.session.add(UserFolderAccess(user_id=admin.id, folder_id=folder.id, permission='edit', created_by=admin.id))
        db.session.add(GuestShareAccess(user_id=admin.id, share_token='guest_tok_1', share_type='folder'))

        # BookingRequest with calendar_event_id & folder_id
        cal = Calendar(name='Raumkalender', calendar_type='public', owner_id=admin.id)
        db.session.add(cal)
        db.session.flush()
        cal_ev = CalendarEvent(
            title='Saal-Probe',
            start_time=datetime(2026, 7, 1, 18, 0),
            end_time=datetime(2026, 7, 1, 20, 0),
            created_by=admin.id,
            calendar_id=cal.id,
        )
        db.session.add(cal_ev)
        db.session.flush()
        room = BookingRoom(name='Großer Saal', calendar_id=cal.id)
        db.session.add(room)
        form = BookingForm(title='Raumformular', created_by=admin.id)
        db.session.add(form)
        db.session.flush()
        db.session.add(BookingRequest(
            form_id=form.id,
            room_id=room.id,
            event_name='Saal-Probe',
            email='guest@example.com',
            token='breq_tok_1',
            calendar_event_id=cal_ev.id,
            folder_id=folder.id,
        ))

        # BookingPersonal: total_budget, stages, timetable days/fields/slots
        bpt = BookingPersonalTemplate(
            name='Festival Template',
            fields_schema_json='[]',
            total_budget=15000.0,
            created_by=admin.id,
        )
        db.session.add(bpt)
        bpe = BookingPersonalEvent(
            name='Sommerfest',
            apply_token='bpe_tok_1',
            total_budget=12500.0,
            created_by=admin.id,
        )
        db.session.add(bpe)
        db.session.flush()
        bp_entry = BookingPersonalEntry(
            event_id=bpe.id,
            name='DJ Alpha',
            email='dj@example.com',
            form_token='bp_ftok_1',
            overview_token='bp_otok_1',
        )
        db.session.add(bp_entry)
        stage = BookingPersonalStage(event_id=bpe.id, name='Mainstage', color='primary', budget=5000.0, notes='PA ready')
        db.session.add(stage)
        tt_day = BookingPersonalTimetableDay(event_id=bpe.id, label='Freitag', day_date=date(2026, 7, 10), start_hour=12, end_hour=23)
        db.session.add(tt_day)
        db.session.add(BookingPersonalTimetableCustomField(event_id=bpe.id, field_key='soundcheck', label='Soundcheck', field_type='text'))
        db.session.flush()
        db.session.add(BookingPersonalTimetableSlot(
            event_id=bpe.id,
            day_id=tt_day.id,
            stage_id=stage.id,
            entry_id=bp_entry.id,
            slot_type='artist',
            title='Opening Set',
            start_minute=18 * 60,
            end_minute=19 * 60,
            public_notes='Doors 17:30',
        ))

        # Team, DutyPersonOvertimeYear, ProtocolFolder/Template, KanbanNotifPref, EventMaterial/KanbanLink, ChatMessageMention
        team = Team(name='Crew', leader_id=admin.id)
        db.session.add(team)
        db.session.flush()
        db.session.add(DutyPersonOvertimeYear(team_id=team.id, user_id=admin.id, year=2026, overtime_hours_carryover=12.5, overtime_adjustment=-2.0))

        pf = ProtocolFolder(name='Vorstand', color='#333333', team_id=team.id, created_by=admin.id)
        db.session.add(pf)
        db.session.flush()
        db.session.add(Protocol(
            title='Sitzung 1',
            meeting_date=date(2026, 7, 2),
            start_time=time(19, 0),
            team_id=team.id,
            folder_id=pf.id,
            public_agenda_token='pat_1',
            public_agenda_enabled=True,
            created_by=admin.id,
        ))
        pt = ProtocolTemplate(title='Standard-TOP', members_text='Alice, Bob', team_id=team.id, created_by=admin.id)
        db.session.add(pt)
        db.session.flush()
        db.session.add(ProtocolTemplateAgendaItem(template_id=pt.id, position=0, title='Begrüßung'))

        board = KanbanBoard(public_id='kb_rt_1', title='Event Board', created_by=admin.id)
        db.session.add(board)
        db.session.flush()
        db.session.add(KanbanBoardNotificationPreference(board_id=board.id, user_id=admin.id, mode='mentions'))

        ev = Event(name='Sommerfest Orga', owner_id=admin.id, created_by=admin.id)
        db.session.add(ev)
        db.session.flush()
        db.session.add(EventKanbanLink(event_id=ev.id, kanban_board_id=board.id))
        mcat = EventMaterialCategory(event_id=ev.id, name='Licht')
        db.session.add(mcat)
        db.session.flush()
        db.session.add(EventMaterialItem(event_id=ev.id, category_id=mcat.id, name='PAR 64', quantity=8, status='packed'))
        db.session.add(EventMaterialSupplier(name='SoundRent GmbH', created_by=admin.id))
        mt = EventMaterialTemplate(name='Bühnen-Kit', created_by=admin.id)
        db.session.add(mt)
        db.session.flush()
        db.session.add(EventMaterialTemplateItem(template_id=mt.id, name='XLR 10m', quantity=10))

        chat = Chat(name='Orga-Chat', is_main_chat=False, created_by=admin.id)
        db.session.add(chat)
        db.session.flush()
        cmsg = ChatMessage(chat_id=chat.id, sender_id=admin.id, content='@Round check')
        db.session.add(cmsg)
        db.session.flush()
        db.session.add(ChatMessageMention(message_id=cmsg.id, chat_id=chat.id, user_id=admin.id, is_read=False))

        db.session.commit()

        backup_path = str(tmp_path / 'full_new_models.json')
        assert export_backup(['all'], backup_path)['success'] is True

        # Verify AI API keys are stored in plaintext inside the backup JSON
        with open(backup_path, encoding='utf-8') as f:
            raw_backup = json.load(f)
        ai_key_entry = next(s for s in raw_backup['data']['settings'] if s['key'] == SETTING_AI_API_KEYS)
        assert ai_key_entry['decrypted_api_keys'] == {'groq': 'gsk_test_123', 'openai': 'sk-test-456'}
        assert ai_key_entry['value'] == ''

        # Simulate restore on a NEW instance with a DIFFERENT SECRET_KEY and empty avatar dir
        os.remove(os.path.join(avatar_dir, 'bot.png'))
        app.config['SECRET_KEY'] = 'brand-new-instance-secret-key'
        db.session.remove()
        db.drop_all()
        db.create_all()

        res = import_backup(backup_path, ['all'])
        assert res['success'] is True

        # AI keys decrypted with new SECRET_KEY & avatar restored
        assert load_encrypted_api_keys() == {'groq': 'gsk_test_123', 'openai': 'sk-test-456'}
        avatar_setting = SystemSettings.query.filter_by(key=SETTING_AI_AVATAR).first()
        assert avatar_setting is not None and avatar_setting.value
        assert os.path.exists(os.path.join(avatar_dir, avatar_setting.value))

        # BookingRequest links
        r_req = BookingRequest.query.filter_by(token='breq_tok_1').first()
        assert r_req is not None and r_req.calendar_event_id is not None and r_req.folder_id is not None

        # BookingPersonal stages, timetable, total_budget
        r_bpt = BookingPersonalTemplate.query.filter_by(name='Festival Template').first()
        assert r_bpt is not None and r_bpt.total_budget == 15000.0
        r_bpe = BookingPersonalEvent.query.filter_by(apply_token='bpe_tok_1').first()
        assert r_bpe is not None and r_bpe.total_budget == 12500.0
        r_stage = BookingPersonalStage.query.filter_by(event_id=r_bpe.id, name='Mainstage').first()
        assert r_stage is not None and r_stage.budget == 5000.0
        assert BookingPersonalTimetableDay.query.filter_by(event_id=r_bpe.id, label='Freitag').first() is not None
        assert BookingPersonalTimetableCustomField.query.filter_by(event_id=r_bpe.id, field_key='soundcheck').first() is not None
        r_slot = BookingPersonalTimetableSlot.query.filter_by(event_id=r_bpe.id, title='Opening Set').first()
        assert r_slot is not None and r_slot.stage_id == r_stage.id and r_slot.entry_id is not None

        # Other models
        assert DutyPersonOvertimeYear.query.filter_by(year=2026).first().overtime_hours_carryover == 12.5
        r_pf = ProtocolFolder.query.filter_by(name='Vorstand').first()
        assert r_pf is not None
        assert Protocol.query.filter_by(public_agenda_token='pat_1').first().folder_id == r_pf.id
        assert ProtocolTemplateAgendaItem.query.filter_by(title='Begrüßung').first() is not None
        assert KanbanBoardNotificationPreference.query.filter_by(mode='mentions').first() is not None
        assert EventKanbanLink.query.first() is not None
        assert EventMaterialItem.query.filter_by(name='PAR 64', quantity=8).first() is not None
        assert EventMaterialSupplier.query.filter_by(name='SoundRent GmbH').first() is not None
        assert EventMaterialTemplateItem.query.filter_by(name='XLR 10m').first() is not None
        assert UserAdminCardPermission.query.filter_by(card_key='backup').first() is not None
        assert FileStorageException.query.filter_by(quota_bytes=2048).first() is not None
        assert UserFolderAccess.query.filter_by(permission='edit').first() is not None
        assert GuestShareAccess.query.filter_by(share_token='guest_tok_1').first() is not None
        assert ChatMessageMention.query.first() is not None


def test_chunked_admin_backup_upload_and_background_import(app, client, monkeypatch, tmp_path):
    import io
    import time
    from app import db
    from app.models import User, WhitelistEntry
    from app.utils.backup import export_backup, import_jobs

    monkeypatch.setattr(import_jobs, 'CHUNK_SIZE', 128)

    with app.app_context():
        admin = User(
            email='chunk_admin@example.com',
            first_name='Chunk',
            last_name='Admin',
            is_admin=True,
            is_super_admin=True,
            is_active=True,
            is_email_confirmed=True,
        )
        admin.set_password('Secret123!')
        other_admin = User(
            email='other_admin@example.com',
            first_name='Other',
            last_name='Admin',
            is_admin=True,
            is_super_admin=True,
            is_active=True,
            is_email_confirmed=True,
        )
        other_admin.set_password('Secret123!')
        wl = WhitelistEntry(entry='chunked@example.com', entry_type='email', description='chunked test')
        db.session.add_all([admin, other_admin, wl])
        db.session.commit()

        backup_path = str(tmp_path / 'chunk_test.prismateams')
        assert export_backup(['settings'], backup_path)['success'] is True
        payload = open(backup_path, 'rb').read()
        assert len(payload) > 128

        # Delete whitelist entry so we can verify restore via chunked upload
        WhitelistEntry.query.delete()
        db.session.commit()

    # Log in as admin
    resp = client.post('/login', data={'email': 'chunk_admin@example.com', 'password': 'Secret123!'}, follow_redirects=False)
    assert resp.status_code in (302, 200)

    # Reject invalid extension
    bad_init = client.post('/settings/admin/backup/import-upload/init', json={
        'filename': 'not_a_backup.zip',
        'total_size': len(payload),
        'total_chunks': 1,
    })
    assert bad_init.status_code == 400

    chunk_size = 128
    total_chunks = (len(payload) + chunk_size - 1) // chunk_size
    init_resp = client.post('/settings/admin/backup/import-upload/init', json={
        'filename': 'chunk_test.prismateams',
        'total_size': len(payload),
        'total_chunks': total_chunks,
    })
    assert init_resp.status_code == 200
    upload_id = init_resp.get_json()['upload_id']

    for idx in range(total_chunks):
        part = payload[idx * chunk_size:(idx + 1) * chunk_size]
        chunk_resp = client.post('/settings/admin/backup/import-upload/chunk', data={
            'upload_id': upload_id,
            'chunk_index': str(idx),
            'chunk': (io.BytesIO(part), 'chunk.part'),
        }, content_type='multipart/form-data')
        assert chunk_resp.status_code == 200

    complete_resp = client.post('/settings/admin/backup/import-upload/complete', json={
        'upload_id': upload_id,
        'import_categories': ['settings'],
        'reset_2fa': True,
    })
    assert complete_resp.status_code == 200
    job_id = complete_resp.get_json()['job_id']

    status_data = None
    deadline = time.time() + 10.0
    while time.time() < deadline:
        st = client.get(f'/settings/admin/backup/import-status/{job_id}')
        assert st.status_code == 200
        status_data = st.get_json()
        if status_data['status'] in ('completed', 'failed'):
            break
        time.sleep(0.05)

    assert status_data is not None
    assert status_data['status'] == 'completed'
    assert 'whitelist' in status_data['imported']

    with app.app_context():
        restored = WhitelistEntry.query.filter_by(entry='chunked@example.com').first()
        assert restored is not None


def test_chunked_setup_backup_upload_and_background_import(app, client, monkeypatch, tmp_path):
    import io
    import time
    from app import db
    from app.models import SystemSettings, WhitelistEntry
    from app.utils.backup import export_backup, import_jobs

    monkeypatch.setattr(import_jobs, 'CHUNK_SIZE', 128)

    with app.app_context():
        wl = WhitelistEntry(entry='setup_chunked@example.com', entry_type='email', description='setup chunked')
        db.session.add(wl)
        db.session.commit()

        backup_path = str(tmp_path / 'setup_chunk.prismateams')
        assert export_backup(['settings'], backup_path)['success'] is True
        payload = open(backup_path, 'rb').read()

        # Reset DB and mark setup incomplete
        from app.blueprints.setup import mark_setup_incomplete, mark_setup_completed
        WhitelistEntry.query.delete()
        mark_setup_incomplete()
        db.session.commit()

    chunk_size = 128
    total_chunks = (len(payload) + chunk_size - 1) // chunk_size
    init_resp = client.post('/setup/import-backup/upload/init', json={
        'filename': 'setup_chunk.prismateams',
        'total_size': len(payload),
        'total_chunks': total_chunks,
    })
    assert init_resp.status_code == 200
    upload_id = init_resp.get_json()['upload_id']

    for idx in range(total_chunks):
        part = payload[idx * chunk_size:(idx + 1) * chunk_size]
        chunk_resp = client.post('/setup/import-backup/upload/chunk', data={
            'upload_id': upload_id,
            'chunk_index': str(idx),
            'chunk': (io.BytesIO(part), 'chunk.part'),
        }, content_type='multipart/form-data')
        assert chunk_resp.status_code == 200

    complete_resp = client.post('/setup/import-backup/upload/complete', json={
        'upload_id': upload_id,
        'import_categories': ['settings'],
        'reset_2fa': True,
    })
    assert complete_resp.status_code == 200
    job_id = complete_resp.get_json()['job_id']

    status_data = None
    deadline = time.time() + 10.0
    while time.time() < deadline:
        st = client.get(f'/setup/import-backup/status/{job_id}')
        assert st.status_code == 200
        status_data = st.get_json()
        if status_data['status'] in ('completed', 'failed'):
            break
        time.sleep(0.05)

    assert status_data is not None
    assert status_data['status'] == 'completed'
    with app.app_context():
        assert WhitelistEntry.query.filter_by(entry='setup_chunked@example.com').first() is not None
        mark_setup_completed()


