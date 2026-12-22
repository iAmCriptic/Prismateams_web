from datetime import date, datetime, time, timedelta
import pytest
from app import db
from app.models.user import User
from app.models.event import (
    Event,
    EventDay,
    EventAppointment,
    EventAssignment,
    EventContact,
    EventTodoList,
    EventTodoItem,
    EventBookingPersonalLink,
    EventCustomField,
    EventCustomFieldValue,
    EventLink,
)
from app.models.file import Folder, File
from app.models.booking_personal import BookingPersonalEvent
from app.models.kanban import KanbanBoard, KanbanList, KanbanCard


@pytest.fixture
def auth_user(app):
    user = User(
        email='eventadmin@example.com',
        first_name='Event',
        last_name='Admin',
        is_active=True,
        is_admin=True,
        is_email_confirmed=True,
        has_full_access=True,
    )
    user.set_password('Password123!@#')
    db.session.add(user)
    db.session.commit()
    return user


def _login(client, email='eventadmin@example.com', password='Password123!@#'):
    return client.post('/login', data={
        'email': email,
        'password': password
    }, follow_redirects=True)


def test_create_single_day_event(client, auth_user):
    _login(client)

    res = client.post('/events/create', data={
        'name': 'Sommerfest 2026',
        'event_mode': 'single',
        'event_date': '2026-08-20',
        'start_time': '12:00',
        'end_time': '20:00',
        'default_location': 'Festwiese',
        'description': 'Tolles Sommerfest',
    }, follow_redirects=True)
    assert res.status_code == 200

    event = Event.query.filter_by(name='Sommerfest 2026').first()
    assert event is not None
    assert event.is_multiday is False
    assert event.start_date == date(2026, 8, 20)
    assert event.end_date == date(2026, 8, 20)
    assert len(event.days) == 1
    day = event.days[0]
    assert day.day_number == 1
    assert day.date == date(2026, 8, 20)
    assert len(event.appointments) == 1
    appt = event.appointments[0]
    assert appt.day_id == day.id
    assert appt.start_time.hour == 12
    assert appt.end_time.hour == 20
    # Check standard todo list Vorbereitung
    assert len(event.todo_lists) == 1
    assert event.todo_lists[0].title == 'Vorbereitung'


def test_create_multiday_event(client, auth_user):
    _login(client)

    res = client.post('/events/create', data={
        'name': '3-Tage-Festival',
        'event_mode': 'multi',
        'start_date': '2026-09-10',
        'end_date': '2026-09-12',
        'start_time_multi': '14:00',
        'end_time_multi': '23:00',
        'default_location': 'Festivalgelände',
    }, follow_redirects=True)
    assert res.status_code == 200

    event = Event.query.filter_by(name='3-Tage-Festival').first()
    assert event is not None
    assert event.is_multiday is True
    assert event.start_date == date(2026, 9, 10)
    assert event.end_date == date(2026, 9, 12)
    assert len(event.days) == 3
    assert [d.day_number for d in event.days] == [1, 2, 3]
    assert [d.date for d in event.days] == [
        date(2026, 9, 10),
        date(2026, 9, 11),
        date(2026, 9, 12),
    ]
    assert len(event.appointments) == 3


def test_todo_lists_and_items(client, auth_user):
    _login(client)

    ev = Event(
        name='Konzert Event',
        is_multiday=True,
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 2),
        owner_id=auth_user.id,
        created_by=auth_user.id,
    )
    db.session.add(ev)
    db.session.flush()

    day1 = EventDay(event_id=ev.id, day_number=1, date=date(2026, 7, 1), label='Aufbau')
    day2 = EventDay(event_id=ev.id, day_number=2, date=date(2026, 7, 2), label='Konzert')
    db.session.add_all([day1, day2])
    db.session.commit()
    ev_id = ev.id
    day1_id = day1.id

    # 1. ToDo Liste für die gesamte Veranstaltung erstellen
    res = client.post(f'/events/{ev_id}/todos/list/create', data={
        'title': 'Marketing & Promo',
        'day_id': '',
    }, follow_redirects=True)
    assert res.status_code == 200

    # 2. ToDo Liste für Tag 1 erstellen
    res = client.post(f'/events/{ev_id}/todos/list/create', data={
        'title': 'Bühnenaufbau Checkliste',
        'day_id': str(day1_id),
    }, follow_redirects=True)
    assert res.status_code == 200

    ev = db.session.get(Event, ev_id)
    general_list = next((l for l in ev.todo_lists if l.day_id is None), None)
    assert general_list is not None
    assert general_list.title == 'Marketing & Promo'

    day1_list = next((l for l in ev.todo_lists if l.day_id == day1_id), None)
    assert day1_list is not None
    assert day1_list.title == 'Bühnenaufbau Checkliste'
    gen_list_id = general_list.id

    # 3. Item hinzufügen
    res = client.post(f'/events/{ev_id}/todos/item/create', data={
        'todo_list_id': str(gen_list_id),
        'title': 'Flyer drucken',
    }, headers={'X-Requested-With': 'XMLHttpRequest'})
    assert res.status_code == 200
    data = res.get_json()
    assert data['success'] is True
    item_id = data['id']

    # 4. Item abhaken (Toggle)
    res = client.post(f'/events/todos/item/{item_id}/toggle', headers={'X-Requested-With': 'XMLHttpRequest'})
    assert res.status_code == 200
    data = res.get_json()
    assert data['success'] is True
    assert data['is_completed'] is True
    assert data['progress'] == 100

    # 5. Item löschen
    res = client.post(f'/events/todos/item/{item_id}/delete', headers={'X-Requested-With': 'XMLHttpRequest'})
    assert res.status_code == 200
    assert res.get_json()['success'] is True

    assert db.session.get(EventTodoItem, item_id) is None


def test_booking_personal_and_kanban_linking(client, auth_user):
    _login(client)

    ev = Event(
        name='Open Air Gala',
        owner_id=auth_user.id,
        created_by=auth_user.id,
    )
    db.session.add(ev)
    db.session.flush()

    bp1 = BookingPersonalEvent(name='Main Stage Bands', created_by=auth_user.id)
    bp2 = BookingPersonalEvent(name='DJ Lounge', created_by=auth_user.id)
    db.session.add_all([bp1, bp2])

    board = KanbanBoard(title='Festival Orga', created_by=auth_user.id)
    db.session.add(board)
    db.session.flush()

    k_list = KanbanList(board_id=board.id, title='Zu erledigen')
    db.session.add(k_list)
    db.session.flush()

    k_card = KanbanCard(list_id=k_list.id, title='Genehmigung Ordnungsamt', created_by=auth_user.id)
    db.session.add(k_card)
    db.session.commit()

    ev_id = ev.id
    bp1_id = bp1.id
    bp2_id = bp2.id
    board_id = board.id
    card_id = k_card.id

    # 1. Booking Liste 1 verknüpfen
    res = client.post(f'/events/{ev_id}/link/booking', data={
        'action': 'add',
        'booking_personal_event_id': str(bp1_id),
    }, follow_redirects=True)
    assert res.status_code == 200

    # 2. Booking Liste 2 verknüpfen (mehrere Booking-Listen)
    res = client.post(f'/events/{ev_id}/link/booking', data={
        'action': 'add',
        'booking_personal_event_id': str(bp2_id),
    }, follow_redirects=True)
    assert res.status_code == 200

    ev = db.session.get(Event, ev_id)
    linked_ids = {l.booking_personal_event_id for l in ev.booking_personal_links}
    assert linked_ids == {bp1_id, bp2_id}

    # 3. Kanban Board verknüpfen
    res = client.post(f'/events/{ev_id}/link/kanban', data={
        'kanban_board_id': str(board_id),
    }, follow_redirects=True)
    assert res.status_code == 200

    ev = db.session.get(Event, ev_id)
    assert ev.kanban_board_id == board_id
    assert ev.kanban_card_id is None

    # 4. Kanban Card verknüpfen
    res = client.post(f'/events/{ev_id}/link/kanban', data={
        'kanban_board_id': str(board_id),
        'kanban_card_id': str(card_id),
    }, follow_redirects=True)
    assert res.status_code == 200

    ev = db.session.get(Event, ev_id)
    assert ev.kanban_card_id == card_id

    # 5. Kanban Unlink
    res = client.post(f'/events/{ev_id}/link/kanban', data={
        'clear': '1',
    }, follow_redirects=True)
    assert res.status_code == 200

    ev = db.session.get(Event, ev_id)
    assert ev.kanban_board_id is None
    assert ev.kanban_card_id is None


def test_link_folder(client, auth_user):
    _login(client)

    ev = Event(name='Festival Ordner Test', owner_id=auth_user.id, created_by=auth_user.id)
    folder = Folder(name='Festival Dokumente', created_by=auth_user.id)
    db.session.add_all([ev, folder])
    db.session.commit()
    ev_id = ev.id
    f_id = folder.id

    # Ordner verknüpfen
    res = client.post(f'/events/{ev_id}/link/folder', data={'folder_id': str(f_id)}, follow_redirects=True)
    assert res.status_code == 200

    ev = db.session.get(Event, ev_id)
    assert ev.folder_id == f_id

    # Ordner trennen
    res = client.post(f'/events/{ev_id}/link/folder', data={'folder_id': ''}, follow_redirects=True)
    assert res.status_code == 200

    ev = db.session.get(Event, ev_id)
    assert ev.folder_id is None


def test_kanban_cards_ajax_endpoint(client, auth_user):
    _login(client)

    board = KanbanBoard(title='Test Board', created_by=auth_user.id)
    db.session.add(board)
    db.session.flush()

    k_list = KanbanList(board_id=board.id, title='Backlog')
    db.session.add(k_list)
    db.session.flush()

    card1 = KanbanCard(list_id=k_list.id, title='Catering anfragen', created_by=auth_user.id)
    card2 = KanbanCard(list_id=k_list.id, title='Plakate aufhängen', created_by=auth_user.id)
    db.session.add_all([card1, card2])
    db.session.commit()

    res = client.get(f'/events/kanban/board/{board.id}/cards')
    assert res.status_code == 200
    cards_data = res.get_json()
    assert len(cards_data) == 2
    titles = [c['title'] for c in cards_data]
    assert 'Catering anfragen' in titles
    assert 'Plakate aufhängen' in titles


def test_multiday_custom_days_create(client, auth_user):
    _login(client)

    # Multi-day event with individual days, gaps/pauses, distinct locations and times
    res = client.post('/events/create', data={
        'name': 'Sommertournee 2026',
        'event_mode': 'multi',
        'default_location': 'Zentrale Bühne',
        'multi_day_date[]': ['2026-07-01', '2026-07-05', '2026-07-10'],
        'multi_day_start[]': ['11:00', '15:00', '18:00'],
        'multi_day_end[]': ['17:00', '22:00', '23:30'],
        'multi_day_location[]': ['Berlin Arena', 'Hamburg Dockland', 'München Halle'],
        'multi_day_label[]': ['Tour-Auftakt', 'Zwischenstopp', 'Finale'],
    }, follow_redirects=True)
    assert res.status_code == 200

    event = Event.query.filter_by(name='Sommertournee 2026').first()
    assert event is not None
    assert event.is_multiday is True
    assert event.start_date == date(2026, 7, 1)
    assert event.end_date == date(2026, 7, 10)
    assert len(event.days) == 3

    days = event.days
    assert days[0].date == date(2026, 7, 1)
    assert days[0].location == 'Berlin Arena'
    assert days[0].label == 'Tour-Auftakt'
    assert days[0].start_time.hour == 11

    assert days[1].date == date(2026, 7, 5)
    assert days[1].location == 'Hamburg Dockland'
    assert days[1].label == 'Zwischenstopp'
    assert days[1].start_time.hour == 15

    assert days[2].date == date(2026, 7, 10)
    assert days[2].location == 'München Halle'
    assert days[2].label == 'Finale'
    assert days[2].end_time.minute == 30


def test_todo_due_time_and_update(client, auth_user):
    _login(client)

    ev = Event(name='ToDo Detail Test', owner_id=auth_user.id, created_by=auth_user.id)
    tl = EventTodoList(event=ev, title='Logistik', created_by=auth_user.id)
    db.session.add_all([ev, tl])
    db.session.commit()

    # 1. Item mit Fälligkeitsdatum und Endzeit erstellen
    res = client.post(f'/events/{ev.id}/todos/item/create', data={
        'todo_list_id': str(tl.id),
        'title': 'Mikrofone einpacken',
        'assigned_to_user_id': str(auth_user.id),
        'due_date': '2026-06-15',
        'due_time': '16:30',
    }, headers={'X-Requested-With': 'XMLHttpRequest'})
    assert res.status_code == 200
    data = res.get_json()
    assert data['success'] is True
    assert data['due_time'] == '16:30'
    item_id = data['id']

    item = db.session.get(EventTodoItem, item_id)
    assert item.due_time.hour == 16
    assert item.due_time.minute == 30
    assert item.assigned_to_user_id == auth_user.id

    # 2. Item bearbeiten (Update)
    res = client.post(f'/events/todos/item/{item_id}/update', data={
        'title': 'Funkmikrofone testen und einpacken',
        'assigned_to_user_id': '',
        'due_date': '2026-06-16',
        'due_time': '18:00',
    }, follow_redirects=True)
    assert res.status_code == 200

    db.session.refresh(item)
    assert item.title == 'Funkmikrofone testen und einpacken'
    assert item.assigned_to_user_id is None
    assert item.due_date == date(2026, 6, 16)
    assert item.due_time.hour == 18


def test_owner_and_people_management(client, auth_user):
    _login(client)

    other_user = User(
        email='copartner@example.com',
        first_name='Co',
        last_name='Partner',
        is_active=True,
        is_email_confirmed=True,
    )
    other_user.set_password('Password123!@#')
    db.session.add(other_user)
    db.session.flush()

    ev = Event(name='Management Test Event', owner_id=auth_user.id, created_by=auth_user.id)
    db.session.add(ev)
    db.session.commit()
    ev_id = ev.id
    other_user_id = other_user.id

    # 1. Verantwortlichen ändern
    res = client.post(f'/events/{ev_id}/owner', data={
        'owner_id': str(other_user_id),
    }, follow_redirects=True)
    assert res.status_code == 200
    ev = db.session.get(Event, ev_id)
    assert ev.owner_id == other_user_id

    # 2. Personal zuordnen
    res = client.post(f'/events/{ev_id}/assignments/add', data={
        'user_id': str(auth_user.id),
        'role': 'Projektleiter',
    }, follow_redirects=True)
    assert res.status_code == 200
    ev = db.session.get(Event, ev_id)
    assert len(ev.assignments) == 1
    assert ev.assignments[0].user_id == auth_user.id
    assert ev.assignments[0].role == 'Projektleiter'
    assignment_id = ev.assignments[0].id

    # 3. Personal entfernen
    res = client.post(f'/events/{ev_id}/assignments/{assignment_id}/delete', follow_redirects=True)
    assert res.status_code == 200
    ev = db.session.get(Event, ev_id)
    assert len(ev.assignments) == 0

    # 4. Ansprechpartner hinzufügen
    res = client.post(f'/events/{ev_id}/contacts/add', data={
        'name': 'Frau Müller',
        'role': 'Event-Managerin',
        'phone': '+49 123 456789',
        'email': 'mueller@location.de',
    }, follow_redirects=True)
    assert res.status_code == 200
    ev = db.session.get(Event, ev_id)
    assert len(ev.contacts) == 1
    contact = ev.contacts[0]
    assert contact.name == 'Frau Müller'
    assert contact.email == 'mueller@location.de'
    contact_id = contact.id

    # 5. Ansprechpartner löschen
    res = client.post(f'/events/{ev_id}/contacts/{contact_id}/delete', follow_redirects=True)
    assert res.status_code == 200
    ev = db.session.get(Event, ev_id)
    assert len(ev.contacts) == 0


def test_admin_events_custom_fields(client, auth_user):
    _login(client)

    # 1. Standard-Felder laden
    res = client.post('/settings/admin/events', data={
        'action': 'load_defaults'
    }, follow_redirects=True)
    assert res.status_code == 200
    fields = EventCustomField.query.all()
    assert len(fields) >= 15
    assert any(f.label == 'EPISODE' and f.field_type == 'number' for f in fields)
    assert any(f.label == 'ALTERSBESCHRÄNKUNG' and f.field_type == 'select' for f in fields)
    assert any(f.label == 'VA LEITUNG' and f.field_type == 'person' for f in fields)

    # 2. Eigenes Feld anlegen
    res = client.post('/settings/admin/events', data={
        'action': 'add_field',
        'label': 'CATERING FIRMA',
        'field_type': 'text',
        'placeholder': 'Name des Caterers',
    }, follow_redirects=True)
    assert res.status_code == 200
    cat_field = EventCustomField.query.filter_by(label='CATERING FIRMA').first()
    assert cat_field is not None
    assert cat_field.field_type == 'text'
    assert cat_field.placeholder == 'Name des Caterers'

    # 3. Feld bearbeiten
    res = client.post('/settings/admin/events', data={
        'action': 'edit_field',
        'field_id': str(cat_field.id),
        'label': 'CATERING PREMIUM',
        'field_type': 'text',
        'placeholder': 'Premium Caterer',
    }, follow_redirects=True)
    assert res.status_code == 200
    db.session.refresh(cat_field)
    assert cat_field.label == 'CATERING PREMIUM'

    # 4. Feld löschen
    res = client.post('/settings/admin/events', data={
        'action': 'delete_field',
        'field_id': str(cat_field.id),
    }, follow_redirects=True)
    assert res.status_code == 200
    assert EventCustomField.query.filter_by(label='CATERING PREMIUM').first() is None


def test_event_custom_fields_save_and_display(client, auth_user):
    _login(client)

    # Erstelle Custom Fields
    f_episode = EventCustomField(label='EPISODE', field_type='number', position=10)
    f_check = EventCustomField(label='VVK VIA T4G?', field_type='checkbox', position=20)
    f_lead = EventCustomField(label='VA LEITUNG', field_type='person', position=30)
    db.session.add_all([f_episode, f_check, f_lead])
    db.session.commit()

    # Event anlegen
    ev = Event(name='Custom Fields Event', owner_id=auth_user.id, created_by=auth_user.id)
    db.session.add(ev)
    db.session.commit()
    ev_id = ev.id

    # Speichern via Form
    res = client.post(f'/events/{ev_id}/custom-fields/save', data={
        f'field_{f_episode.id}': '42',
        f'field_{f_check.id}': '1',
        f'field_{f_lead.id}': str(auth_user.id),
    }, follow_redirects=True)
    assert res.status_code == 200

    ev = db.session.get(Event, ev_id)
    assert ev.custom_values_dict[f_episode.id] == '42'
    assert ev.custom_values_dict[f_check.id] == '1'
    assert ev.custom_values_dict[f_lead.id] == str(auth_user.id)

    # Prüfe Darstellung in view_event (HTML)
    res_get = client.get(f'/events/{ev_id}')
    assert res_get.status_code == 200
    content = res_get.data.decode('utf-8')
    assert 'Infos zur Veranstaltung' in content
    assert 'EPISODE' in content
    assert '42' in content
    assert 'VVK VIA T4G?' in content
    assert 'VA LEITUNG' in content


def test_hide_day_todos_when_empty(client, auth_user):
    _login(client)

    # Event mit 2 Tagen anlegen
    ev = Event(name='ToDo Visibility Test', owner_id=auth_user.id, created_by=auth_user.id)
    db.session.add(ev)
    db.session.flush()

    day1 = EventDay(event_id=ev.id, day_number=1, date=date(2026, 7, 1))
    day2 = EventDay(event_id=ev.id, day_number=2, date=date(2026, 7, 2))
    # Nur eine Liste für die GESAMTE Veranstaltung (day_id=None)
    todo_general = EventTodoList(event_id=ev.id, title='Allgemeines', created_by=auth_user.id, day_id=None)
    db.session.add_all([day1, day2, todo_general])
    db.session.commit()
    ev_id = ev.id
    day1_id = day1.id

    # 1. Prüfe Ansicht: Da keine Tages-ToDos existieren, darf "ToDos nach Tagen" NICHT angezeigt werden
    res = client.get(f'/events/{ev_id}?tab=todos')
    assert res.status_code == 200
    html = res.data.decode('utf-8')
    assert 'Gesamte Veranstaltung' in html
    assert 'Allgemeines' in html
    assert 'ToDos nach Tagen' not in html

    # 2. Jetzt eine Tages-ToDo-Liste hinzufügen
    res_add = client.post(f'/events/{ev_id}/todos/list/create', data={
        'title': 'Aufbau Tag 1',
        'day_id': str(day1_id),
    }, follow_redirects=True)
    assert res_add.status_code == 200

    # 3. Nun MUSS "ToDos nach Tagen" gerendert werden
    res2 = client.get(f'/events/{ev_id}?tab=todos')
    assert res2.status_code == 200
    html2 = res2.data.decode('utf-8')
    assert 'ToDos nach Tagen' in html2
    assert 'Aufbau Tag 1' in html2


def test_event_links_and_files_overview(client, auth_user):
    _login(client)

    # 1. Event mit verknüpftem Ordner & Datei anlegen
    folder = Folder(name='Event Folder', created_by=auth_user.id)
    db.session.add(folder)
    db.session.flush()

    file_obj = File(
        name='Ablaufplan.pdf',
        original_name='Ablaufplan.pdf',
        file_path='uploads/Ablaufplan.pdf',
        folder_id=folder.id,
        file_size=10240,
        mime_type='application/pdf',
        uploaded_by=auth_user.id,
        is_current=True,
    )
    db.session.add(file_obj)

    ev = Event(
        name='Links and Files Event',
        owner_id=auth_user.id,
        created_by=auth_user.id,
        folder_id=folder.id,
    )
    db.session.add(ev)
    db.session.commit()
    ev_id = ev.id

    # 2. Externe Links hinzufügen
    res_link = client.post(f'/events/{ev_id}/links/add', data={
        'title': 'Ticketshop',
        'url': 'https://tickets.example.com',
    }, follow_redirects=True)
    assert res_link.status_code == 200

    res_link2 = client.post(f'/events/{ev_id}/links/add', data={
        'title': 'Cloud Drive',
        'url': 'drive.google.com/folder',
    }, follow_redirects=True)
    assert res_link2.status_code == 200

    # 3. Ansicht abrufen: Dateien & Links müssen in der Übersicht gerendert sein
    res_view = client.get(f'/events/{ev_id}')
    assert res_view.status_code == 200
    html = res_view.data.decode('utf-8')

    # Dateien-Karte
    assert 'Dateien' in html
    assert 'Ablaufplan.pdf' in html
    assert '10.0 KB' in html

    # Links-Karte
    assert 'Links' in html
    assert 'Ticketshop' in html
    assert 'https://tickets.example.com' in html
    assert 'Cloud Drive' in html
    assert 'https://drive.google.com/folder' in html

    # 4. Einen Link löschen
    link = EventLink.query.filter_by(event_id=ev_id, title='Ticketshop').first()
    assert link is not None
    res_del = client.post(f'/events/{ev_id}/links/{link.id}/delete', follow_redirects=True)
    assert res_del.status_code == 200

    ev_refreshed = db.session.get(Event, ev_id)
    assert len(ev_refreshed.links) == 1
    assert ev_refreshed.links[0].title == 'Cloud Drive'


def test_event_pdf_export_with_all_details(client, auth_user):
    """Prüft, dass der PDF-Export alle Veranstaltungsdetails, Custom Fields, Tage, Termine, ToDos etc. fehlerfrei generiert."""
    _login(client)

    # 1. Mehrtägige Veranstaltung mit Custom Fields, Tagen, Kontakten und ToDos anlegen
    ev = Event(
        name='Großes Sommerfestival 2026',
        description='Ein dreitägiges Open-Air Event mit Bands und Workshops.',
        default_location='Festwiese Nord',
        is_multiday=True,
        owner_id=auth_user.id,
        created_by=auth_user.id,
    )
    db.session.add(ev)
    db.session.flush()

    board = KanbanBoard(title='PDF Board', created_by=auth_user.id)
    db.session.add(board)
    db.session.flush()
    k_list = KanbanList(board_id=board.id, title='Backlog')
    db.session.add(k_list)
    db.session.flush()
    k_card = KanbanCard(list_id=k_list.id, title='PDF Karte', created_by=auth_user.id)
    db.session.add(k_card)
    db.session.flush()
    pdf_folder = Folder(name='PDF Ordner', created_by=auth_user.id)
    db.session.add(pdf_folder)
    db.session.flush()
    ev.kanban_board_id = board.id
    ev.kanban_card_id = k_card.id
    ev.folder_id = pdf_folder.id
    db.session.add(EventLink(event_id=ev.id, title='Ticketshop', url='https://tickets.example.com'))

    day1 = EventDay(
        event_id=ev.id,
        day_number=1,
        date=date(2026, 7, 10),
        start_time=time(14, 0),
        end_time=time(23, 0),
        location='Main Stage Area',
        label='Festival Tag 1',
        notes='Einlass ab 13:00 Uhr',
    )
    db.session.add(day1)
    db.session.flush()

    appt1 = EventAppointment(
        event_id=ev.id,
        day_id=day1.id,
        label='Headliner Act',
        start_time=datetime(2026, 7, 10, 20, 0),
        end_time=datetime(2026, 7, 10, 22, 30),
        location='Main Stage Area',
        description='Große Show mit Pyrotechnik',
    )
    db.session.add(appt1)

    contact1 = EventContact(
        event_id=ev.id,
        name='Max Mustermann',
        role='Produktionsleiter',
        phone='+49 170 1234567',
        email='max@festival.example',
    )
    db.session.add(contact1)

    assign1 = EventAssignment(
        event_id=ev.id,
        user_id=auth_user.id,
        role='Stage Manager',
    )
    db.session.add(assign1)

    tl = EventTodoList(
        event_id=ev.id,
        title='Produktions-Checkliste',
        created_by=auth_user.id,
    )
    db.session.add(tl)
    db.session.flush()

    item1 = EventTodoItem(
        todo_list_id=tl.id,
        title='Notstromaggregat prüfen',
        is_completed=True,
        assigned_to_user_id=auth_user.id,
        due_date=date(2026, 7, 10),
    )
    db.session.add(item1)

    # Custom Field Wert
    field = EventCustomField.query.first()
    if field:
        cv = EventCustomFieldValue(
            event_id=ev.id,
            field_id=field.id,
            value='Custom Test Wert',
        )
        db.session.add(cv)

    db.session.commit()

    # PDF abrufen
    resp = client.get(f'/events/{ev.id}/pdf')
    assert resp.status_code == 200
    assert resp.content_type == 'application/pdf'
    assert resp.data.startswith(b'%PDF-')
    assert len(resp.data) > 1000


def test_event_multiple_rooms_create_and_edit(client, auth_user):
    from app.models.booking import BookingRoom, BookingRequest

    _login(client)

    r1 = BookingRoom(name='Großer Saal', capacity=200, color='#3b82f6', is_active=True)
    r2 = BookingRoom(name='Foyer Ost', capacity=80, color='#10b981', is_active=True)
    r3 = BookingRoom(name='Workshop-Raum', capacity=30, color='#f59e0b', is_active=True)
    db.session.add_all([r1, r2, r3])
    db.session.commit()
    r1_id, r2_id, r3_id = r1.id, r2.id, r3.id

    # 1. Event mit zwei Räumen erstellen
    res = client.post('/events/create', data={
        'name': 'Große Jahrestagung',
        'event_mode': 'single',
        'single_date': '2026-09-15',
        'single_start_time': '09:00',
        'single_end_time': '17:00',
        'room_ids': [str(r1_id), str(r2_id)],
    }, follow_redirects=True)
    assert res.status_code == 200
    body = res.get_data(as_text=True)
    assert 'Großer Saal' in body
    assert 'Foyer Ost' in body

    ev = Event.query.filter_by(name='Große Jahrestagung').first()
    assert ev is not None
    assert set(ev.all_room_ids) == {r1_id, r2_id}

    reqs = BookingRequest.query.filter_by(event_id=ev.id).all()
    assert {r.room_id for r in reqs} == {r1_id, r2_id}

    # 2. Event bearbeiten: r1 entfernen, r2 behalten, r3 hinzufügen
    res = client.post(f'/events/{ev.id}/edit', data={
        'name': 'Große Jahrestagung',
        'single_date': '2026-09-15',
        'single_start_time': '10:00',
        'single_end_time': '18:00',
        'room_ids': [str(r2_id), str(r3_id)],
    }, follow_redirects=True)
    assert res.status_code == 200

    db.session.expire_all()
    ev = db.session.get(Event, ev.id)
    assert set(ev.all_room_ids) == {r2_id, r3_id}

    reqs_after = BookingRequest.query.filter_by(event_id=ev.id).all()
    assert {r.room_id for r in reqs_after} == {r2_id, r3_id}


def test_multiday_event_room_bookings_create_and_edit(client, auth_user):
    from app.models.booking import BookingRoom, BookingRequest

    _login(client)

    r1 = BookingRoom(name='Saal A', capacity=100, color='#3b82f6', is_active=True)
    r2 = BookingRoom(name='Saal B', capacity=50, color='#10b981', is_active=True)
    db.session.add_all([r1, r2])
    db.session.commit()
    r1_id, r2_id = r1.id, r2.id

    # 1. Mehrtägiges Event (2 Tage) mit 2 Räumen erstellen
    res = client.post('/events/create', data={
        'name': 'HolyHorst 2026',
        'event_mode': 'multi',
        'multi_day_date[]': ['2026-12-05', '2026-12-06'],
        'multi_day_start[]': ['14:00', '11:00'],
        'multi_day_end[]': ['22:00', '19:00'],
        'multi_day_location[]': ['', ''],
        'multi_day_label[]': ['Tag 1', 'Tag 2'],
        'room_ids': [str(r1_id), str(r2_id)],
    }, follow_redirects=True)
    assert res.status_code == 200

    ev = Event.query.filter_by(name='HolyHorst 2026').first()
    assert ev is not None
    assert ev.is_multiday is True
    assert len(ev.days) == 2
    assert len(ev.appointments) == 2

    reqs = BookingRequest.query.filter_by(event_id=ev.id).order_by(BookingRequest.room_id, BookingRequest.event_date).all()
    assert len(reqs) == 4
    assert {(r.room_id, r.event_date, r.event_start_time, r.event_end_time) for r in reqs} == {
        (r1_id, date(2026, 12, 5), time(14, 0), time(22, 0)),
        (r1_id, date(2026, 12, 6), time(11, 0), time(19, 0)),
        (r2_id, date(2026, 12, 5), time(14, 0), time(22, 0)),
        (r2_id, date(2026, 12, 6), time(11, 0), time(19, 0)),
    }

    # 2. Event bearbeiten: Termine auf 07.12. verschieben (1 Tag) und nur r1 behalten
    res = client.post(f'/events/{ev.id}/edit', data={
        'name': 'HolyHorst 2026',
        'appointment_label[]': ['HolyHorst 2026 - Tag 1'],
        'appointment_start[]': ['2026-12-07T15:00'],
        'appointment_end[]': ['2026-12-07T21:00'],
        'appointment_location[]': [''],
        'appointment_description[]': [''],
        'appointment_timeline_json[]': ['[]'],
        'room_ids': [str(r1_id)],
    }, follow_redirects=True)
    assert res.status_code == 200

    db.session.expire_all()
    ev = db.session.get(Event, ev.id)
    assert ev.is_multiday is False
    assert len(ev.days) == 1
    assert ev.days[0].date == date(2026, 12, 7)
    assert ev.days[0].start_time == time(15, 0)
    assert ev.days[0].end_time == time(21, 0)

    reqs_after = BookingRequest.query.filter_by(event_id=ev.id).all()
    assert len(reqs_after) == 1
    assert reqs_after[0].room_id == r1_id
    assert reqs_after[0].event_date == date(2026, 12, 7)
    assert reqs_after[0].event_start_time == time(15, 0)
    assert reqs_after[0].event_end_time == time(21, 0)


def test_events_default_view_and_days_view_with_search_filter_sort(client, auth_user):
    _login(client)

    ev1 = Event(
        name='Alpha Festival',
        is_multiday=True,
        start_date=date(2027, 10, 10),
        end_date=date(2027, 10, 11),
        default_location='Berlin',
        owner_id=auth_user.id,
        created_by=auth_user.id,
    )
    ev2 = Event(
        name='Beta Konzert',
        is_multiday=False,
        start_date=date(2027, 11, 5),
        end_date=date(2027, 11, 5),
        default_location='Hamburg',
        owner_id=auth_user.id,
        created_by=auth_user.id,
    )
    db.session.add_all([ev1, ev2])
    db.session.flush()
    d1 = EventDay(event_id=ev1.id, day_number=1, date=date(2027, 10, 10), label='Tag 1')
    d2 = EventDay(event_id=ev1.id, day_number=2, date=date(2027, 10, 11), label='Tag 2')
    db.session.add_all([d1, d2])
    db.session.flush()
    db.session.add_all([
        EventAppointment(event_id=ev1.id, day_id=d1.id, label='Alpha Tag 1', start_time=datetime(2027, 10, 10, 12, 0), end_time=datetime(2027, 10, 10, 20, 0)),
        EventAppointment(event_id=ev1.id, day_id=d2.id, label='Alpha Tag 2', start_time=datetime(2027, 10, 11, 12, 0), end_time=datetime(2027, 10, 11, 20, 0)),
        EventAppointment(event_id=ev2.id, label='Beta Abend', start_time=datetime(2027, 11, 5, 19, 0), end_time=datetime(2027, 11, 5, 23, 0)),
    ])
    db.session.commit()

    # Standardansicht zeigt Veranstaltungen (nicht nur Einzeltage)
    res_index = client.get('/events/')
    assert res_index.status_code == 200
    html = res_index.get_data(as_text=True)
    assert 'Alpha Festival' in html
    assert 'Beta Konzert' in html
    assert 'Tagesansicht' in html

    # Suche + Filter
    res_filter = client.get('/events/?q=Beta&mode=single&sort=name_asc')
    assert res_filter.status_code == 200
    html_filter = res_filter.get_data(as_text=True)
    assert 'Beta Konzert' in html_filter
    assert 'Alpha Festival' not in html_filter

    # Tagesansicht zeigt einzelne Tage/Termine
    res_days = client.get('/events/days?q=Alpha')
    assert res_days.status_code == 200
    html_days = res_days.get_data(as_text=True)
    assert 'Alpha Tag 1' in html_days
    assert 'Alpha Tag 2' in html_days
    assert 'Beta Abend' not in html_days


def test_multi_kanban_create_link_and_todo_sync(client, auth_user):
    _login(client)

    ev = Event(
        name='Sync Festival',
        is_multiday=False,
        start_date=date(2026, 12, 1),
        end_date=date(2026, 12, 1),
        owner_id=auth_user.id,
        created_by=auth_user.id,
    )
    board1 = KanbanBoard(title='Technik Board', created_by=auth_user.id)
    db.session.add_all([ev, board1])
    db.session.flush()
    klist = KanbanList(board_id=board1.id, title='Offen', position=0)
    db.session.add(klist)
    db.session.flush()
    card1 = KanbanCard(list_id=klist.id, title='PA aufbauen', position=0, created_by=auth_user.id)
    db.session.add(card1)
    db.session.commit()

    # 1. Bestehendes Board verknüpfen
    res1 = client.post(f'/events/{ev.id}/link/kanban', data={
        'kanban_board_id': str(board1.id),
    }, follow_redirects=True)
    assert res1.status_code == 200

    # 2. Zweites Board direkt neu erstellen & verknüpfen
    res2 = client.post(f'/events/{ev.id}/link/kanban', data={
        'create_new_board': '1',
        'new_board_title': 'Marketing Board',
    }, follow_redirects=True)
    assert res2.status_code == 200

    db.session.expire_all()
    ev = db.session.get(Event, ev.id)
    assert len(ev.kanban_links) == 2

    # Sync hat ToDo-Listen für beide Boards angelegt und card1 übernommen
    synced_list = EventTodoList.query.filter_by(event_id=ev.id, kanban_board_id=board1.id).first()
    assert synced_list is not None
    assert len(synced_list.items) == 1
    todo_item = synced_list.items[0]
    assert todo_item.title == 'PA aufbauen'
    assert todo_item.kanban_card_id == card1.id
    assert todo_item.is_completed is False

    # ToDo abhaken -> KanbanCard.completed_at wird gesetzt
    res_toggle = client.post(f'/events/todos/item/{todo_item.id}/toggle')
    assert res_toggle.status_code == 200
    db.session.expire_all()
    card1_refreshed = db.session.get(KanbanCard, card1.id)
    assert card1_refreshed.completed_at is not None


def test_import_booking_timetable_and_manual_timeline_item(client, auth_user):
    from app.models.booking_personal import (
        BookingPersonalStage,
        BookingPersonalTimetableDay,
        BookingPersonalTimetableSlot,
    )
    _login(client)

    ev = Event(
        name='Timetable Event',
        is_multiday=False,
        start_date=date(2026, 12, 15),
        end_date=date(2026, 12, 15),
        owner_id=auth_user.id,
        created_by=auth_user.id,
    )
    bp = BookingPersonalEvent(name='Booking Lineup', is_active=True, created_by=auth_user.id)
    db.session.add_all([ev, bp])
    db.session.flush()

    ev_day = EventDay(event_id=ev.id, day_number=1, date=date(2026, 12, 15), label='Haupttag')
    stage = BookingPersonalStage(event_id=bp.id, name='Mainstage', order_index=0)
    tt_day = BookingPersonalTimetableDay(event_id=bp.id, label='Tag 1', day_date=date(2026, 12, 15), order_index=0)
    db.session.add_all([ev_day, stage, tt_day])
    db.session.flush()

    slot = BookingPersonalTimetableSlot(
        event_id=bp.id,
        day_id=tt_day.id,
        stage_id=stage.id,
        title='Headliner Act',
        start_minute=20 * 60,
        end_minute=21 * 60 + 30,
    )
    db.session.add(slot)
    db.session.add(EventBookingPersonalLink(event_id=ev.id, booking_personal_event_id=bp.id))
    db.session.commit()

    # Timetable importieren
    res_imp = client.post(f'/events/{ev.id}/days/import-booking-timetable', follow_redirects=True)
    assert res_imp.status_code == 200
    html_imp = res_imp.get_data(as_text=True)
    assert 'Headliner Act' in html_imp
    assert 'Mainstage' in html_imp

    # Manuelle Ergänzung hinzufügen
    res_add = client.post(f'/events/{ev.id}/days/{ev_day.id}/timeline/add', data={
        'title': 'Einlass & Kasse',
        'start_time': '18:00',
        'end_time': '19:30',
        'stage_name': 'Eingang',
    }, follow_redirects=True)
    assert res_add.status_code == 200
    assert 'Einlass &amp; Kasse' in res_add.get_data(as_text=True) or 'Einlass & Kasse' in res_add.get_data(as_text=True)


def test_material_categories_and_own_external_items(client, auth_user):
    from app.models.event import EventMaterialCategory, EventMaterialItem
    _login(client)

    ev = Event(
        name='Material Event',
        is_multiday=False,
        start_date=date(2026, 12, 20),
        end_date=date(2026, 12, 20),
        owner_id=auth_user.id,
        created_by=auth_user.id,
    )
    db.session.add(ev)
    db.session.commit()

    # Kategorie anlegen
    res_cat = client.post(f'/events/{ev.id}/materials/category/create', data={
        'name': 'Tontechnik',
    }, follow_redirects=True)
    assert res_cat.status_code == 200
    cat = EventMaterialCategory.query.filter_by(event_id=ev.id, name='Tontechnik').first()
    assert cat is not None

    # Eigenmaterial + Fremdmaterial anlegen
    res_own = client.post(f'/events/{ev.id}/materials/item/create', data={
        'ownership_type': 'own',
        'name': 'XLR Kabel 10m',
        'category_id': str(cat.id),
        'quantity': '8',
        'unit': 'Stk.',
    }, follow_redirects=True)
    assert res_own.status_code == 200

    res_ext = client.post(f'/events/{ev.id}/materials/item/create', data={
        'ownership_type': 'external',
        'name': 'Line-Array PA',
        'category_id': str(cat.id),
        'quantity': '2',
        'unit': 'Set',
        'supplier': 'SoundVerleih GmbH',
    }, follow_redirects=True)
    assert res_ext.status_code == 200

    items = EventMaterialItem.query.filter_by(event_id=ev.id).all()
    assert len(items) == 2
    assert {i.ownership_type for i in items} == {'own', 'external'}
    ext_item = next(i for i in items if i.ownership_type == 'external')
    assert ext_item.supplier == 'SoundVerleih GmbH'


def test_material_supplier_save_inventory_search_and_templates(client, auth_user):
    from app.models.event import (
        EventMaterialCategory,
        EventMaterialItem,
        EventMaterialSupplier,
        EventMaterialTemplate,
    )
    from app.models.inventory import Product
    _login(client)

    prod = Product(name='Midas M32R', category='Mischpult', status='available', created_by=auth_user.id)
    ev1 = Event(name='Template Source Event', is_multiday=False, start_date=date(2026, 12, 21), end_date=date(2026, 12, 21), owner_id=auth_user.id, created_by=auth_user.id)
    ev2 = Event(name='Template Target Event', is_multiday=False, start_date=date(2026, 12, 22), end_date=date(2026, 12, 22), owner_id=auth_user.id, created_by=auth_user.id)
    db.session.add_all([prod, ev1, ev2])
    db.session.commit()

    # Inventar-Suche
    res_search = client.get('/events/materials/products?q=Midas')
    assert res_search.status_code == 200
    data_search = res_search.get_json()
    assert len(data_search) == 1
    assert data_search[0]['name'] == 'Midas M32R'

    # Kategorie anlegen & Fremdmaterial mit Standardverleiher-Speicherung hinzufügen
    client.post(f'/events/{ev1.id}/materials/category/create', data={'name': 'FOH'}, follow_redirects=True)
    cat = EventMaterialCategory.query.filter_by(event_id=ev1.id, name='FOH').first()
    client.post(f'/events/{ev1.id}/materials/item/create', data={
        'ownership_type': 'external',
        'name': 'Funkstrecke',
        'category_id': str(cat.id),
        'quantity': '4',
        'unit': 'Stk.',
        'supplier_select': '__custom__',
        'supplier': 'AudioRent AG',
        'save_supplier': '1',
    }, follow_redirects=True)
    assert EventMaterialSupplier.query.filter_by(name='AudioRent AG').first() is not None

    # Kategorie als Vorlage speichern
    res_save_tpl = client.post(f'/events/{ev1.id}/materials/category/{cat.id}/save-template', follow_redirects=True)
    assert res_save_tpl.status_code == 200
    tpl = EventMaterialTemplate.query.filter_by(name='FOH').first()
    assert tpl is not None
    assert len(tpl.items) == 1

    # Vorlage auf ev2 anwenden
    res_apply = client.post(f'/events/{ev2.id}/materials/template/apply', data={'template_id': str(tpl.id)}, follow_redirects=True)
    assert res_apply.status_code == 200
    ev2_items = EventMaterialItem.query.filter_by(event_id=ev2.id).all()
    assert len(ev2_items) == 1
    assert ev2_items[0].name == 'Funkstrecke'
    assert ev2_items[0].supplier == 'AudioRent AG'


def test_overview_inline_autosave_general_and_notes(client, auth_user):
    _login(client)
    ev = Event(name='Inline Overview Event', owner_id=auth_user.id, created_by=auth_user.id)
    db.session.add(ev)
    db.session.commit()

    res = client.post(
        f'/events/{ev.id}/custom-fields/save',
        data={
            'custom_fields_form': '1',
            'default_location': 'Kulturhalle',
            'description': 'Kurzbeschreibung Test',
            'event_notes': 'Wichtige Besonderheit: Lärmschutz ab 22 Uhr',
            'owner_id': str(auth_user.id),
        },
        headers={'X-Requested-With': 'XMLHttpRequest'},
    )
    assert res.status_code == 200
    assert res.get_json()['success'] is True

    db.session.expire_all()
    ev_refreshed = db.session.get(Event, ev.id)
    assert ev_refreshed.default_location == 'Kulturhalle'
    assert ev_refreshed.description == 'Kurzbeschreibung Test'
    assert ev_refreshed.notes == 'Wichtige Besonderheit: Lärmschutz ab 22 Uhr'





