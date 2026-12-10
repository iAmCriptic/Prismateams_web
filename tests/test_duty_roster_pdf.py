import re

from app import db
from app.models.duty_roster import DutyRosterColumn, DutyRosterEntry
from app.models.team import Team, TeamMember
from app.models.user import User
from app.utils.duty_roster import create_monthly_roster
from app.utils.duty_roster_pdf import generate_duty_roster_pdf


def _create_user(email: str, *, first_name: str = 'Test', is_admin: bool = False) -> User:
    user = User(
        email=email,
        first_name=first_name,
        last_name='User',
        is_admin=is_admin,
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


def test_duty_roster_pdf_is_single_page_a2_landscape_with_many_people(app):
    with app.app_context():
        admin = _create_user('pdf_admin@example.com', first_name='Admin', is_admin=True)
        team = Team(name='PDF Test Team')
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=admin.id))
        db.session.commit()

        roster = create_monthly_roster(team.id, 2026, 12, created_by_id=admin.id)

        # Add 14 people to test multi-person layout
        for idx in range(1, 15):
            col = DutyRosterColumn(
                roster_id=roster.id,
                external_name=f'Mitarbeiter {idx:02d}',
                sort_order=idx,
                show_in_plan=True,
            )
            db.session.add(col)
        db.session.flush()

        # Add multi-line text in "WAS IST LOS?" and shift entries
        for i, day in enumerate(roster.days):
            if i % 5 == 0:
                day.whats_happening = (
                    'All eins Weihnachtsfeier Fuchsbau & langer Vorbereitungstext '
                    'mit zweiter Zeile\nund manuellem Umbruch'
                )
            for col in roster.columns:
                if i % 3 == 0:
                    db.session.add(DutyRosterEntry(
                        day_id=day.id,
                        column_id=col.id,
                        raw_value='9:00 - 17:30',
                        entry_type='shift',
                    ))
        roster.is_published = True
        db.session.commit()

        buf = generate_duty_roster_pdf(roster)
        data = buf.getvalue()

    assert data.startswith(b'%PDF-')
    # Compact file size (vector PDF with FlateDecode compression)
    assert len(data) < 150_000
    # Single page
    assert re.search(rb'/Type\s*/Pages\b[^>]*/Count\s+1\b', data) or b'/Count 1\n' in data or b'/Count 1 ' in data
    # A2 landscape MediaBox (1683.78 x 1190.55 pt)
    assert re.search(rb'/MediaBox\s*\[\s*0\s+0\s+1683\.\d+\s+1190\.\d+\s*\]', data)


def test_duty_roster_pdf_buttons_and_routes_trigger_download(client, app):
    with app.app_context():
        admin = _create_user('pdf_dl@example.com', first_name='Dl', is_admin=True)
        team = Team(name='Download Team')
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=admin.id))
        db.session.commit()

        roster = create_monthly_roster(team.id, 2026, 12, created_by_id=admin.id)
        roster.is_published = True
        db.session.commit()
        roster_id = roster.id

    _login(client, 'pdf_dl@example.com')

    team_page = client.get(f'/duty-roster/team/{roster_id}')
    assert team_page.status_code == 200
    assert 'download="dienstplan_2026-12.pdf"' in team_page.get_data(as_text=True)

    public_page = client.get(f'/duty-roster/public/{roster_id}')
    assert public_page.status_code == 200
    assert 'download="dienstplan_2026-12.pdf"' in public_page.get_data(as_text=True)

    for url in (f'/duty-roster/team/{roster_id}/pdf', f'/duty-roster/public/{roster_id}/pdf'):
        resp = client.get(url)
        assert resp.status_code == 200
        assert resp.mimetype == 'application/pdf'
        cd = resp.headers.get('Content-Disposition', '')
        assert 'attachment' in cd
        assert 'dienstplan_2026-12.pdf' in cd
