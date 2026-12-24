import json
from datetime import date

from app import db
from app.models.user import User
from app.models.booking_personal import (
    BookingPersonalEvent,
    BookingPersonalEntry,
    BookingPersonalField,
    BookingPersonalStage,
    BookingPersonalTimetableDay,
    BookingPersonalTimetableSlot,
    BookingPersonalTimetableCustomField,
)
from app.utils.booking_personal_presets import (
    FESTIVAL_STANDARD_FIELDS,
    apply_template_to_event,
)


def _login_admin(client):
    user = User(
        email='stage-admin@example.com',
        first_name='Stage',
        last_name='Admin',
        is_active=True,
        is_admin=True,
        is_email_confirmed=True,
        has_full_access=True,
    )
    user.set_password('secret1234')
    db.session.add(user)
    db.session.commit()

    resp = client.post(
        '/login',
        data={'email': 'stage-admin@example.com', 'password': 'secret1234'},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    return user


def test_stages_crud_budgets_and_overview_filtering(client, app):
    with app.app_context():
        _login_admin(client)
        event = BookingPersonalEvent(name='Multi-Stage Fest')
        db.session.add(event)
        db.session.flush()
        apply_template_to_event(event, FESTIVAL_STANDARD_FIELDS, db.session)
        db.session.commit()
        event_id = event.id

    # 1. Index auto-seeds stages from bereich field & inline stages page loads
    res = client.get(f'/booking-personal/event/{event_id}')
    assert res.status_code == 200

    res = client.get(f'/booking-personal/event/{event_id}/stages')
    assert res.status_code == 200
    assert 'bpStagesTable' in res.get_data(as_text=True)

    res = client.get(f'/booking-personal/api/event/{event_id}/stages')
    assert res.status_code == 200
    stages_data = res.get_json()
    assert stages_data['success'] is True
    assert len(stages_data['stages']) >= 3
    first_stage = stages_data['stages'][0]
    second_stage = stages_data['stages'][1]

    # 2. Create a custom stage with budget
    res = client.post(
        f'/booking-personal/api/event/{event_id}/stages',
        data=json.dumps({'name': 'Waldbühne', 'color': 'success', 'budget': '2500.00'}),
        content_type='application/json',
    )
    assert res.status_code == 200
    created = res.get_json()
    assert created['success'] is True
    wald_id = created['stage']['id']
    assert created['stage']['budget'] == 2500.0

    # 3. Set budget on first stage and verify sum in budget_summary
    res = client.post(
        f'/booking-personal/api/event/{event_id}/stage/{first_stage["id"]}/budget',
        data=json.dumps({'budget': '1500.50'}),
        content_type='application/json',
    )
    assert res.status_code == 200
    b_data = res.get_json()
    assert b_data['budget'] == 1500.50
    assert b_data['budget_summary']['stage_budget_sum'] == 4000.50
    assert b_data['budget_summary']['effective_total_budget'] == 4000.50
    assert b_data['budget_summary']['budget_source'] == 'stages_sum'

    # 4. Create an Act inside Waldbühne and another in second_stage
    res = client.post(
        f'/booking-personal/api/event/{event_id}/entry',
        data=json.dumps({'name': 'Wald Act', 'stage_id': wald_id, 'gage': '500'}),
        content_type='application/json',
    )
    assert res.status_code == 200
    res = client.post(
        f'/booking-personal/api/event/{event_id}/entry',
        data=json.dumps({'name': 'Other Act', 'stage_id': second_stage['id'], 'gage': '300'}),
        content_type='application/json',
    )
    assert res.status_code == 200

    # 5. Stage view filters entries to only that stage and shows stage budget
    res = client.get(f'/booking-personal/event/{event_id}/stage/{wald_id}')
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert 'Wald Act' in html
    assert 'Other Act' not in html
    assert '€2500.00' in html

    # 6. Overview shows all acts and summed stage budget
    res = client.get(f'/booking-personal/event/{event_id}')
    assert res.status_code == 200
    html_all = res.get_data(as_text=True)
    assert 'Wald Act' in html_all
    assert 'Other Act' in html_all
    assert '€4000.50' in html_all

    # 7. Reorder stages (put Waldbühne first)
    res = client.post(
        f'/booking-personal/api/event/{event_id}/stages/reorder',
        data=json.dumps({'stage_ids': [wald_id, first_stage['id'], second_stage['id']]}),
        content_type='application/json',
    )
    assert res.status_code == 200
    reordered = res.get_json()['stages']
    assert reordered[0]['id'] == wald_id
    assert reordered[1]['id'] == first_stage['id']


def test_timetable_slots_dnd_custom_fields_and_pdf_export(client, app):
    with app.app_context():
        _login_admin(client)
        event = BookingPersonalEvent(
            name='Timetable Open Air',
            start_date=date(2026, 7, 24),
            end_date=date(2026, 7, 25),
        )
        db.session.add(event)
        db.session.flush()
        apply_template_to_event(event, FESTIVAL_STANDARD_FIELDS, db.session)
        db.session.commit()
        event_id = event.id

    # Create an Act in the pool
    res = client.post(
        f'/booking-personal/api/event/{event_id}/entry',
        data=json.dumps({'name': 'Headliner Band'}),
        content_type='application/json',
    )
    assert res.status_code == 200
    entry_id = res.get_json()['entry']['id']

    # Open timetable page (auto-seeds stages and 2 days)
    res = client.get(f'/booking-personal/event/{event_id}/timetable')
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert 'Headliner Band' in html

    with app.app_context():
        stages = BookingPersonalStage.query.filter_by(event_id=event_id).all()
        days = BookingPersonalTimetableDay.query.filter_by(event_id=event_id).all()
        assert len(stages) >= 2
        assert len(days) == 2
        stage1_id = stages[0].id
        stage2_id = stages[1].id
        day1_id = days[0].id

    # Add a custom timetable field (Freifeld)
    res = client.post(
        f'/booking-personal/api/event/{event_id}/timetable/custom-fields',
        data=json.dumps({'label': 'Stagehand', 'is_internal': True}),
        content_type='application/json',
    )
    assert res.status_code == 200
    cf_data = res.get_json()
    assert cf_data['success'] is True
    cf_key = cf_data['custom_field']['field_key']

    # Create a placeholder artist slot
    res = client.post(
        f'/booking-personal/api/event/{event_id}/timetable/slots',
        data=json.dumps({
            'day_id': day1_id,
            'stage_id': stage1_id,
            'slot_type': 'artist',
            'title': 'Freier Slot',
            'start_time': '20:00',
            'end_time': '21:30',
            'is_public': True,
            'public_notes': 'Live Set',
            'internal_notes': 'Monitor-Mix beachten',
            'custom_values': {cf_key: 'Max'},
        }),
        content_type='application/json',
    )
    assert res.status_code == 200
    slot_id = res.get_json()['slot']['id']

    # Create a changeover slot (Umbauzeit, internal)
    res = client.post(
        f'/booking-personal/api/event/{event_id}/timetable/slots',
        data=json.dumps({
            'day_id': day1_id,
            'stage_id': stage1_id,
            'slot_type': 'changeover',
            'title': 'Umbau Headliner',
            'start_time': '19:30',
            'end_time': '20:00',
            'is_public': False,
            'internal_notes': 'Drum-Riser rollen',
        }),
        content_type='application/json',
    )
    assert res.status_code == 200

    # Simulate Drag & Drop: assign Headliner Band to placeholder slot & move to stage 2
    res = client.post(
        f'/booking-personal/api/event/{event_id}/timetable/slot/{slot_id}/update',
        data=json.dumps({
            'entry_id': entry_id,
            'stage_id': stage2_id,
            'start_time': '21:00',
            'end_time': '22:30',
        }),
        content_type='application/json',
    )
    assert res.status_code == 200
    updated_slot = res.get_json()['slot']
    assert updated_slot['entry_id'] == entry_id
    assert updated_slot['entry_name'] == 'Headliner Band'
    assert updated_slot['stage_id'] == stage2_id
    assert updated_slot['time_range'] == '21:00–22:30'

    # PDF Export: Public (all stages)
    res = client.get(f'/booking-personal/event/{event_id}/timetable/export/pdf?mode=public')
    assert res.status_code == 200
    assert res.mimetype == 'application/pdf'
    assert res.data.startswith(b'%PDF-')

    # PDF Export: Internal (single stage)
    res = client.get(f'/booking-personal/event/{event_id}/timetable/export/pdf?mode=internal&stage_id={stage2_id}')
    assert res.status_code == 200
    assert res.mimetype == 'application/pdf'
    assert res.data.startswith(b'%PDF-')

    # PDF Export: Per stage pages (internal)
    res = client.get(f'/booking-personal/event/{event_id}/timetable/export/pdf?mode=internal&scope=per_stage')
    assert res.status_code == 200
    assert res.mimetype == 'application/pdf'
    assert res.data.startswith(b'%PDF-')


def test_timetable_day_rename_edit_delete_and_long_matrix_pdf(client, app):
    with app.app_context():
        _login_admin(client)
        event = BookingPersonalEvent(name='Day Edit Fest')
        db.session.add(event)
        db.session.flush()
        apply_template_to_event(event, FESTIVAL_STANDARD_FIELDS, db.session)
        db.session.commit()
        event_id = event.id

    # Seed default day & stages via timetable page
    res = client.get(f'/booking-personal/event/{event_id}/timetable')
    assert res.status_code == 200

    with app.app_context():
        days = BookingPersonalTimetableDay.query.filter_by(event_id=event_id).all()
        stages = BookingPersonalStage.query.filter_by(event_id=event_id).all()
        assert len(days) == 1
        day1_id = days[0].id
        stage1_id = stages[0].id

    # Cannot delete the last remaining day
    res = client.post(f'/booking-personal/api/event/{event_id}/timetable/day/{day1_id}/delete')
    assert res.status_code == 400
    assert res.get_json()['success'] is False

    # Create a second day
    res = client.post(
        f'/booking-personal/api/event/{event_id}/timetable/days',
        data=json.dumps({'label': 'Samstag', 'day_date': '2026-08-01', 'start_hour': 10, 'end_hour': 24}),
        content_type='application/json',
    )
    assert res.status_code == 200
    day2 = res.get_json()['day']
    assert day2['label'] == 'Samstag'
    day2_id = day2['id']

    # Rename & update day 1
    res = client.post(
        f'/booking-personal/api/event/{event_id}/timetable/day/{day1_id}/update',
        data=json.dumps({'label': 'Freitag Warmup', 'day_date': '2026-07-31', 'start_hour': 12, 'end_hour': 23}),
        content_type='application/json',
    )
    assert res.status_code == 200
    updated_day1 = res.get_json()['day']
    assert updated_day1['label'] == 'Freitag Warmup'
    assert updated_day1['day_date'] == '2026-07-31'
    assert updated_day1['start_hour'] == 12
    assert updated_day1['end_hour'] == 23

    # Empty label rejected
    res = client.post(
        f'/booking-personal/api/event/{event_id}/timetable/day/{day1_id}/update',
        data=json.dumps({'label': '   '}),
        content_type='application/json',
    )
    assert res.status_code == 400

    # Add slots spanning > 11 hours to verify matrix PDF chunking
    for title, st, et in [('Doors', '10:00', '10:30'), ('Opener', '14:00', '15:30'), ('Late Night', '22:00', '23:30')]:
        res = client.post(
            f'/booking-personal/api/event/{event_id}/timetable/slots',
            data=json.dumps({
                'day_id': day2_id,
                'stage_id': stage1_id,
                'slot_type': 'artist',
                'title': title,
                'start_time': st,
                'end_time': et,
                'is_public': True,
            }),
            content_type='application/json',
        )
        assert res.status_code == 200

    res = client.get(f'/booking-personal/event/{event_id}/timetable/export/pdf?mode=internal')
    assert res.status_code == 200
    assert res.data.startswith(b'%PDF-')

    # Delete day 2
    res = client.post(f'/booking-personal/api/event/{event_id}/timetable/day/{day2_id}/delete')
    assert res.status_code == 200
    assert res.get_json()['success'] is True

    with app.app_context():
        remaining = BookingPersonalTimetableDay.query.filter_by(event_id=event_id).all()
        assert len(remaining) == 1
        assert remaining[0].label == 'Freitag Warmup'

    # PDF Export: Per-stage combined PDF (public & internal)
    res = client.get(f'/booking-personal/event/{event_id}/timetable/export/pdf?mode=public&scope=per_stage')
    assert res.status_code == 200
    assert res.mimetype == 'application/pdf'
    assert res.data.startswith(b'%PDF-')

    res = client.get(f'/booking-personal/event/{event_id}/timetable/export/pdf?mode=internal&scope=per_stage')
    assert res.status_code == 200
    assert res.mimetype == 'application/pdf'
    assert res.data.startswith(b'%PDF-')


def test_bereich_stage_badge_colors_and_sync(client, app):
    with app.app_context():
        _login_admin(client)
        event = BookingPersonalEvent(name='Badge Color Fest')
        db.session.add(event)
        db.session.flush()
        apply_template_to_event(event, FESTIVAL_STANDARD_FIELDS, db.session)
        db.session.commit()
        event_id = event.id

    # Seed stages and update Main Stage to a custom hex color
    res = client.get(f'/booking-personal/event/{event_id}/stages')
    assert res.status_code == 200

    with app.app_context():
        main_stage = BookingPersonalStage.query.filter_by(event_id=event_id, name='Main Stage').first()
        assert main_stage is not None
        main_stage_id = main_stage.id

    res = client.post(
        f'/booking-personal/api/event/{event_id}/stage/{main_stage_id}/update',
        data=json.dumps({'color': '#0dcaf0'}),
        content_type='application/json',
    )
    assert res.status_code == 200

    # Add entries for Main Stage (hex color) and Workshop (named color 'warning')
    for artist, bereich in [('Act Cyan', 'Main Stage'), ('Act Yellow', 'Workshop')]:
        res = client.post(
            f'/booking-personal/api/event/{event_id}/entry',
            data=json.dumps({'name': artist, 'stage_name': bereich}),
            content_type='application/json',
        )
        assert res.status_code == 200

    res = client.get(f'/booking-personal/event/{event_id}')
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert 'bp-badge-custom' in html
    assert '--bp-badge-color: #0dcaf0;' in html
    assert 'bp-badge-warning' in html

    # Updating area field options via field API also syncs stage colors
    with app.app_context():
        area_field = BookingPersonalField.query.filter_by(event_id=event_id, field_key='bereich').first()
        assert area_field is not None
        area_field_id = area_field.id

    res = client.post(
        f'/booking-personal/api/field/{area_field_id}/update',
        data=json.dumps({
            'options': [
                {'value': 'Main Stage', 'color': '#22c55e'},
                {'value': 'Workshop', 'color': 'warning'},
            ]
        }),
        content_type='application/json',
    )
    assert res.status_code == 200

    with app.app_context():
        refreshed = BookingPersonalStage.query.get(main_stage_id)
        assert refreshed.color == '#22c55e'


def test_grid_view_renders_status_and_area_tag_colors(client, app):
    """Stellt sicher, dass Status- und Stage-Tags in der Grid-Ansicht mit ihren Farben gerendert werden."""
    with app.app_context():
        _login_admin(client)
        event = BookingPersonalEvent(name='Grid Tag Color Fest')
        db.session.add(event)
        db.session.flush()
        apply_template_to_event(event, FESTIVAL_STANDARD_FIELDS, db.session)
        db.session.flush()

        status_field = BookingPersonalField.query.filter_by(event_id=event.id, field_key='status_booking').first()
        area_field = BookingPersonalField.query.filter_by(event_id=event.id, field_key='bereich').first()
        assert status_field is not None
        assert area_field is not None

        status_field.set_options([
            {'value': 'Angedacht', 'color': 'warning'},
            {'value': 'Bestätigt', 'color': '#10b981'},
        ])
        area_field.set_options([
            {'value': 'Main Stage', 'color': '#e11d48'},
            {'value': 'Rookie Stage', 'color': 'purple'},
        ])

        entry = BookingPersonalEntry(event_id=event.id, name='Sonos Cliq', status='Angedacht')
        entry.set_custom_data({
            'auftrittsname_projektname': 'Sonos Cliq',
            'status_booking': 'Angedacht',
            'bereich': ['Main Stage', 'Rookie Stage'],
        })
        db.session.add(entry)
        db.session.commit()
        event_id = event.id

    res = client.get(f'/booking-personal/event/{event_id}')
    assert res.status_code == 200
    html = res.get_data(as_text=True)

    grid_section = html.split('id="gridView"', 1)[1].split('id="bpGridNoFilterResults"', 1)[0]
    assert 'bp-badge bp-badge-warning">Angedacht</span>' in grid_section
    assert 'bp-badge bp-badge-custom" style="--bp-badge-color: #e11d48;">Main Stage</span>' in grid_section
    assert 'bp-badge bp-badge-purple">Rookie Stage</span>' in grid_section
