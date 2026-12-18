"""Tests for Duty Roster private view: auto-breaks, overview KPIs, and team filtering."""

from __future__ import annotations

from datetime import date, time, timedelta

import pytest

from app import db
from app.models.duty_roster import (
    DutyPersonConfig,
    DutyPrivatePreference,
    DutyRoster,
    DutyRosterColumn,
    DutyRosterDay,
    DutyRosterEntry,
    DutyTimeEntry,
    ENTRY_TYPE_OVERTIME_REDUCTION,
    ENTRY_TYPE_SHIFT,
    ENTRY_TYPE_VACATION,
    TIME_ENTRY_SICK,
    TIME_ENTRY_VACATION,
    TIME_ENTRY_WORK,
    calculate_auto_break_minutes,
)
from app.models.team import Team, TeamMember
from app.models.user import User
from app.utils.duty_roster import (
    is_half_day_vacation_holiday,
    overtime_hours,
    parse_cell_value,
    person_stats_for_team,
    signed_hours_minutes_parts,
    work_hours_ist,
)


def _create_user(email: str) -> User:
    user = User(
        email=email,
        first_name='Clara',
        last_name='Muster',
        is_admin=False,
        has_full_access=True,
        is_active=True,
        is_email_confirmed=True,
    )
    user.set_password('Secret123!@#')
    db.session.add(user)
    db.session.commit()
    return user


def _login(client, email: str, password: str = 'Secret123!@#'):
    return client.post('/login', data={'email': email, 'password': password}, follow_redirects=False)


def test_calculate_auto_break_thresholds():
    assert calculate_auto_break_minutes(0.0) == 0
    assert calculate_auto_break_minutes(5.99) == 0
    assert calculate_auto_break_minutes(6.0) == 30
    assert calculate_auto_break_minutes(8.5) == 30
    assert calculate_auto_break_minutes(8.99) == 30
    assert calculate_auto_break_minutes(9.0) == 45
    assert calculate_auto_break_minutes(10.5) == 45


def test_time_entry_auto_break_net_duration():
    # Under 6h -> no break
    short = DutyTimeEntry(
        user_id=1,
        date=date(2026, 5, 10),
        start_time=time(8, 0),
        end_time=time(13, 30),
        entry_type=TIME_ENTRY_WORK,
    )
    assert short.gross_duration_hours() == pytest.approx(5.5)
    assert short.break_minutes() == 0
    assert short.duration_hours() == pytest.approx(5.5)

    # Exactly 6h -> 30 min break -> 5.5h net
    six_h = DutyTimeEntry(
        user_id=1,
        date=date(2026, 5, 10),
        start_time=time(8, 0),
        end_time=time(14, 0),
        entry_type=TIME_ENTRY_WORK,
    )
    assert six_h.gross_duration_hours() == pytest.approx(6.0)
    assert six_h.break_minutes() == 30
    assert six_h.duration_hours() == pytest.approx(5.5)

    # 8.5h gross -> 30 min break -> 8.0h net
    regular = DutyTimeEntry(
        user_id=1,
        date=date(2026, 5, 10),
        start_time=time(8, 0),
        end_time=time(16, 30),
        entry_type=TIME_ENTRY_WORK,
    )
    assert regular.gross_duration_hours() == pytest.approx(8.5)
    assert regular.break_minutes() == 30
    assert regular.duration_hours() == pytest.approx(8.0)

    # Exactly 9h gross -> 45 min break -> 8.25h net
    nine_h = DutyTimeEntry(
        user_id=1,
        date=date(2026, 5, 10),
        start_time=time(8, 0),
        end_time=time(17, 0),
        entry_type=TIME_ENTRY_WORK,
    )
    assert nine_h.gross_duration_hours() == pytest.approx(9.0)
    assert nine_h.break_minutes() == 45
    assert nine_h.duration_hours() == pytest.approx(8.25)

    # Overnight 9h gross -> 45 min break -> 8.25h net
    overnight = DutyTimeEntry(
        user_id=1,
        date=date(2026, 5, 10),
        start_time=time(22, 0),
        end_time=time(7, 0),
        ends_next_day=True,
        entry_type=TIME_ENTRY_WORK,
    )
    assert overnight.gross_duration_hours() == pytest.approx(9.0)
    assert overnight.break_minutes() == 45
    assert overnight.duration_hours() == pytest.approx(8.25)

    # Sick / vacation -> 0h and 0 break
    sick = DutyTimeEntry(user_id=1, date=date(2026, 5, 10), entry_type=TIME_ENTRY_SICK)
    vac = DutyTimeEntry(user_id=1, date=date(2026, 5, 10), entry_type=TIME_ENTRY_VACATION)
    assert sick.break_minutes() == 0 and sick.duration_hours() == 0.0
    assert vac.break_minutes() == 0 and vac.duration_hours() == 0.0


def test_overtime_and_worked_hours_use_auto_break(app):
    with app.app_context():
        user = _create_user('overtime_break@example.com')
        team = Team(name='Technik')
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=user.id))
        db.session.add(DutyPersonConfig(
            team_id=team.id,
            user_id=user.id,
            weekly_hours_soll=40.0,  # 8h/day
            vacation_days_total=30.0,
            vacation_days_used=6.0,
        ))

        today = date.today()
        # Day 1: 08:00-16:30 (8.5h gross -> 8.0h net -> 0.0h overtime)
        db.session.add(DutyTimeEntry(
            user_id=user.id,
            team_id=team.id,
            date=date(today.year, 1, 5),
            start_time=time(8, 0),
            end_time=time(16, 30),
            entry_type=TIME_ENTRY_WORK,
        ))
        # Day 2: 08:00-17:00 (9.0h gross -> 8.25h net -> +0.25h overtime)
        db.session.add(DutyTimeEntry(
            user_id=user.id,
            team_id=team.id,
            date=date(today.year, 1, 6),
            start_time=time(8, 0),
            end_time=time(17, 0),
            entry_type=TIME_ENTRY_WORK,
        ))
        # Day 3: split shift 08:00-12:00 + 12:30-16:30 (4h + 4h = 8.0h net, no double deduction -> 0.0h overtime)
        db.session.add(DutyTimeEntry(
            user_id=user.id,
            team_id=team.id,
            date=date(today.year, 1, 7),
            start_time=time(8, 0),
            end_time=time(12, 0),
            entry_type=TIME_ENTRY_WORK,
        ))
        db.session.add(DutyTimeEntry(
            user_id=user.id,
            team_id=team.id,
            date=date(today.year, 1, 7),
            start_time=time(12, 30),
            end_time=time(16, 30),
            entry_type=TIME_ENTRY_WORK,
        ))
        # Previous year entry: 5h (no break)
        db.session.add(DutyTimeEntry(
            user_id=user.id,
            team_id=team.id,
            date=date(today.year - 1, 12, 15),
            start_time=time(8, 0),
            end_time=time(13, 0),
            entry_type=TIME_ENTRY_WORK,
        ))
        db.session.commit()

        ot = overtime_hours(
            user.id,
            40.0,
            date(today.year, 1, 1),
            date(today.year, 12, 31),
            team_id=team.id,
        )
        assert ot == pytest.approx(0.25)  # Incomplete week (3 of 5 days): interim vs daily Soll (0 + 0.25 + 0)

        total_all = work_hours_ist(user.id, team_id=team.id)
        assert total_all == pytest.approx(29.25)  # 8.0 + 8.25 + 8.0 + 5.0

        stats = person_stats_for_team(team.id, user.id, ref_date=date(today.year, 1, 20))
        assert stats['overtime_ytd'] == pytest.approx(0.25)
        assert stats['ist_year'] == pytest.approx(24.25)
        assert stats['ist_total'] == pytest.approx(29.25)
        assert stats['vacation_days_remaining'] == pytest.approx(24.0)


def test_private_view_overview_and_team_filter_preferences(client, app):
    with app.app_context():
        user = _create_user('private_filter@example.com')
        team_a = Team(name='Alpha Dienst')
        team_b = Team(name='Beta Verwaltung')
        team_foreign = Team(name='Gamma Fremd')
        db.session.add_all([team_a, team_b, team_foreign])
        db.session.flush()

        db.session.add_all([
            TeamMember(team_id=team_a.id, user_id=user.id),
            TeamMember(team_id=team_b.id, user_id=user.id),
        ])
        db.session.add(DutyPersonConfig(
            team_id=team_a.id,
            user_id=user.id,
            weekly_hours_soll=40.0,
            vacation_days_total=28.0,
            vacation_days_used=8.0,
        ))
        db.session.add(DutyPersonConfig(
            team_id=team_b.id,
            user_id=user.id,
            weekly_hours_soll=20.0,
            vacation_days_total=10.0,
            vacation_days_used=2.0,
        ))

        today = date.today()
        # Planned shifts in Team A and Team B
        for team_obj, label_note, s_t, e_t in [
            (team_a, 'Alpha-Event', time(9, 0), time(17, 30)),
            (team_b, 'Beta-Event', time(10, 0), time(14, 0)),
        ]:
            roster = DutyRoster(team_id=team_obj.id, year=today.year, month=today.month, is_published=True)
            db.session.add(roster)
            db.session.flush()
            day = DutyRosterDay(roster_id=roster.id, date=today, whats_happening=label_note)
            col = DutyRosterColumn(roster_id=roster.id, user_id=user.id, sort_order=0, show_in_plan=True)
            db.session.add_all([day, col])
            db.session.flush()
            db.session.add(DutyRosterEntry(
                day_id=day.id,
                column_id=col.id,
                start_time=s_t,
                end_time=e_t,
                entry_type=ENTRY_TYPE_SHIFT,
            ))

        # Time entries in Team A (9h gross -> 8.25h net, +0.25h OT) and Team B (5h gross -> 5.0h net, +1.0h OT)
        db.session.add(DutyTimeEntry(
            user_id=user.id,
            team_id=team_a.id,
            date=today,
            start_time=time(8, 0),
            end_time=time(17, 0),
            entry_type=TIME_ENTRY_WORK,
            note='Alpha-Arbeit',
        ))
        db.session.add(DutyTimeEntry(
            user_id=user.id,
            team_id=team_b.id,
            date=today,
            start_time=time(10, 0),
            end_time=time(15, 0),
            entry_type=TIME_ENTRY_WORK,
            note='Beta-Arbeit',
        ))
        db.session.commit()

        user_id = user.id
        team_a_id = team_a.id
        team_b_id = team_b.id
        team_foreign_id = team_foreign.id

    _login(client, 'private_filter@example.com')

    # Default: both teams visible (worked = 8.25 + 5.0 = 13.25h, vac remaining = 20 + 8 = 28)
    resp = client.get('/duty-roster/private')
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'Alpha-Event' in body
    assert 'Beta-Event' in body
    assert 'Alpha-Arbeit' in body
    assert 'Beta-Arbeit' in body
    assert '13.25h' in body
    assert '28' in body
    assert '45' in body  # 45 min break badge shown

    # Filter to Team A only (also attempt foreign team injection -> must be ignored)
    resp_save = client.post(
        '/duty-roster/private/preferences',
        data={
            'team_filter_mode': 'custom',
            'team_ids': [str(team_a_id), str(team_foreign_id)],
        },
        follow_redirects=True,
    )
    assert resp_save.status_code == 200
    body_filtered = resp_save.get_data(as_text=True)
    assert 'Alpha-Event' in body_filtered
    assert 'Beta-Event' not in body_filtered
    assert 'Alpha-Arbeit' in body_filtered
    assert 'Beta-Arbeit' not in body_filtered
    assert '8.25h' in body_filtered
    assert '+0.25h' in body_filtered
    assert 'Woche offen' in body_filtered
    assert '20' in body_filtered  # Team A remaining vacation only (28 - 8)

    with app.app_context():
        pref = DutyPrivatePreference.query.filter_by(user_id=user_id).first()
        assert pref is not None
        assert pref.get_visible_team_ids() == [team_a_id]

    # Adding an entry without explicit team_id while filtered to 1 team defaults to that team
    resp_add = client.post(
        '/duty-roster/private/entry',
        data={
            'date': today.isoformat(),
            'entry_type': 'work',
            'start_time': '08:00',
            'end_time': '14:00',  # 6.0h gross -> 5.5h net (30 min break)
            'note': 'Auto-Team-Eintrag',
        },
        follow_redirects=True,
    )
    assert resp_add.status_code == 200
    with app.app_context():
        newest = DutyTimeEntry.query.filter_by(user_id=user_id, note='Auto-Team-Eintrag').first()
        assert newest is not None
        assert newest.team_id == team_a_id
        assert newest.break_minutes() == 30
        assert newest.duration_hours() == pytest.approx(5.5)

    # Reset back to all teams
    resp_all = client.post(
        '/duty-roster/private/preferences',
        data={'team_filter_mode': 'all'},
        follow_redirects=True,
    )
    assert resp_all.status_code == 200
    body_all = resp_all.get_data(as_text=True)
    assert 'Alpha-Event' in body_all
    assert 'Beta-Event' in body_all
    with app.app_context():
        pref = DutyPrivatePreference.query.filter_by(user_id=user_id).first()
        assert pref is not None
        assert pref.get_visible_team_ids() is None
        assert team_b_id != team_a_id


def test_signed_hours_minutes_parts():
    assert signed_hours_minutes_parts(0.25) == {
        'sign': '+', 'hours': 0, 'minutes': 15, 'total_minutes': 15, 'diff_hours': 0.25,
    }
    assert signed_hours_minutes_parts(-1.5) == {
        'sign': '-', 'hours': 1, 'minutes': 30, 'total_minutes': -90, 'diff_hours': -1.5,
    }
    assert signed_hours_minutes_parts(2.0) == {
        'sign': '+', 'hours': 2, 'minutes': 0, 'total_minutes': 120, 'diff_hours': 2.0,
    }
    assert signed_hours_minutes_parts(0.0) == {
        'sign': '0', 'hours': 0, 'minutes': 0, 'total_minutes': 0, 'diff_hours': 0.0,
    }


def test_private_view_displays_daily_difference_pills(client, app):
    with app.app_context():
        user = _create_user('daily_diff_ui@example.com')
        team = Team(name='Diff Team')
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=user.id))
        db.session.add(DutyPersonConfig(
            team_id=team.id,
            user_id=user.id,
            weekly_hours_soll=40.0,  # 8h/day
        ))

        today = date.today()
        # Positive diff: 08:00-17:00 = 9h gross -> 8.25h net -> +15 Min.
        db.session.add(DutyTimeEntry(
            user_id=user.id,
            team_id=team.id,
            date=today,
            start_time=time(8, 0),
            end_time=time(17, 0),
            entry_type=TIME_ENTRY_WORK,
        ))
        # Negative diff: 08:00-15:00 = 7h gross -> 6.5h net -> -1 Std. 30 Min.
        db.session.add(DutyTimeEntry(
            user_id=user.id,
            team_id=team.id,
            date=date(today.year, 1, 2),
            start_time=time(8, 0),
            end_time=time(15, 0),
            entry_type=TIME_ENTRY_WORK,
        ))
        # Exact zero diff: 08:00-16:30 = 8.5h gross -> 8.0h net -> ±0 Min.
        db.session.add(DutyTimeEntry(
            user_id=user.id,
            team_id=team.id,
            date=date(today.year, 1, 3),
            start_time=time(8, 0),
            end_time=time(16, 30),
            entry_type=TIME_ENTRY_WORK,
        ))
        # Split shift on one day: 08:00-12:00 (4h) + 12:30-17:00 (4.5h) -> 8.5h -> +30 Min.
        db.session.add(DutyTimeEntry(
            user_id=user.id,
            team_id=team.id,
            date=date(today.year, 1, 4),
            start_time=time(8, 0),
            end_time=time(12, 0),
            entry_type=TIME_ENTRY_WORK,
        ))
        db.session.add(DutyTimeEntry(
            user_id=user.id,
            team_id=team.id,
            date=date(today.year, 1, 4),
            start_time=time(12, 30),
            end_time=time(17, 0),
            entry_type=TIME_ENTRY_WORK,
        ))
        db.session.commit()

    _login(client, 'daily_diff_ui@example.com')

    resp = client.get('/duty-roster/private')
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert '+15 Min.' in body
    assert '−1 Std. 30 Min.' in body
    assert '±0 Min.' in body
    assert '+30 Min.' in body
    assert 'duty-diff-pill--pos' in body
    assert 'duty-diff-pill--neg' in body
    assert 'duty-diff-pill--zero' in body


def test_parse_cell_value_overtime_reduction_and_half_vacation():
    # Überstundenabbau -(stdanzahl)
    for raw, expected_h in [('-4', 4.0), ('- 2,5', 2.5), ('-8.5h', 8.5), ('-3 std', 3.0)]:
        parsed = parse_cell_value(raw)
        assert parsed['entry_type'] == ENTRY_TYPE_OVERTIME_REDUCTION
        assert parsed['label'] == 'ÜA'
        assert parsed['hours_value'] == pytest.approx(expected_h)

    # Halber Urlaubstag explizit
    for raw in ('0.5U', '0,5U', '0,5 URLAUB', '1/2 U', 'HALBER URLAUB', '½U'):
        parsed = parse_cell_value(raw, day_date=date(2026, 6, 15))
        assert parsed['entry_type'] == ENTRY_TYPE_VACATION
        assert parsed['label'] == '0,5 URLAUB'
        assert parsed['hours_value'] == pytest.approx(0.5)

    # Normaler Tag -> 1.0 Urlaubstag
    full = parse_cell_value('URLAUB', day_date=date(2026, 6, 15))
    assert full['entry_type'] == ENTRY_TYPE_VACATION
    assert full['label'] == 'URLAUB'
    assert full['hours_value'] == pytest.approx(1.0)

    # Heiligabend (24.12.) und Silvester (31.12.) -> automatisch 0.5 Urlaubstag
    assert is_half_day_vacation_holiday(date(2026, 12, 24)) is True
    assert is_half_day_vacation_holiday(date(2026, 12, 31)) is True
    assert is_half_day_vacation_holiday(date(2026, 12, 25)) is False
    for holiday in (date(2026, 12, 24), date(2026, 12, 31)):
        p_hol = parse_cell_value('URLAUB', day_date=holiday)
        assert p_hol['entry_type'] == ENTRY_TYPE_VACATION
        assert p_hol['label'] == '0,5 URLAUB'
        assert p_hol['hours_value'] == pytest.approx(0.5)


def test_roster_cell_overtime_reduction_and_half_vacation_integration(client, app):
    with app.app_context():
        planner = User(
            email='planner_special@example.com',
            first_name='Plan',
            last_name='Chef',
            is_admin=True,
            has_full_access=True,
            is_active=True,
            is_email_confirmed=True,
        )
        planner.set_password('Secret123!@#')
        db.session.add(planner)
        db.session.flush()

        team = Team(name='Feiertag Team', leader_id=planner.id)
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=planner.id))
        db.session.add(DutyPersonConfig(
            team_id=team.id,
            user_id=planner.id,
            weekly_hours_soll=40.0,
            vacation_days_total=30.0,
            vacation_days_used=0.0,
        ))

        today = date.today()
        # 10h gross -> 9.25h net (45m break) -> +1.25h overtime on day 1 of current year
        db.session.add(DutyTimeEntry(
            user_id=planner.id,
            team_id=team.id,
            date=date(today.year, 1, 10),
            start_time=time(7, 0),
            end_time=time(17, 0),
            entry_type=TIME_ENTRY_WORK,
        ))

        roster = DutyRoster(team_id=team.id, year=today.year, month=12, is_published=False)
        db.session.add(roster)
        db.session.flush()
        day_reg = DutyRosterDay(roster_id=roster.id, date=date(today.year, 12, 10))
        day_xmas = DutyRosterDay(roster_id=roster.id, date=date(today.year, 12, 24))
        day_nye = DutyRosterDay(roster_id=roster.id, date=date(today.year, 12, 31))
        col = DutyRosterColumn(roster_id=roster.id, user_id=planner.id, sort_order=0, show_in_plan=True)
        db.session.add_all([day_reg, day_xmas, day_nye, col])
        db.session.commit()

        roster_id = roster.id
        col_id = col.id
        day_reg_id = day_reg.id
        day_xmas_id = day_xmas.id
        day_nye_id = day_nye.id
        team_id = team.id
        planner_id = planner.id

    _login(client, 'planner_special@example.com')

    # 1. Enter -4 (ÜA) on Dec 10 -> displays ÜA; interim: +1.25h (Jan) - 4.0h (ÜA) = -2.75h
    r1 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': day_reg_id, 'column_id': col_id, 'value': '-4'},
    )
    assert r1.status_code == 200
    j1 = r1.get_json()
    assert j1['ok'] is True
    assert j1['display'] == 'ÜA'
    assert j1['overtime_ytd'] == pytest.approx(-2.75)

    # 2. Enter URLAUB on Dec 24 and Dec 31 -> each counts as 0.5 day (30 - 0.5 - 0.5 = 29.0)
    r2 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': day_xmas_id, 'column_id': col_id, 'value': 'URLAUB'},
    )
    assert r2.status_code == 200
    j2 = r2.get_json()
    assert j2['display'] == '0,5 URLAUB'
    assert j2['vacation_remaining'] == pytest.approx(29.5)

    r3 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': day_nye_id, 'column_id': col_id, 'value': 'URLAUB'},
    )
    assert r3.status_code == 200
    j3 = r3.get_json()
    assert j3['display'] == '0,5 URLAUB'
    assert j3['vacation_remaining'] == pytest.approx(29.0)

    # 3. Replace ÜA on Dec 10 with 0,5U -> interim overtime restored to +1.25h, vacation_remaining = 28.5
    r4 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': day_reg_id, 'column_id': col_id, 'value': '0,5U'},
    )
    assert r4.status_code == 200
    j4 = r4.get_json()
    assert j4['display'] == '0,5 URLAUB'
    assert j4['overtime_ytd'] == pytest.approx(1.25)
    assert j4['vacation_remaining'] == pytest.approx(28.5)

    with app.app_context():
        cfg = DutyPersonConfig.query.filter_by(team_id=team_id, user_id=planner_id).first()
        assert cfg.vacation_days_used == pytest.approx(1.5)


def test_roster_shift_auto_break_in_kw_hours(client, app):
    with app.app_context():
        planner = User(
            email='planner_break@example.com',
            first_name='Break',
            last_name='Tester',
            is_admin=True,
            has_full_access=True,
            is_active=True,
            is_email_confirmed=True,
        )
        planner.set_password('Secret123!@#')
        db.session.add(planner)
        db.session.flush()

        team = Team(name='Pausen Team', leader_id=planner.id)
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=planner.id))

        roster = DutyRoster(team_id=team.id, year=2026, month=6, is_published=False)
        db.session.add(roster)
        db.session.flush()
        d1 = DutyRosterDay(roster_id=roster.id, date=date(2026, 6, 8))   # Montag KW 24
        d2 = DutyRosterDay(roster_id=roster.id, date=date(2026, 6, 9))   # Dienstag KW 24
        d3 = DutyRosterDay(roster_id=roster.id, date=date(2026, 6, 10))  # Mittwoch KW 24
        col = DutyRosterColumn(roster_id=roster.id, user_id=planner.id, sort_order=0, show_in_plan=True)
        db.session.add_all([d1, d2, d3, col])
        db.session.commit()

        roster_id = roster.id
        col_id = col.id
        d1_id, d2_id, d3_id = d1.id, d2.id, d3.id

    _login(client, 'planner_break@example.com')

    # 8:00-14:00 = 6.0h gross -> 30m break -> 5.5h net
    r1 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': d1_id, 'column_id': col_id, 'value': '8-14'},
    )
    assert r1.status_code == 200
    assert r1.get_json()['week_hours'] == pytest.approx(5.5)

    # 8:00-17:00 = 9.0h gross -> 45m break -> 8.25h net (5.5 + 8.25 = 13.75h)
    r2 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': d2_id, 'column_id': col_id, 'value': '8-17'},
    )
    assert r2.status_code == 200
    assert r2.get_json()['week_hours'] == pytest.approx(13.75)

    # 8:00-13:00 = 5.0h gross -> 0m break -> 5.0h net (13.75 + 5.0 = 18.75h)
    r3 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': d3_id, 'column_id': col_id, 'value': '8-13'},
    )
    assert r3.status_code == 200
    assert r3.get_json()['week_hours'] == pytest.approx(18.75)


def test_team_roster_displays_daily_plus_minus_diff_per_day(client, app):
    with app.app_context():
        planner = User(
            email='planner_team_diff@example.com',
            first_name='Team',
            last_name='Diff',
            is_admin=True,
            has_full_access=True,
            is_active=True,
            is_email_confirmed=True,
        )
        planner.set_password('Secret123!@#')
        db.session.add(planner)
        db.session.flush()

        team = Team(name='Team Diff', leader_id=planner.id)
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=planner.id))
        db.session.add(DutyPersonConfig(
            team_id=team.id,
            user_id=planner.id,
            weekly_hours_soll=40.0,  # 8h/day
        ))

        roster = DutyRoster(team_id=team.id, year=2026, month=7, is_published=True)
        db.session.add(roster)
        db.session.flush()
        d1 = DutyRosterDay(roster_id=roster.id, date=date(2026, 7, 6))
        d2 = DutyRosterDay(roster_id=roster.id, date=date(2026, 7, 7))
        d3 = DutyRosterDay(roster_id=roster.id, date=date(2026, 7, 8))
        col = DutyRosterColumn(roster_id=roster.id, user_id=planner.id, sort_order=0, show_in_plan=True)
        db.session.add_all([d1, d2, d3, col])
        db.session.flush()
        # Log actual work time for d1 (9.25h net vs 8.25h planned -> +1:00)
        # and d2 (6.5h net vs 8.0h planned -> -1:30)
        db.session.add_all([
            DutyTimeEntry(
                user_id=planner.id, team_id=team.id, date=d1.date,
                start_time=time(8, 0), end_time=time(18, 0), entry_type=TIME_ENTRY_WORK,
            ),
            DutyTimeEntry(
                user_id=planner.id, team_id=team.id, date=d2.date,
                start_time=time(8, 0), end_time=time(15, 0), entry_type=TIME_ENTRY_WORK,
            ),
        ])
        db.session.commit()

        roster_id = roster.id
        col_id = col.id
        d1_id, d2_id, d3_id = d1.id, d2.id, d3.id

    _login(client, 'planner_team_diff@example.com')

    # d1: planned 8-17 (8.25h net), actual 8-18 (9.25h net) -> +1:00
    r1 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': d1_id, 'column_id': col_id, 'value': '8-17'},
    )
    assert r1.status_code == 200
    assert r1.get_json()['cell_diff'] == {
        'sign': '+', 'hours': 1, 'minutes': 0, 'total_minutes': 60, 'diff_hours': 1.0,
    }

    # d2: planned 8-16:30 (8.0h net), actual 8-15 (6.5h net) -> -1:30
    r2 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': d2_id, 'column_id': col_id, 'value': '8-16:30'},
    )
    assert r2.status_code == 200
    assert r2.get_json()['cell_diff'] == {
        'sign': '-', 'hours': 1, 'minutes': 30, 'total_minutes': -90, 'diff_hours': -1.5,
    }

    # d3: -4 (ÜA -> -4:00)
    r3 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': d3_id, 'column_id': col_id, 'value': '-4'},
    )
    assert r3.status_code == 200
    assert r3.get_json()['cell_diff'] == {
        'sign': '-', 'hours': 4, 'minutes': 0, 'total_minutes': -240, 'diff_hours': -4.0,
    }

    for mode in ('edit', 'view'):
        resp = client.get(f'/duty-roster/team/{roster_id}?mode={mode}')
        assert resp.status_code == 200
        body = resp.get_data(as_text=True)
        assert '+1:00' in body
        assert '-1:30' in body
        assert '-4:00' in body
        assert 'duty-diff-pill--table' in body


def test_yearly_vacation_management_and_carryover_in_settings(client, app):
    from app.models.duty_roster import DutyPersonVacationYear

    with app.app_context():
        planner = User(
            email='planner_vacyear@example.com',
            first_name='Urlaub',
            last_name='Planer',
            is_admin=True,
            has_full_access=True,
            is_active=True,
            is_email_confirmed=True,
        )
        planner.set_password('Secret123!@#')
        db.session.add(planner)
        db.session.flush()

        team = Team(name='Urlaub Team', leader_id=planner.id)
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=planner.id))
        db.session.commit()

        team_id = team.id
        user_id = planner.id

    _login(client, 'planner_vacyear@example.com')

    # 1. Save 2025 vacation: 30 total + 2 carryover - 27 used = 5 remaining
    r_2025 = client.post(
        f'/duty-roster/team/{team_id}/settings',
        data={
            'action': 'save_vacation',
            'year': '2025',
            f'user_{user_id}_vac_total': '30',
            f'user_{user_id}_vac_carryover': '2',
            f'user_{user_id}_vac_used': '27',
        },
        follow_redirects=True,
    )
    assert r_2025.status_code == 200
    body_2025 = r_2025.get_data(as_text=True)
    assert 'Resturlaub aus 2024' in body_2025
    assert 'Urlaubstage gesamt (2025)' in body_2025

    with app.app_context():
        row_2025 = DutyPersonVacationYear.query.filter_by(
            team_id=team_id, user_id=user_id, year=2025
        ).first()
        assert row_2025 is not None
        assert row_2025.vacation_days_total == pytest.approx(30.0)
        assert row_2025.vacation_days_carryover == pytest.approx(2.0)
        assert row_2025.vacation_days_used == pytest.approx(27.0)
        assert row_2025.vacation_days_available == pytest.approx(32.0)
        assert row_2025.vacation_days_remaining == pytest.approx(5.0)

    # 2. Switch to 2026: see previous-year hint and apply carryover from 2025 (5 days)
    r_get_2026 = client.get(f'/duty-roster/team/{team_id}/settings?year=2026')
    assert r_get_2026.status_code == 200
    html_2026 = r_get_2026.get_data(as_text=True)
    assert 'Resturlaub aus 2025' in html_2026
    assert 'Resturlaub aus 2025 übernehmen' in html_2026

    r_carry = client.post(
        f'/duty-roster/team/{team_id}/settings',
        data={'action': 'carryover_from_prev_year', 'year': '2026'},
        follow_redirects=True,
    )
    assert r_carry.status_code == 200

    with app.app_context():
        row_2026 = DutyPersonVacationYear.query.filter_by(
            team_id=team_id, user_id=user_id, year=2026
        ).first()
        assert row_2026 is not None
        assert row_2026.vacation_days_total == pytest.approx(30.0)
        assert row_2026.vacation_days_carryover == pytest.approx(5.0)
        assert row_2026.vacation_days_available == pytest.approx(35.0)
        assert row_2026.vacation_days_remaining == pytest.approx(35.0)

    # 3. Save 2026 entitlement (28 total + 5 carryover - 3.5 used = 29.5 remaining) without affecting 2025
    r_save_2026 = client.post(
        f'/duty-roster/team/{team_id}/settings',
        data={
            'action': 'save_vacation',
            'year': '2026',
            f'user_{user_id}_vac_total': '28',
            f'user_{user_id}_vac_carryover': '5',
            f'user_{user_id}_vac_used': '3.5',
        },
        follow_redirects=True,
    )
    assert r_save_2026.status_code == 200

    with app.app_context():
        st_2025 = person_stats_for_team(team_id, user_id, date(2025, 6, 1))
        st_2026 = person_stats_for_team(team_id, user_id, date(2026, 6, 1))
        assert st_2025['vacation_days_remaining'] == pytest.approx(5.0)
        assert st_2026['vacation_days_available'] == pytest.approx(33.0)
        assert st_2026['vacation_days_carryover'] == pytest.approx(5.0)
        assert st_2026['vacation_days_remaining'] == pytest.approx(29.5)


def test_roster_cell_vacation_isolated_per_calendar_year(client, app):
    from app.models.duty_roster import DutyPersonVacationYear

    with app.app_context():
        planner = User(
            email='planner_vacyear_cell@example.com',
            first_name='Cell',
            last_name='Year',
            is_admin=True,
            has_full_access=True,
            is_active=True,
            is_email_confirmed=True,
        )
        planner.set_password('Secret123!@#')
        db.session.add(planner)
        db.session.flush()

        team = Team(name='Jahreswechsel Team', leader_id=planner.id)
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=planner.id))
        db.session.add(DutyPersonConfig(team_id=team.id, user_id=planner.id, weekly_hours_soll=40.0))
        db.session.add_all([
            DutyPersonVacationYear(
                team_id=team.id, user_id=planner.id, year=2026,
                vacation_days_total=30.0, vacation_days_carryover=2.0, vacation_days_used=10.0,
            ),
            DutyPersonVacationYear(
                team_id=team.id, user_id=planner.id, year=2027,
                vacation_days_total=30.0, vacation_days_carryover=4.0, vacation_days_used=0.0,
            ),
        ])

        roster_2027 = DutyRoster(team_id=team.id, year=2027, month=1, is_published=False)
        db.session.add(roster_2027)
        db.session.flush()
        # Boundary day in Jan 2027 roster belonging to Dec 31, 2026 + regular day Jan 4, 2027
        d_boundary_2026 = DutyRosterDay(roster_id=roster_2027.id, date=date(2026, 12, 31))
        d_jan_2027 = DutyRosterDay(roster_id=roster_2027.id, date=date(2027, 1, 4))
        col = DutyRosterColumn(roster_id=roster_2027.id, user_id=planner.id, sort_order=0, show_in_plan=True)
        db.session.add_all([d_boundary_2026, d_jan_2027, col])
        db.session.commit()

        roster_id = roster_2027.id
        col_id = col.id
        d26_id = d_boundary_2026.id
        d27_id = d_jan_2027.id
        team_id = team.id
        user_id = planner.id

    _login(client, 'planner_vacyear_cell@example.com')

    # Enter URLAUB on Jan 4, 2027 -> deducts 1.0 from 2027 (30 + 4 - 1 = 33.0), leaves 2026 untouched
    r1 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': d27_id, 'column_id': col_id, 'value': 'URLAUB'},
    )
    assert r1.status_code == 200
    assert r1.get_json()['vacation_remaining'] == pytest.approx(33.0)

    # Enter URLAUB on boundary day Dec 31, 2026 -> deducts 0.5 from 2026 (NYE rule), 2027 pill stays 33.0
    r2 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': d26_id, 'column_id': col_id, 'value': 'URLAUB'},
    )
    assert r2.status_code == 200
    assert r2.get_json()['vacation_remaining'] == pytest.approx(33.0)

    with app.app_context():
        v26 = DutyPersonVacationYear.query.filter_by(team_id=team_id, user_id=user_id, year=2026).first()
        v27 = DutyPersonVacationYear.query.filter_by(team_id=team_id, user_id=user_id, year=2027).first()
        assert v26.vacation_days_used == pytest.approx(10.5)
        assert v26.vacation_days_remaining == pytest.approx(21.5)
        assert v27.vacation_days_used == pytest.approx(1.0)
        assert v27.vacation_days_remaining == pytest.approx(33.0)


def test_vacation_carryover_adds_to_annual_total_across_all_views(client, app):
    from app.models.duty_roster import DutyPersonVacationYear

    with app.app_context():
        user = _create_user('vac_all_views@example.com')
        user.is_admin = True
        db.session.flush()

        team = Team(name='Urlaub Gesamt Team', leader_id=user.id)
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=user.id))
        db.session.add(DutyPersonConfig(team_id=team.id, user_id=user.id, vacation_days_total=30.0))

        # 2025 had 30 days total, 6.5 used -> 23.5 remaining.
        # 2026 row only has carryover=23.5 and vacation_days_total=None.
        db.session.add_all([
            DutyPersonVacationYear(
                team_id=team.id, user_id=user.id, year=2025,
                vacation_days_total=30.0, vacation_days_carryover=0.0, vacation_days_used=6.5,
            ),
            DutyPersonVacationYear(
                team_id=team.id, user_id=user.id, year=2026,
                vacation_days_total=None, vacation_days_carryover=23.5, vacation_days_used=0.0,
            ),
        ])

        today_year = date.today().year
        # Ensure current year also has carryover if test runs in a different year than 2026
        if today_year != 2026:
            db.session.add(DutyPersonVacationYear(
                team_id=team.id, user_id=user.id, year=today_year,
                vacation_days_total=None, vacation_days_carryover=23.5, vacation_days_used=0.0,
            ))

        roster = DutyRoster(team_id=team.id, year=today_year, month=6, is_published=True)
        db.session.add(roster)
        db.session.flush()
        col = DutyRosterColumn(roster_id=roster.id, user_id=user.id, sort_order=0, show_in_plan=True)
        db.session.add(col)
        db.session.commit()

        team_id = team.id
        roster_id = roster.id

    _login(client, 'vac_all_views@example.com')

    # Private view: 30 + 23.5 = 53.5 Tage
    r_priv = client.get('/duty-roster/private')
    assert r_priv.status_code == 200
    html_priv = r_priv.get_data(as_text=True)
    assert '53.5' in html_priv
    assert '23.5' in html_priv

    # Team roster view: 53.5U
    r_team = client.get(f'/duty-roster/team/{roster_id}?mode=view')
    assert r_team.status_code == 200
    assert '53.5U' in r_team.get_data(as_text=True)

    # Team settings view: 53.5 Tage remaining
    r_set = client.get(f'/duty-roster/team/{team_id}/settings?year=2026')
    assert r_set.status_code == 200
    assert '53.5 Tage' in r_set.get_data(as_text=True)



def test_carryover_deadline_and_individual_exception_auto_expiry(client, app):
    from app.models.duty_roster import DutyPersonVacationYear, DutyTeamVacationYear
    from app.utils.duty_roster import get_person_vacation_summary

    with app.app_context():
        planner = User(
            email='planner_deadline@example.com',
            first_name='Frist',
            last_name='Leiter',
            is_admin=True,
            has_full_access=True,
            is_active=True,
            is_email_confirmed=True,
        )
        planner.set_password('Secret123!@#')
        colleague = User(
            email='colleague_deadline@example.com',
            first_name='Sonder',
            last_name='Regelung',
            is_active=True,
            is_email_confirmed=True,
        )
        colleague.set_password('Secret123!@#')
        db.session.add_all([planner, colleague])
        db.session.flush()

        team = Team(name='Frist Team', leader_id=planner.id)
        db.session.add(team)
        db.session.flush()
        db.session.add_all([
            TeamMember(team_id=team.id, user_id=planner.id),
            TeamMember(team_id=team.id, user_id=colleague.id),
        ])
        db.session.commit()

        team_id = team.id
        planner_id = planner.id
        colleague_id = colleague.id

    _login(client, 'planner_deadline@example.com')

    # Save general deadline 2026-03-31 and individual exception 2026-06-30 for colleague
    resp = client.post(
        f'/duty-roster/team/{team_id}/settings',
        data={
            'action': 'save_vacation',
            'year': '2026',
            'carryover_deadline': '2026-03-31',
            f'user_{planner_id}_vac_total': '30',
            f'user_{planner_id}_vac_carryover': '5',
            f'user_{planner_id}_vac_used': '0',
            f'user_{planner_id}_vac_carryover_deadline': '',
            f'user_{colleague_id}_vac_total': '30',
            f'user_{colleague_id}_vac_carryover': '5',
            f'user_{colleague_id}_vac_used': '0',
            f'user_{colleague_id}_vac_carryover_deadline': '2026-06-30',
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'Zu nehmen bis' in body
    assert '2026-03-31' in body
    assert '2026-06-30' in body

    with app.app_context():
        tv = DutyTeamVacationYear.query.filter_by(team_id=team_id, year=2026).first()
        assert tv is not None and tv.carryover_deadline == date(2026, 3, 31)
        pv_planner = DutyPersonVacationYear.query.filter_by(team_id=team_id, user_id=planner_id, year=2026).first()
        pv_colleague = DutyPersonVacationYear.query.filter_by(team_id=team_id, user_id=colleague_id, year=2026).first()
        assert pv_planner.carryover_deadline_override is None
        assert pv_colleague.carryover_deadline_override == date(2026, 6, 30)

        # Before March 31: both have 35.0 remaining, nothing expired
        s_p_mar = get_person_vacation_summary(team_id, planner_id, 2026, as_of=date(2026, 3, 15))
        s_c_mar = get_person_vacation_summary(team_id, colleague_id, 2026, as_of=date(2026, 3, 15))
        assert s_p_mar['remaining'] == pytest.approx(35.0)
        assert s_p_mar['carryover_expired'] == pytest.approx(0.0)
        assert s_c_mar['remaining'] == pytest.approx(35.0)

        # On April 15: planner's 5 carryover days expired (30.0 left), colleague still has 35.0 via exception
        s_p_apr = get_person_vacation_summary(team_id, planner_id, 2026, as_of=date(2026, 4, 15))
        s_c_apr = get_person_vacation_summary(team_id, colleague_id, 2026, as_of=date(2026, 4, 15))
        assert s_p_apr['carryover_is_expired'] is True
        assert s_p_apr['carryover_expired'] == pytest.approx(5.0)
        assert s_p_apr['remaining'] == pytest.approx(30.0)
        assert s_c_apr['carryover_is_expired'] is False
        assert s_c_apr['carryover_expired'] == pytest.approx(0.0)
        assert s_c_apr['remaining'] == pytest.approx(35.0)

        # On July 5: colleague's exception also expired -> 30.0 left
        s_c_jul = get_person_vacation_summary(team_id, colleague_id, 2026, as_of=date(2026, 7, 5))
        assert s_c_jul['carryover_is_expired'] is True
        assert s_c_jul['carryover_expired'] == pytest.approx(5.0)
        assert s_c_jul['remaining'] == pytest.approx(30.0)

        # Roster vacation split test: planner took 2 days in Feb (before 31.03.) and 4 days in July (after 31.03.)
        r_feb = DutyRoster(team_id=team_id, year=2026, month=2, is_published=False)
        r_jul = DutyRoster(team_id=team_id, year=2026, month=7, is_published=False)
        db.session.add_all([r_feb, r_jul])
        db.session.flush()
        c_feb = DutyRosterColumn(roster_id=r_feb.id, user_id=planner_id, sort_order=0, show_in_plan=True)
        c_jul = DutyRosterColumn(roster_id=r_jul.id, user_id=planner_id, sort_order=0, show_in_plan=True)
        d_f1 = DutyRosterDay(roster_id=r_feb.id, date=date(2026, 2, 10))
        d_f2 = DutyRosterDay(roster_id=r_feb.id, date=date(2026, 2, 11))
        d_j1 = DutyRosterDay(roster_id=r_jul.id, date=date(2026, 7, 6))
        d_j2 = DutyRosterDay(roster_id=r_jul.id, date=date(2026, 7, 7))
        d_j3 = DutyRosterDay(roster_id=r_jul.id, date=date(2026, 7, 8))
        d_j4 = DutyRosterDay(roster_id=r_jul.id, date=date(2026, 7, 9))
        db.session.add_all([c_feb, c_jul, d_f1, d_f2, d_j1, d_j2, d_j3, d_j4])
        db.session.flush()
        for day, col in [(d_f1, c_feb), (d_f2, c_feb), (d_j1, c_jul), (d_j2, c_jul), (d_j3, c_jul), (d_j4, c_jul)]:
            db.session.add(DutyRosterEntry(
                day_id=day.id, column_id=col.id, entry_type=ENTRY_TYPE_VACATION, hours_value=1.0
            ))
        pv_planner.vacation_days_used = 6.0
        db.session.commit()

        # 2 days taken before deadline used 2 of 5 carryover -> 3 carryover expired;
        # 4 days in July come from 30 annual -> 26.0 remaining
        s_split = get_person_vacation_summary(team_id, planner_id, 2026, as_of=date(2026, 8, 1))
        assert s_split['carryover_expired'] == pytest.approx(3.0)
        assert s_split['carryover_effective'] == pytest.approx(2.0)
        assert s_split['available'] == pytest.approx(32.0)
        assert s_split['remaining'] == pytest.approx(26.0)


def test_overtime_adjustment_external_soll_and_portal_pickers(client, app):
    with app.app_context():
        planner = User(
            email='planner_adj@example.com',
            first_name='Adj',
            last_name='Tester',
            is_admin=True,
            has_full_access=True,
            is_active=True,
            is_email_confirmed=True,
        )
        planner.set_password('Secret123!@#')
        db.session.add(planner)
        db.session.flush()

        team = Team(name='Stammdaten Team', leader_id=planner.id)
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=planner.id))

        roster = DutyRoster(team_id=team.id, year=2026, month=12, is_published=True)
        db.session.add(roster)
        db.session.commit()

        team_id = team.id
        planner_id = planner.id
        roster_id = roster.id

    _login(client, 'planner_adj@example.com')

    # Add external person with weekly_hours_soll
    r_add_ext = client.post(
        f'/duty-roster/team/{team_id}/settings',
        data={
            'action': 'add_external',
            'year': '2026',
            'external_name': 'Zeitarbeit Max',
            'external_soll': '24.5',
        },
    )
    assert r_add_ext.status_code in (200, 302)

    with app.app_context():
        from app.models import DutyExternalPerson
        ext = DutyExternalPerson.query.filter_by(team_id=team_id, name='Zeitarbeit Max').first()
        assert ext is not None
        assert ext.weekly_hours_soll == pytest.approx(24.5)
        ext_id = ext.id

    # Save overtime_adjustment for member and update external weekly_hours_soll
    r_save = client.post(
        f'/duty-roster/team/{team_id}/settings',
        data={
            'action': 'save_configs',
            'year': '2026',
            f'user_{planner_id}_soll': '40',
            f'user_{planner_id}_overtime_adj': '12.5',
            f'user_{planner_id}_available': 'on',
            f'ext_{ext_id}_name': 'Zeitarbeit Max',
            f'ext_{ext_id}_soll': '30',
            f'ext_{ext_id}_active': 'on',
        },
    )
    assert r_save.status_code in (200, 302)

    with app.app_context():
        from app.models import DutyExternalPerson
        cfg = DutyPersonConfig.query.filter_by(team_id=team_id, user_id=planner_id).first()
        assert cfg.overtime_adjustment == pytest.approx(12.5)
        ext = DutyExternalPerson.query.get(ext_id)
        assert ext.weekly_hours_soll == pytest.approx(30.0)
        stats = person_stats_for_team(team_id, planner_id, date(2026, 12, 10))
        assert stats['overtime_ytd'] == pytest.approx(12.5)

    # Verify team_view renders external Soll pill and portal date picker
    r_view = client.get(f'/duty-roster/team/{roster_id}')
    assert r_view.status_code == 200
    html_view = r_view.get_data(as_text=True)
    assert 'Soll 30.0' in html_view
    assert 'data-mod-pill-datetime' in html_view
    assert 'type="date"' not in html_view

    # Verify private_index uses portal date/time/select pickers
    r_priv = client.get('/duty-roster/private')
    assert r_priv.status_code == 200
    html_priv = r_priv.get_data(as_text=True)
    assert 'data-mod-pill-datetime' in html_priv
    assert 'data-mod-pill-select' in html_priv
    assert 'type="date"' not in html_priv
    assert 'type="time"' not in html_priv

    # Verify team_settings uses portal date/select pickers and overtime_adjustment field
    r_set = client.get(f'/duty-roster/team/{team_id}/settings')
    assert r_set.status_code == 200
    html_set = r_set.get_data(as_text=True)
    assert f'name="user_{planner_id}_overtime_adj"' in html_set
    assert f'name="ext_{ext_id}_soll"' in html_set
    assert 'data-mod-pill-datetime' in html_set
    assert 'data-mod-pill-select' in html_set
    assert 'type="date"' not in html_set


def test_work_codes_soll_history_and_weekly_overtime(client, app):
    with app.app_context():
        admin = User(
            email='admin_wc@example.com',
            first_name='Admin',
            last_name='WC',
            is_admin=True,
            has_full_access=True,
            is_active=True,
            is_email_confirmed=True,
        )
        admin.set_password('Secret123!@#')
        db.session.add(admin)
        db.session.flush()

        team = Team(name='Kürzel Team', leader_id=admin.id)
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=admin.id))

        today = date.today()
        prev_year, prev_month = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)

        # Seed initial weekly_hours_soll = 40.0
        db.session.add(DutyPersonConfig(
            team_id=team.id,
            user_id=admin.id,
            weekly_hours_soll=40.0,
            available_for_roster=True,
        ))
        r_prev = DutyRoster(team_id=team.id, year=prev_year, month=prev_month, is_published=True)
        r_curr = DutyRoster(team_id=team.id, year=today.year, month=today.month, is_published=True)
        db.session.add_all([r_prev, r_curr])
        db.session.flush()

        d_curr = DutyRosterDay(roster_id=r_curr.id, date=today)
        col_curr = DutyRosterColumn(roster_id=r_curr.id, user_id=admin.id, sort_order=0, show_in_plan=True)
        db.session.add_all([d_curr, col_curr])
        db.session.commit()

        admin_id = admin.id
        team_id = team.id
        r_prev_id = r_prev.id
        r_curr_id = r_curr.id
        d_curr_id = d_curr.id
        col_curr_id = col_curr.id

    _login(client, 'admin_wc@example.com')

    # 1. Admin configures work code TJP -> 8.0h
    r_wc = client.post(
        '/settings/admin/duty-roster-work-codes',
        data={'code[]': ['TJP', 'SEMINAR'], 'hours[]': ['8', '6.5']},
        follow_redirects=True,
    )
    assert r_wc.status_code == 200
    assert 'TJP' in r_wc.get_data(as_text=True)

    # 2. Enter TJP in roster cell -> counts as 8.0h shift and preserves label 'TJP'
    r_cell = client.post(
        f'/duty-roster/team/{r_curr_id}/cell',
        data={'day_id': d_curr_id, 'column_id': col_curr_id, 'value': 'TJP'},
    )
    assert r_cell.status_code == 200
    j_cell = r_cell.get_json()
    assert j_cell['ok'] is True
    assert j_cell['display'] == 'TJP'
    assert j_cell['week_hours'] == pytest.approx(8.0)

    # 3. Change weekly_hours_soll in current month from 40.0 -> 36.0 via team_settings
    r_save = client.post(
        f'/duty-roster/team/{team_id}/settings',
        data={
            'action': 'save_configs',
            'year': str(today.year),
            f'user_{admin_id}_soll': '36',
            f'user_{admin_id}_available': 'on',
        },
    )
    assert r_save.status_code in (200, 302)

    # Past month roster must still show Soll 40.0, current month shows Soll 36.0
    html_prev = client.get(f'/duty-roster/team/{r_prev_id}').get_data(as_text=True)
    html_curr = client.get(f'/duty-roster/team/{r_curr_id}').get_data(as_text=True)
    assert 'Soll 40.0' in html_prev
    assert 'Soll 36.0' in html_curr

    # 4. Log 42h in current week (planned shift was only 8h TJP, weekly soll is 36h -> +6.0h weekly OT)
    week_mon = today - timedelta(days=today.weekday())
    with app.app_context():
        for i in range(5):
            day_d = week_mon + timedelta(days=i)
            # 08:00 - 17:00 = 9h gross - 45m break = 8.25h net; 5 * 8.25 = 41.25h
            db.session.add(DutyTimeEntry(
                user_id=admin_id,
                team_id=team_id,
                date=day_d,
                start_time=time(8, 0),
                end_time=time(17, 0),
                entry_type=TIME_ENTRY_WORK,
            ))
        db.session.commit()
        stats = person_stats_for_team(team_id, admin_id, ref_date=week_mon + timedelta(days=6))
        assert stats['overtime_ytd'] == pytest.approx(5.25)  # 41.25h - 36.0h = +5.25h

    # 5. Private view renders Wochenansicht panel (weekday-independent check)
    r_priv = client.get('/duty-roster/private')
    assert r_priv.status_code == 200
    html_priv = r_priv.get_data(as_text=True)
    assert 'duty-week-block' in html_priv
    assert '36h' in html_priv
    days_logged_so_far = min(5, today.weekday() + 1)
    expected_ist = days_logged_so_far * 8.25
    expected_ist_str = f'{expected_ist:g}h'
    assert expected_ist_str in html_priv
    if expected_ist < 36.0:
        assert 'Woche offen' in html_priv
        assert '-3h' not in html_priv
    else:
        assert '+5.25h' in html_priv

    # 6. Opening settings from a future month (e.g. January next year) applies soll changes from that month onwards
    next_year = today.year + 1
    r_jan_get = client.get(f'/duty-roster/team/{team_id}/settings?year={next_year}&month=1')
    assert r_jan_get.status_code == 200
    assert f'Januar {next_year}' in r_jan_get.get_data(as_text=True)

    r_jan_post = client.post(
        f'/duty-roster/team/{team_id}/settings',
        data={
            'action': 'save_configs',
            'year': str(next_year),
            'month': '1',
            f'user_{admin_id}_soll': '32',
            f'user_{admin_id}_available': 'on',
        },
    )
    assert r_jan_post.status_code in (200, 302)
    with app.app_context():
        from app.utils.duty_roster import get_weekly_soll_for_date
        assert get_weekly_soll_for_date(team_id, admin_id, today) == pytest.approx(36.0)
        assert get_weekly_soll_for_date(team_id, admin_id, date(next_year, 1, 15)) == pytest.approx(32.0)


def test_future_ua_deduction_holidays_sick_kpi_and_zeiterfassung_widget(client, app, monkeypatch):
    fixed_today = date(2026, 6, 17)

    class _FixedDate(date):
        @classmethod
        def today(cls):
            return fixed_today

    import app.blueprints.duty_roster as dr_bp
    import app.models.duty_roster as dr_models
    import app.utils.duty_roster as dr_utils

    monkeypatch.setattr(dr_bp, 'date', _FixedDate)
    monkeypatch.setattr(dr_utils, 'date', _FixedDate)
    monkeypatch.setattr(dr_models, 'date', _FixedDate)

    with app.app_context():
        user = User(
            email='ua_holiday@example.com',
            first_name='Enrico',
            last_name='R.',
            is_admin=True,
            has_full_access=True,
            is_active=True,
            is_email_confirmed=True,
        )
        user.set_password('Secret123!@#')
        db.session.add(user)
        db.session.flush()

        team = Team(name='UA Holiday Team', leader_id=user.id)
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=user.id))
        db.session.add(DutyPersonConfig(
            team_id=team.id,
            user_id=user.id,
            weekly_hours_soll=40.0,
            vacation_days_total=30.0,
            vacation_days_used=0.0,
            overtime_adjustment=20.0,
        ))

        today = fixed_today
        next_week_d1 = today + timedelta(days=7)
        next_week_d2 = today + timedelta(days=14)
        past_mon = today - timedelta(days=today.weekday() + 7)

        # Past week: 4 work days (8h net each = 32h) + 1 holiday (Feiertag = 8h Soll credit) -> 0 overtime
        for offset in range(4):
            db.session.add(DutyTimeEntry(
                user_id=user.id,
                team_id=team.id,
                date=past_mon + timedelta(days=offset),
                start_time=time(8, 0),
                end_time=time(16, 30),  # 8.5h gross - 0.5h break = 8.0h net
                entry_type=TIME_ENTRY_WORK,
            ))
        db.session.add(DutyTimeEntry(
            user_id=user.id,
            team_id=team.id,
            date=past_mon + timedelta(days=4),
            entry_type='holiday',
        ))

        # 2 sick days
        sick_d1 = date(today.year, 1, 5)
        sick_d2 = date(today.year, 1, 6)
        db.session.add(DutyTimeEntry(
            user_id=user.id,
            team_id=team.id,
            date=sick_d1,
            entry_type=TIME_ENTRY_SICK,
        ))
        db.session.add(DutyTimeEntry(
            user_id=user.id,
            team_id=team.id,
            date=sick_d2,
            entry_type=TIME_ENTRY_SICK,
        ))

        # Future roster with 2x -8 (ÜA) and 1x FEIERTAG
        roster = DutyRoster(
            team_id=team.id,
            year=next_week_d2.year,
            month=next_week_d2.month,
            is_published=True,
        )
        db.session.add(roster)
        db.session.flush()
        d_ua1 = DutyRosterDay(roster_id=roster.id, date=next_week_d1)
        d_ua2 = DutyRosterDay(roster_id=roster.id, date=next_week_d2)
        d_ft = DutyRosterDay(roster_id=roster.id, date=next_week_d1 + timedelta(days=1))
        col = DutyRosterColumn(roster_id=roster.id, user_id=user.id, sort_order=0, show_in_plan=True)
        db.session.add_all([d_ua1, d_ua2, d_ft, col])
        db.session.commit()

        roster_id = roster.id
        col_id = col.id
        d_ua1_id = d_ua1.id
        d_ua2_id = d_ua2.id
        d_ft_id = d_ft.id

    _login(client, 'ua_holiday@example.com')

    # Enter 2x -8 (ÜA) on future dates -> 20.0h adjustment - 16.0h ÜA = +4.0h
    r1 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': d_ua1_id, 'column_id': col_id, 'value': '-8'},
    )
    assert r1.status_code == 200
    assert r1.get_json()['display'] == 'ÜA'
    assert r1.get_json()['overtime_ytd'] == pytest.approx(12.0)

    r2 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': d_ua2_id, 'column_id': col_id, 'value': '-8'},
    )
    assert r2.status_code == 200
    assert r2.get_json()['overtime_ytd'] == pytest.approx(4.0)

    # Enter FT (Feiertag) on roster cell -> displays FEIERTAG, cell_diff is None
    r_ft = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': d_ft_id, 'column_id': col_id, 'value': 'FT'},
    )
    assert r_ft.status_code == 200
    assert r_ft.get_json()['display'] == 'FEIERTAG'
    assert r_ft.get_json()['cell_diff'] is None

    # Private view shows +4h overtime, 2 sick days KPI, Feiertag option, and week blocks
    r_priv = client.get('/duty-roster/private')
    assert r_priv.status_code == 200
    html = r_priv.get_data(as_text=True)
    assert '+4h' in html
    assert 'Krankheitstage' in html
    assert 'FEIERTAG' in html
    assert 'value="holiday"' in html
    assert 'duty-week-block' in html

    # Dashboard widget zeiterfassung: enable & submit start/end for today -> redirects to /
    r_dash_cfg = client.post(
        '/api/dashboard/config',
        json={'widgets': [{'id': 'ze1', 'type': 'zeiterfassung', 'x': 0, 'y': 0, 'w': 2, 'h': 2}]},
    )
    assert r_dash_cfg.status_code == 200
    r_dash = client.get('/', follow_redirects=True)
    assert r_dash.status_code == 200
    assert 'data-widget-type="zeiterfassung"' in r_dash.get_data(as_text=True)

    r_quick = client.post(
        '/duty-roster/private/entry',
        data={
            'next': '/',
            'date': today.isoformat(),
            'entry_type': 'work',
            'start_time': '09:00',
            'end_time': '17:30',
        },
        follow_redirects=False,
    )
    assert r_quick.status_code == 302
    assert r_quick.headers['Location'].endswith('/')

    # Monthly PDF download (both ?period=YYYY-MM and ?year=...&month=...)
    r_pdf = client.get(f'/duty-roster/private/pdf?period={today.year}-{today.month:02d}')
    assert r_pdf.status_code == 200
    assert r_pdf.mimetype == 'application/pdf'
    assert r_pdf.data.startswith(b'%PDF-')

    # Team view includes clickable diff popover and data-diff-details when time entry exists
    r_team = client.get(f'/duty-roster/team/{roster_id}')
    assert r_team.status_code == 200
    assert 'dutyDiffPopover' in r_team.get_data(as_text=True)


def test_private_pdf_includes_planned_shift_and_disables_caching(app, client, monkeypatch):
    """PDF export must include planned shifts and never send long-lived Cache-Control headers."""
    import app.utils.duty_roster_pdf as pdf_mod

    user = _create_user('pdf-planned@example.com')
    team = Team(name='Test')
    db.session.add(team)
    db.session.commit()
    db.session.add(TeamMember(team_id=team.id, user_id=user.id))

    target_date = date(2026, 12, 10)
    roster = DutyRoster(team_id=team.id, year=target_date.year, month=target_date.month)
    db.session.add(roster)
    db.session.flush()
    day = DutyRosterDay(roster_id=roster.id, date=target_date)
    col = DutyRosterColumn(roster_id=roster.id, user_id=user.id)
    db.session.add_all([day, col])
    db.session.flush()
    db.session.add(
        DutyRosterEntry(
            day_id=day.id,
            column_id=col.id,
            start_time=time(10, 0),
            end_time=time(11, 0),
            entry_type=ENTRY_TYPE_SHIFT,
        )
    )
    db.session.add(
        DutyTimeEntry(
            user_id=user.id,
            team_id=team.id,
            date=target_date,
            start_time=time(21, 38),
            end_time=time(23, 38),
            entry_type=TIME_ENTRY_WORK,
        )
    )
    db.session.commit()

    captured = {}
    orig_generate = pdf_mod.generate_private_times_pdf

    def _spy(*args, **kwargs):
        captured['rows'] = args[4]
        captured['kwargs'] = kwargs
        return orig_generate(*args, **kwargs)

    monkeypatch.setattr(pdf_mod, 'generate_private_times_pdf', _spy)

    assert _login(client, 'pdf-planned@example.com').status_code == 302
    r_pdf = client.get('/duty-roster/private/pdf?period=2026-12')
    assert r_pdf.status_code == 200
    assert r_pdf.mimetype == 'application/pdf'
    assert r_pdf.data.startswith(b'%PDF-')

    cache_control = r_pdf.headers.get('Cache-Control', '')
    assert 'no-store' in cache_control
    assert 'public' not in cache_control
    assert r_pdf.headers.get('Pragma') == 'no-cache'

    row = next(r for r in captured['rows'] if r['date'] == target_date)
    assert row['planned_text'] == '10:00 - 11:00'
    assert row['actual_text'] == '21:38–23:38'
    assert row['net_text'] == '2h'
    assert row['diff_text'] == '+1:00'
    assert captured['kwargs']['month_overtime'] == pytest.approx(1.0)


def test_vacation_used_resets_to_zero_on_year_change(app, client):
    """On year change (or when carrying over / planning next year), taken vacation days reset to 0."""
    from datetime import datetime as _dt
    from app.models.duty_roster import DutyPersonVacationYear
    from app.utils.duty_roster import (
        adjust_vacation_days_for_entry_change,
        get_person_vacation_summary,
    )

    today = date.today()
    curr_year = today.year
    next_year = curr_year + 1

    with app.app_context():
        planner = User(
            email='vac_reset_year@example.com',
            first_name='Hannah',
            last_name='Urlaub',
            is_admin=True,
            has_full_access=True,
            is_active=True,
            is_email_confirmed=True,
        )
        planner.set_password('Secret123!@#')
        db.session.add(planner)
        db.session.flush()

        team = Team(name='Urlaub Jahreswechsel', leader_id=planner.id)
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=planner.id))

        # Only legacy DutyPersonConfig exists for curr_year with 12 taken days (no DutyPersonVacationYear yet)
        cfg = DutyPersonConfig(
            team_id=team.id,
            user_id=planner.id,
            weekly_hours_soll=40.0,
            vacation_days_total=30.0,
            vacation_days_used=12.0,
            updated_at=_dt(curr_year, 6, 15, 10, 0, 0),
        )
        db.session.add(cfg)
        db.session.commit()

        team_id = team.id
        user_id = planner.id

        # Current year still sees 12 used / 18 remaining
        curr_sum = get_person_vacation_summary(team_id, user_id, curr_year, as_of=today)
        assert curr_sum['used'] == pytest.approx(12.0)
        assert curr_sum['remaining'] == pytest.approx(18.0)

        # Next year (viewed during curr_year AND after rolling into next_year) resets used to 0!
        next_sum_preview = get_person_vacation_summary(team_id, user_id, next_year, as_of=today)
        assert next_sum_preview['used'] == pytest.approx(0.0)
        assert next_sum_preview['total'] == pytest.approx(30.0)
        assert next_sum_preview['remaining'] == pytest.approx(30.0)

        next_sum_after_rollover = get_person_vacation_summary(
            team_id, user_id, next_year, as_of=date(next_year, 1, 5)
        )
        assert next_sum_after_rollover['used'] == pytest.approx(0.0)
        assert next_sum_after_rollover['remaining'] == pytest.approx(30.0)

    _login(client, 'vac_reset_year@example.com')

    # Carry over remaining vacation from curr_year to next_year -> used in next_year must stay 0!
    r_carry = client.post(
        f'/duty-roster/team/{team_id}/settings',
        data={
            'action': 'carryover_from_prev_year',
            'year': str(next_year),
        },
        follow_redirects=False,
    )
    assert r_carry.status_code == 302

    with app.app_context():
        vac_next = DutyPersonVacationYear.query.filter_by(
            team_id=team_id, user_id=user_id, year=next_year
        ).first()
        assert vac_next is not None
        assert vac_next.vacation_days_used == pytest.approx(0.0)
        assert vac_next.vacation_days_carryover == pytest.approx(18.0)
        assert vac_next.vacation_days_total == pytest.approx(30.0)

        # Taking 1 vacation day in next_year increments from 0 -> 1 (never 12 -> 13)
        rem = adjust_vacation_days_for_entry_change(
            team_id,
            user_id,
            old_days=0.0,
            new_days=1.0,
            year=next_year,
            as_of=date(next_year, 1, 10),
        )
        assert rem == pytest.approx(47.0)
        db.session.refresh(vac_next)
        assert vac_next.vacation_days_used == pytest.approx(1.0)


def test_overtime_resets_to_zero_on_year_change_and_optional_carryover(app, client):
    """Overtime resets to 0 in a new year unless explicitly carried over, and can be reset back to 0."""
    from datetime import datetime as _dt
    from app.models.duty_roster import DutyPersonOvertimeYear
    from app.utils.duty_roster import get_person_overtime_summary

    today = date.today()
    curr_year = today.year
    next_year = curr_year + 1

    with app.app_context():
        planner = User(
            email='ot_carryover@example.com',
            first_name='Lukas',
            last_name='Zeitkonto',
            is_admin=True,
            has_full_access=True,
            is_active=True,
            is_email_confirmed=True,
        )
        planner.set_password('Secret123!@#')
        db.session.add(planner)
        db.session.flush()

        team = Team(name='Überstunden Jahreswechsel', leader_id=planner.id)
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=planner.id))

        cfg = DutyPersonConfig(
            team_id=team.id,
            user_id=planner.id,
            weekly_hours_soll=40.0,
            overtime_adjustment=4.5,
            updated_at=_dt(curr_year, 6, 15, 10, 0, 0),
        )
        db.session.add(cfg)

        # Log one complete week in curr_year (Jan 5..9 of curr_year -> Mon..Fri if weekday==0, else find first Monday)
        first_mon = date(curr_year, 1, 1)
        while first_mon.weekday() != 0:
            first_mon += timedelta(days=1)
        # 5 days * 08:00-18:00 (10h gross - 0.75h break = 9.25h net) = 46.25h -> +6.25h overtime
        for i in range(5):
            db.session.add(
                DutyTimeEntry(
                    user_id=planner.id,
                    team_id=team.id,
                    date=first_mon + timedelta(days=i),
                    start_time=time(8, 0),
                    end_time=time(18, 0),
                    entry_type=TIME_ENTRY_WORK,
                )
            )

        roster_next = DutyRoster(team_id=team.id, year=next_year, month=1, is_published=True)
        db.session.add(roster_next)
        db.session.flush()
        db.session.add(DutyRosterColumn(roster_id=roster_next.id, user_id=planner.id, sort_order=0, show_in_plan=True))
        db.session.add(DutyRosterDay(roster_id=roster_next.id, date=date(next_year, 1, 2)))
        db.session.commit()

        team_id = team.id
        user_id = planner.id
        roster_next_id = roster_next.id

        # Current year: +6.25h earned + 4.5h adjustment = +10.75h
        curr_ot = get_person_overtime_summary(team_id, user_id, curr_year, as_of=today)
        assert curr_ot['earned'] == pytest.approx(6.25)
        assert curr_ot['adjustment'] == pytest.approx(4.5)
        assert curr_ot['total'] == pytest.approx(10.75)

        # Next year without carryover: resets to 0.0h (neither earned nor old adjustment leaks!)
        next_ot = get_person_overtime_summary(team_id, user_id, next_year, as_of=date(next_year, 1, 15))
        assert next_ot['carryover'] == pytest.approx(0.0)
        assert next_ot['adjustment'] == pytest.approx(0.0)
        assert next_ot['earned'] == pytest.approx(0.0)
        assert next_ot['total'] == pytest.approx(0.0)

        next_stats = person_stats_for_team(team_id, user_id, ref_date=date(next_year, 1, 15))
        assert next_stats['overtime_ytd'] == pytest.approx(0.0)
        assert next_stats['overtime_carryover'] == pytest.approx(0.0)

    _login(client, 'ot_carryover@example.com')

    # Settings page for next_year renders Überstundenverwaltung with previous year balance hint
    r_get = client.get(f'/duty-roster/team/{team_id}/settings?year={next_year}')
    assert r_get.status_code == 200
    html_settings = r_get.get_data(as_text=True)
    assert 'dutyOvertimePanel' in html_settings
    assert f'Stand {curr_year}: +10.75h' in html_settings

    # Apply carryover from curr_year to next_year
    r_carry = client.post(
        f'/duty-roster/team/{team_id}/settings',
        data={
            'action': 'carryover_overtime_from_prev_year',
            'year': str(next_year),
        },
        follow_redirects=False,
    )
    assert r_carry.status_code == 302

    with app.app_context():
        row = DutyPersonOvertimeYear.query.filter_by(
            team_id=team_id, user_id=user_id, year=next_year
        ).first()
        assert row is not None
        assert row.overtime_hours_carryover == pytest.approx(10.75)
        next_stats = person_stats_for_team(team_id, user_id, ref_date=date(next_year, 1, 15))
        assert next_stats['overtime_ytd'] == pytest.approx(10.75)
        assert next_stats['overtime_carryover'] == pytest.approx(10.75)

    # Next year's January roster view reflects the carried-over overtime (+10.8h formatted to 1 decimal)
    r_roster = client.get(f'/duty-roster/team/{roster_next_id}')
    assert r_roster.status_code == 200
    assert '+10.8h' in r_roster.get_data(as_text=True)

    # Reset carryover back to 0
    r_reset = client.post(
        f'/duty-roster/team/{team_id}/settings',
        data={
            'action': 'reset_overtime_carryover',
            'year': str(next_year),
        },
        follow_redirects=False,
    )
    assert r_reset.status_code == 302

    with app.app_context():
        next_stats = person_stats_for_team(team_id, user_id, ref_date=date(next_year, 1, 15))
        assert next_stats['overtime_ytd'] == pytest.approx(0.0)
        assert next_stats['overtime_carryover'] == pytest.approx(0.0)

    # Manual save_overtime supports negative carryover + adjustment
    r_manual = client.post(
        f'/duty-roster/team/{team_id}/settings',
        data={
            'action': 'save_overtime',
            'year': str(next_year),
            f'user_{user_id}_ot_carryover': '-3.5',
            f'user_{user_id}_ot_adj': '1.0',
        },
        follow_redirects=False,
    )
    assert r_manual.status_code == 302

    with app.app_context():
        next_stats = person_stats_for_team(team_id, user_id, ref_date=date(next_year, 1, 15))
        assert next_stats['overtime_carryover'] == pytest.approx(-3.5)
        assert next_stats['overtime_adjustment'] == pytest.approx(1.0)
        assert next_stats['overtime_ytd'] == pytest.approx(-2.5)


def test_vacation_credited_back_on_cell_clear_replace_and_delete(app, client):
    """Removing or replacing vacation in a cell, or deleting a column/roster, credits vacation days back."""
    from app.models.duty_roster import DutyPersonVacationYear

    today = date.today()
    with app.app_context():
        planner = User(
            email='vac_credit@example.com',
            first_name='Clara',
            last_name='Urlaub',
            is_admin=True,
            has_full_access=True,
            is_active=True,
            is_email_confirmed=True,
        )
        planner.set_password('Secret123!@#')
        db.session.add(planner)
        db.session.flush()

        team = Team(name='Urlaub Gutschrift', leader_id=planner.id)
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=planner.id))
        db.session.add(DutyPersonConfig(
            team_id=team.id,
            user_id=planner.id,
            weekly_hours_soll=40.0,
            vacation_days_total=30.0,
            vacation_days_used=0.0,
        ))

        roster = DutyRoster(team_id=team.id, year=today.year, month=6, is_published=False)
        db.session.add(roster)
        db.session.flush()
        d1 = DutyRosterDay(roster_id=roster.id, date=date(today.year, 6, 10))
        d2 = DutyRosterDay(roster_id=roster.id, date=date(today.year, 6, 11))
        d3 = DutyRosterDay(roster_id=roster.id, date=date(today.year, 6, 12))
        col = DutyRosterColumn(roster_id=roster.id, user_id=planner.id, sort_order=0, show_in_plan=True)
        db.session.add_all([d1, d2, d3, col])
        db.session.commit()

        team_id = team.id
        user_id = planner.id
        roster_id = roster.id
        col_id = col.id
        d1_id, d2_id, d3_id = d1.id, d2.id, d3.id

    _login(client, 'vac_credit@example.com')

    # Enter full and half vacation days -> 30 - 1.0 - 0.5 = 28.5
    r1 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': d1_id, 'column_id': col_id, 'value': 'URLAUB'},
    )
    assert r1.status_code == 200
    assert r1.get_json()['vacation_remaining'] == pytest.approx(29.0)

    r2 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': d2_id, 'column_id': col_id, 'value': '0,5U'},
    )
    assert r2.status_code == 200
    assert r2.get_json()['vacation_remaining'] == pytest.approx(28.5)

    # Clear d1 -> 29.5 remaining; replace d2 with shift -> 30.0 remaining
    r3 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': d1_id, 'column_id': col_id, 'value': ''},
    )
    assert r3.status_code == 200
    assert r3.get_json()['vacation_remaining'] == pytest.approx(29.5)

    r4 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': d2_id, 'column_id': col_id, 'value': '8-16'},
    )
    assert r4.status_code == 200
    assert r4.get_json()['vacation_remaining'] == pytest.approx(30.0)

    # Enter URLAUB on d3, then delete the column -> credited back to 30.0
    r5 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': d3_id, 'column_id': col_id, 'value': 'URLAUB'},
    )
    assert r5.status_code == 200
    assert r5.get_json()['vacation_remaining'] == pytest.approx(29.0)

    r_del_col = client.post(
        f'/duty-roster/team/{roster_id}/columns/{col_id}/delete',
        follow_redirects=False,
    )
    assert r_del_col.status_code == 302

    with app.app_context():
        vac_row = DutyPersonVacationYear.query.filter_by(
            team_id=team_id, user_id=user_id, year=today.year
        ).first()
        assert vac_row.vacation_days_used == pytest.approx(0.0)

        # Add column again and enter URLAUB, then delete the entire roster -> credited back to 0.0
        col2 = DutyRosterColumn(roster_id=roster_id, user_id=user_id, sort_order=0, show_in_plan=True)
        db.session.add(col2)
        db.session.commit()
        col2_id = col2.id

    r6 = client.post(
        f'/duty-roster/team/{roster_id}/cell',
        data={'day_id': d3_id, 'column_id': col2_id, 'value': 'URLAUB'},
    )
    assert r6.status_code == 200
    assert r6.get_json()['vacation_remaining'] == pytest.approx(29.0)

    r_del_roster = client.post(
        f'/duty-roster/team/{roster_id}/delete',
        follow_redirects=False,
    )
    assert r_del_roster.status_code == 302

    with app.app_context():
        vac_row = DutyPersonVacationYear.query.filter_by(
            team_id=team_id, user_id=user_id, year=today.year
        ).first()
        assert vac_row.vacation_days_used == pytest.approx(0.0)


def test_team_settings_ajax_autosave_and_cleaned_layout(app, client):
    """Settings page uses portal back-link, info tooltips, no duplicate overtime_adj, and JSON autosave."""
    today = date.today()
    with app.app_context():
        planner = User(
            email='settings_ui@example.com',
            first_name='Sven',
            last_name='Settings',
            is_admin=True,
            has_full_access=True,
            is_active=True,
            is_email_confirmed=True,
        )
        planner.set_password('Secret123!@#')
        db.session.add(planner)
        db.session.flush()

        team = Team(name='Settings UI Team', leader_id=planner.id)
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=planner.id))
        db.session.commit()

        team_id = team.id
        user_id = planner.id

    with app.app_context():
        roster = DutyRoster(team_id=team_id, year=today.year, month=today.month, is_published=False)
        db.session.add(roster)
        db.session.commit()
        roster_id = roster.id

    _login(client, 'settings_ui@example.com')

    # team_view shows portal back-link and links to team_settings with roster_id
    r_view = client.get(f'/duty-roster/team/{roster_id}')
    assert r_view.status_code == 200
    view_html = r_view.get_data(as_text=True)
    assert 'class="mod-back-link"' in view_html
    assert f'roster_id={roster_id}' in view_html

    # Without roster_id/next, settings back-link points to team dashboard
    r_get = client.get(f'/duty-roster/team/{team_id}/settings?year={today.year}')
    assert r_get.status_code == 200
    html = r_get.get_data(as_text=True)
    assert 'class="mod-back-link"' in html
    assert f'href="/duty-roster/team?team_id={team_id}"' in html
    assert 'class="sp-info"' in html
    assert 'data-sp-autosave' in html
    assert f'user_{user_id}_overtime_adj' not in html
    assert f'user_{user_id}_ot_adj' in html

    # With roster_id, settings back-link points back to that team roster view
    r_from_roster = client.get(f'/duty-roster/team/{team_id}/settings?year={today.year}&roster_id={roster_id}')
    assert r_from_roster.status_code == 200
    assert f'href="/duty-roster/team/{roster_id}"' in r_from_roster.get_data(as_text=True)

    # With internal next (e.g. dashboard), back-link points there; external next is ignored
    r_from_dash = client.get(f'/duty-roster/team/{team_id}/settings?year={today.year}&next=/dashboard')
    assert r_from_dash.status_code == 200
    assert 'href="/dashboard"' in r_from_dash.get_data(as_text=True)

    r_evil = client.get(f'/duty-roster/team/{team_id}/settings?year={today.year}&next=https://evil.example')
    assert r_evil.status_code == 200
    assert 'https://evil.example' not in r_evil.get_data(as_text=True)
    assert f'href="/duty-roster/team?team_id={team_id}"' in r_evil.get_data(as_text=True)

    headers = {'X-Requested-With': 'XMLHttpRequest'}
    r_cfg = client.post(
        f'/duty-roster/team/{team_id}/settings',
        data={
            'action': 'save_configs',
            'year': str(today.year),
            'month': str(today.month),
            f'user_{user_id}_soll': '38.5',
            f'user_{user_id}_available': 'on',
        },
        headers=headers,
    )
    assert r_cfg.status_code == 200
    assert r_cfg.get_json() == {'ok': True, 'full_reload': False}

    r_vac = client.post(
        f'/duty-roster/team/{team_id}/settings',
        data={
            'action': 'save_vacation',
            'year': str(today.year),
            f'user_{user_id}_vac_total': '30',
            f'user_{user_id}_vac_used': '2',
        },
        headers=headers,
    )
    assert r_vac.status_code == 200
    assert r_vac.get_json() == {'ok': True}

    r_ot = client.post(
        f'/duty-roster/team/{team_id}/settings',
        data={
            'action': 'save_overtime',
            'year': str(today.year),
            f'user_{user_id}_ot_adj': '4.5',
        },
        headers=headers,
    )
    assert r_ot.status_code == 200
    assert r_ot.get_json() == {'ok': True}










