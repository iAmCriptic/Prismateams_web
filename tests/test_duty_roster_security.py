from datetime import date, time

from app import db
from app.blueprints.duty_roster import _parse_float
from app.models.duty_roster import (
    DutyPersonConfig,
    DutyRoster,
    DutyRosterColumn,
    DutyRosterDay,
    DutyRosterEntry,
    DutyTimeEntry,
    ENTRY_TYPE_SHIFT,
    TIME_ENTRY_WORK,
)
from app.models.team import Team, TeamMember
from app.models.user import User
from app.utils.bot_protection import upsert_setting
from app.utils.duty_roster_pdf import generate_duty_roster_pdf
from app.utils.system_settings_cache import invalidate_system_settings_cache


def _login(client, email, password='Secret123!@#'):
    return client.post('/login', data={'email': email, 'password': password}, follow_redirects=False)


def _seed_roster_and_users():
    planner = User(
        email='dr_sec_planner@example.com',
        first_name='Plan',
        last_name='User',
        is_admin=True,
        has_full_access=True,
        is_active=True,
        is_email_confirmed=True,
    )
    planner.set_password('Secret123!@#')

    viewer = User(
        email='dr_sec_viewer@example.com',
        first_name='Public',
        last_name='Viewer',
        is_admin=False,
        has_full_access=True,
        is_active=True,
        is_email_confirmed=True,
    )
    viewer.set_password('Secret123!@#')

    db.session.add_all([planner, viewer])
    db.session.flush()

    team = Team(name='Sec Roster Team')
    db.session.add(team)
    db.session.flush()
    db.session.add(TeamMember(team_id=team.id, user_id=planner.id))
    db.session.add(DutyPersonConfig(
        team_id=team.id,
        user_id=planner.id,
        weekly_hours_soll=40.0,
        vacation_days_total=30.0,
    ))

    roster = DutyRoster(team_id=team.id, year=2026, month=6, title='Juni 2026', is_published=True)
    db.session.add(roster)
    db.session.flush()

    col = DutyRosterColumn(roster_id=roster.id, user_id=planner.id, sort_order=1)
    day = DutyRosterDay(roster_id=roster.id, date=date(2026, 6, 8), weekday='Montag')
    db.session.add_all([col, day])
    db.session.flush()

    db.session.add(DutyRosterEntry(
        day_id=day.id,
        column_id=col.id,
        entry_type=ENTRY_TYPE_SHIFT,
        start_time=time(9, 0),
        end_time=time(17, 30),
    ))
    db.session.add(DutyTimeEntry(
        user_id=planner.id,
        team_id=team.id,
        date=day.date,
        start_time=time(9, 0),
        end_time=time(18, 30),
        entry_type=TIME_ENTRY_WORK,
        note='Geheime Privatnotiz',
    ))
    db.session.commit()
    return planner, viewer, team, roster, day


def test_public_view_hides_private_time_diffs_and_person_stats(app, client):
    with app.app_context():
        planner, viewer, _team, roster, _day = _seed_roster_and_users()
        roster_id = roster.id

    _login(client, 'dr_sec_viewer@example.com')
    pub_resp = client.get(f'/duty-roster/public/{roster_id}')
    assert pub_resp.status_code == 200
    pub_html = pub_resp.get_data(as_text=True)
    assert '9:00' in pub_html
    assert '17:30' in pub_html
    assert 'Geheime Privatnotiz' not in pub_html
    assert 'data-diff-details=' not in pub_html
    assert 'Soll 40.0' not in pub_html
    assert '30.0U' not in pub_html

    client.post('/logout', follow_redirects=False)
    _login(client, 'dr_sec_planner@example.com')
    team_resp = client.get(f'/duty-roster/team/{roster_id}')
    assert team_resp.status_code == 200
    team_html = team_resp.get_data(as_text=True)
    assert 'data-diff-details' in team_html
    assert 'Geheime Privatnotiz' in team_html
    assert 'Soll 40.0' in team_html


def test_public_and_private_endpoints_enforce_module_and_section_guards(app, client):
    with app.app_context():
        planner, viewer, team, roster, _day = _seed_roster_and_users()
        roster_id = roster.id
        entry = DutyTimeEntry(
            user_id=viewer.id,
            team_id=None,
            date=date(2026, 6, 9),
            start_time=time(8, 0),
            end_time=time(12, 0),
            entry_type=TIME_ENTRY_WORK,
        )
        db.session.add(entry)
        db.session.commit()
        entry_id = entry.id

        upsert_setting('modules_allow_public', 'false', 'test')
        upsert_setting('modules_allow_private', 'false', 'test')
        db.session.commit()
        invalidate_system_settings_cache()

    try:
        _login(client, 'dr_sec_viewer@example.com')
        r1 = client.get(f'/duty-roster/public/{roster_id}')
        assert r1.status_code == 302
        r2 = client.get(f'/duty-roster/public/{roster_id}/pdf')
        assert r2.status_code == 302
        r3 = client.post('/duty-roster/private/entry', data={'date': '2026-06-10', 'start_time': '08:00', 'end_time': '12:00'})
        assert r3.status_code == 302
        r4 = client.post(f'/duty-roster/private/entry/{entry_id}/delete')
        assert r4.status_code == 302
        with app.app_context():
            assert db.session.get(DutyTimeEntry, entry_id) is not None
    finally:
        with app.app_context():
            upsert_setting('modules_allow_public', 'true', 'test')
            upsert_setting('modules_allow_private', 'true', 'test')
            db.session.commit()
            invalidate_system_settings_cache()


def test_row_color_validation_and_pdf_fallback(app, client):
    with app.app_context():
        _planner, _viewer, _team, roster, day = _seed_roster_and_users()
        roster_id = roster.id
        day_id = day.id

    client.post('/logout', follow_redirects=False)
    _login(client, 'dr_sec_planner@example.com')
    bad = client.post(
        f'/duty-roster/team/{roster_id}/day/{day_id}',
        data={'row_color': 'url(//evil.com)'},
        headers={'X-Requested-With': 'XMLHttpRequest'},
    )
    assert bad.status_code == 400

    ok = client.post(
        f'/duty-roster/team/{roster_id}/day/{day_id}',
        data={'row_color': '#f4c2c8'},
        headers={'X-Requested-With': 'XMLHttpRequest'},
    )
    assert ok.status_code == 200

    with app.app_context():
        d = db.session.get(DutyRosterDay, day_id)
        assert d.row_color == '#f4c2c8'
        d.row_color = 'not-a-hex-color'
        db.session.commit()
        r = db.session.get(DutyRoster, roster_id)
        buf = generate_duty_roster_pdf(r)
        assert buf.getvalue().startswith(b'%PDF')


def test_parse_float_rejects_nan_and_inf():
    assert _parse_float('nan') is None
    assert _parse_float('inf') is None
    assert _parse_float('-inf') is None
    assert _parse_float('NaN', 0.0) == 0.0
    assert _parse_float('38,5') == 38.5


def test_private_add_entry_rejects_backslash_open_redirect(app, client):
    with app.app_context():
        _seed_roster_and_users()

    _login(client, 'dr_sec_viewer@example.com')
    resp = client.post(
        '/duty-roster/private/entry',
        data={
            'date': '2026-06-10',
            'entry_type': TIME_ENTRY_WORK,
            'start_time': '08:00',
            'end_time': '12:00',
            'next': '/\\evil.com',
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.headers['Location'].endswith('/duty-roster/private')
