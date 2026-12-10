from app import db
from app.models.team import Team, TeamMember
from app.models.user import User


def _create_user(email: str, *, is_admin: bool = False) -> User:
    user = User(
        email=email,
        first_name='Test',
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


def test_admin_only_sees_own_teams_in_duty_roster(client, app):
    with app.app_context():
        admin = _create_user('roster_admin@example.com', is_admin=True)
        team_member_of = Team(name='Alpha Roster Team')
        team_not_member_of = Team(name='Beta Hidden Team')
        db.session.add_all([team_member_of, team_not_member_of])
        db.session.flush()
        db.session.add(TeamMember(team_id=team_member_of.id, user_id=admin.id))
        db.session.commit()
        other_team_id = team_not_member_of.id

    _login(client, 'roster_admin@example.com')

    resp = client.get('/duty-roster/team')
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'Alpha Roster Team' in body
    assert 'Beta Hidden Team' not in body

    resp_other = client.get(f'/duty-roster/team?team_id={other_team_id}')
    assert resp_other.status_code == 200
    body_other = resp_other.get_data(as_text=True)
    assert 'Alpha Roster Team' in body_other
    assert 'Beta Hidden Team' not in body_other


def test_admin_without_teams_sees_no_teams_in_duty_roster(client, app):
    with app.app_context():
        _create_user('roster_admin_empty@example.com', is_admin=True)
        team_other = Team(name='Gamma Unassigned Team')
        db.session.add(team_other)
        db.session.commit()

    _login(client, 'roster_admin_empty@example.com')

    resp = client.get('/duty-roster/team')
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'Gamma Unassigned Team' not in body


def _extract_sidebar(html: str) -> str:
    start = html.find('<nav class="mod-sidebar-nav')
    assert start != -1
    end = html.find('</nav>', start)
    assert end != -1
    return html[start:end]


def test_private_team_filter_also_filters_sidebar_teams(client, app):
    with app.app_context():
        user = _create_user('sidebar_filter_user@example.com')
        team_a = Team(name='Sidebar Alpha Team')
        team_b = Team(name='Sidebar Beta Team')
        db.session.add_all([team_a, team_b])
        db.session.flush()
        db.session.add_all([
            TeamMember(team_id=team_a.id, user_id=user.id),
            TeamMember(team_id=team_b.id, user_id=user.id),
        ])
        db.session.commit()
        team_a_id = team_a.id

    _login(client, 'sidebar_filter_user@example.com')

    # Initially both teams are in the sidebar
    sidebar_initial = _extract_sidebar(client.get('/duty-roster/private').get_data(as_text=True))
    assert 'Sidebar Alpha Team' in sidebar_initial
    assert 'Sidebar Beta Team' in sidebar_initial

    # Filter to Team Alpha only
    resp_save = client.post(
        '/duty-roster/private/preferences',
        data={'team_filter_mode': 'custom', 'team_ids': [str(team_a_id)]},
        follow_redirects=True,
    )
    assert resp_save.status_code == 200
    sidebar_private = _extract_sidebar(resp_save.get_data(as_text=True))
    assert 'Sidebar Alpha Team' in sidebar_private
    assert 'Sidebar Beta Team' not in sidebar_private

    sidebar_team = _extract_sidebar(client.get('/duty-roster/team').get_data(as_text=True))
    assert 'Sidebar Alpha Team' in sidebar_team
    assert 'Sidebar Beta Team' not in sidebar_team

    # Reset back to all teams
    resp_all = client.post(
        '/duty-roster/private/preferences',
        data={'team_filter_mode': 'all'},
        follow_redirects=True,
    )
    assert resp_all.status_code == 200
    sidebar_reset = _extract_sidebar(resp_all.get_data(as_text=True))
    assert 'Sidebar Alpha Team' in sidebar_reset
    assert 'Sidebar Beta Team' in sidebar_reset
