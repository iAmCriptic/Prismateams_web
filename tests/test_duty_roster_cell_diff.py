from datetime import date, time

import pytest

from app import db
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
from app.utils.duty_roster import overtime_hours


def _setup_roster_with_entries():
    admin = User(
        email='diff_admin@example.com',
        first_name='Diff',
        last_name='Admin',
        is_admin=True,
        has_full_access=True,
        is_active=True,
        is_email_confirmed=True,
    )
    admin.set_password('Secret123!@#')
    db.session.add(admin)
    db.session.flush()

    team = Team(name='Diff Test Team')
    db.session.add(team)
    db.session.flush()
    db.session.add(TeamMember(team_id=team.id, user_id=admin.id))

    # Intentionally 38.0h (7.6h/day) to verify daily diff & overtime ignore weekly_hours_soll
    db.session.add(DutyPersonConfig(team_id=team.id, user_id=admin.id, weekly_hours_soll=38.0))

    roster = DutyRoster(team_id=team.id, year=2026, month=5, title='Mai 2026', is_published=True)
    db.session.add(roster)
    db.session.flush()

    col = DutyRosterColumn(roster_id=roster.id, user_id=admin.id, sort_order=1)
    db.session.add(col)
    db.session.flush()

    # Planned: 09:00 - 17:30 (8.5h gross - 0.5h break = 8.0h net) on all 4 days
    d1 = DutyRosterDay(roster_id=roster.id, date=date(2026, 5, 4), weekday='Montag')
    d2 = DutyRosterDay(roster_id=roster.id, date=date(2026, 5, 5), weekday='Dienstag')
    d3 = DutyRosterDay(roster_id=roster.id, date=date(2026, 5, 6), weekday='Mittwoch')
    d4 = DutyRosterDay(roster_id=roster.id, date=date(2026, 5, 7), weekday='Donnerstag')
    db.session.add_all([d1, d2, d3, d4])
    db.session.flush()

    for d in (d1, d2, d3, d4):
        db.session.add(DutyRosterEntry(
            day_id=d.id, column_id=col.id, entry_type=ENTRY_TYPE_SHIFT,
            start_time=time(9, 0), end_time=time(17, 30),
        ))

    # Actual work time logged for d1 (exact 8.0h -> 0), d2 (9.5h -> +1:30), d3 (6.5h -> -1:30).
    # d4 has NO DutyTimeEntry -> must NOT show +0:24!
    db.session.add_all([
        DutyTimeEntry(
            user_id=admin.id, team_id=team.id, date=d1.date,
            start_time=time(9, 0), end_time=time(17, 30), entry_type=TIME_ENTRY_WORK,
        ),
        DutyTimeEntry(
            user_id=admin.id, team_id=team.id, date=d2.date,
            start_time=time(9, 0), end_time=time(19, 15), entry_type=TIME_ENTRY_WORK,
        ),
        DutyTimeEntry(
            user_id=admin.id, team_id=team.id, date=d3.date,
            start_time=time(9, 0), end_time=time(16, 0), entry_type=TIME_ENTRY_WORK,
        ),
    ])
    db.session.commit()
    return roster.id, col.id, d1.id, team.id, admin.id


def test_roster_view_renders_compact_daily_diffs_against_plan(client, app):
    with app.app_context():
        roster_id, col_id, day1_id, team_id, admin_id = _setup_roster_with_entries()
        # d4 is planned but unlogged -> incomplete week uses interim Dienstplan diff (0 + 1.5 - 1.5 = 0.0)
        assert overtime_hours(admin_id, 38.0, date(2026, 5, 1), date(2026, 5, 31), team_id=team_id) == pytest.approx(0.0)
        assert overtime_hours(admin_id, None, date(2026, 5, 1), date(2026, 5, 31), team_id=team_id) is None

    client.post('/login', data={'email': 'diff_admin@example.com', 'password': 'Secret123!@#'})

    resp = client.get(f'/duty-roster/team/{roster_id}')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    assert 'duty-diff-pill--zero' in html
    assert 'duty-diff-pill--pos' in html
    assert 'duty-diff-pill--neg' in html
    assert '>0</button>' in html
    assert '>+1:30</button>' in html
    assert '>-1:30</button>' in html
    assert '+0:24' not in html

    # Updating planned shift on d1 (8.0h actual vs 7.0h planned -> +1:00)
    upd = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': day1_id, 'column_id': col_id, 'value': '9:00-16:30'},
    )
    assert upd.status_code == 200
    data = upd.get_json()
    assert data['ok'] is True
    assert data['cell_diff']['sign'] == '+'
    assert data['cell_diff']['hours'] == 1
    assert data['cell_diff_details']['ist_hours'] == pytest.approx(8.0)
    assert len(data['cell_diff_details']['actual']) == 1
    assert data['cell_diff']['minutes'] == 0
