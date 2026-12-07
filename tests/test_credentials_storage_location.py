import pytest
from cryptography.fernet import Fernet

from app import db
from app.models.credential import Credential, CredentialFolder
from app.models.team import Team, TeamMember
from app.models.user import User


@pytest.fixture
def cred_setup(app, monkeypatch):
    monkeypatch.setenv('CREDENTIAL_ENCRYPTION_KEY', Fernet.generate_key().decode())
    with app.app_context():
        user = User(
            email='cred_tester@example.com',
            first_name='Cred',
            last_name='Tester',
            is_admin=True,
            is_active=True,
            is_email_confirmed=True,
            has_full_access=True,
        )
        user.set_password('TestPass123!')
        db.session.add(user)
        db.session.flush()

        team = Team(name='Team Alpha')
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=user.id))
        db.session.commit()
        return {'user_id': user.id, 'team_id': team.id}


def _login(client, email='cred_tester@example.com', password='TestPass123!'):
    return client.post('/login', data={'email': email, 'password': password}, follow_redirects=True)


def test_folder_linked_to_bereich_on_create_and_update(app, client, cred_setup):
    _login(client)
    team_id = cred_setup['team_id']

    # Create folder explicitly in team Bereich
    resp = client.post(
        '/credentials/folders/create',
        data={'name': 'Server', 'color': '#123456', 'visibility': f'team:{team_id}'},
        follow_redirects=False,
    )
    assert resp.status_code == 302

    with app.app_context():
        folder = CredentialFolder.query.filter_by(name='Server').first()
        assert folder is not None
        assert folder.visibility == 'team'
        assert folder.team_id == team_id

        cred = Credential(
            website_url='https://example.com',
            website_name='Example',
            username='admin',
            folder_id=folder.id,
            visibility='team',
            team_id=team_id,
            created_by=cred_setup['user_id'],
        )
        cred.set_password('secret', Fernet.generate_key())
        db.session.add(cred)
        db.session.commit()
        folder_id = folder.id
        cred_id = cred.id

    # Update folder to private -> contained credential moves to private too
    resp = client.post(
        f'/credentials/folders/{folder_id}/update',
        data={'name': 'Server Privat', 'color': '#654321', 'visibility': 'private'},
        follow_redirects=False,
    )
    assert resp.status_code == 302

    with app.app_context():
        folder = db.session.get(CredentialFolder, folder_id)
        cred = db.session.get(Credential, cred_id)
        assert folder.name == 'Server Privat'
        assert folder.visibility == 'private'
        assert folder.team_id is None
        assert cred.visibility == 'private'
        assert cred.team_id is None


def test_create_form_shows_speicherort_and_saves_bereich_and_folder(app, client, cred_setup):
    _login(client)
    team_id = cred_setup['team_id']

    with app.app_context():
        priv_folder = CredentialFolder(
            name='Banking',
            visibility='private',
            created_by=cred_setup['user_id'],
        )
        team_folder = CredentialFolder(
            name='DevOps',
            visibility='team',
            team_id=team_id,
            created_by=cred_setup['user_id'],
        )
        db.session.add_all([priv_folder, team_folder])
        db.session.commit()
        team_folder_id = team_folder.id

    # GET /credentials/create shows Speicherort with "Bereich / Ordner"
    resp = client.get('/credentials/create')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'name="storage_location"' in html
    assert 'Speicherort' in html
    assert 'Privat / Banking' in html
    assert 'Team Alpha / DevOps' in html
    assert 'name="folder_id"' not in html

    # POST with storage_location = folder:<team_folder_id>
    resp = client.post(
        '/credentials/create',
        data={
            'website_name': 'GitLab',
            'website_url': 'https://gitlab.example.com',
            'username': 'devops',
            'password': 'super-secret-password',
            'storage_location': f'folder:{team_folder_id}',
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302

    with app.app_context():
        cred = Credential.query.filter_by(website_name='GitLab').first()
        assert cred is not None
        assert cred.folder_id == team_folder_id
        assert cred.visibility == 'team'
        assert cred.team_id == team_id
        cred_id = cred.id

    # POST edit with storage_location = scope:private
    resp = client.post(
        f'/credentials/edit/{cred_id}',
        data={
            'website_name': 'GitLab',
            'website_url': 'https://gitlab.example.com',
            'username': 'devops',
            'password': '',
            'storage_location': 'scope:private',
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302

    with app.app_context():
        cred = db.session.get(Credential, cred_id)
        assert cred.folder_id is None
        assert cred.visibility == 'private'
        assert cred.team_id is None


def test_pin_entry_type_create_edit_and_portal_logo(app, client, cred_setup):
    from app.models.settings import SystemSettings
    from app.utils.system_settings_cache import invalidate_system_settings_cache

    with app.app_context():
        db.session.add(SystemSettings(key='portal_logo', value='portal_logo_test.png'))
        db.session.commit()
        invalidate_system_settings_cache()

    _login(client)

    # GET /credentials/create?type=pin pre-selects PIN / Passwort
    resp = client.get('/credentials/create?type=pin')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'id="entryTypePin"' in html
    assert 'name="entry_type"' in html

    # POST pin entry without website_url and username
    resp = client.post(
        '/credentials/create',
        data={
            'entry_type': 'pin',
            'website_name': 'Tresor Hauptraum',
            'password': '482910',
            'notes': 'Code für den Haupttresor',
            'storage_location': 'scope:private',
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302

    with app.app_context():
        cred = Credential.query.filter_by(website_name='Tresor Hauptraum').first()
        assert cred is not None
        assert cred.entry_type == 'pin'
        assert cred.website_url == ''
        assert cred.username == ''
        assert cred.notes == 'Code für den Haupttresor'
        cred_id = cred.id

    # Index renders PIN entry with portal logo and description
    resp = client.get('/credentials/')
    assert resp.status_code == 200
    index_html = resp.get_data(as_text=True)
    assert 'Tresor Hauptraum' in index_html
    assert 'Code für den Haupttresor' in index_html
    assert 'portal_logo_test.png' in index_html

    # Edit PIN entry
    resp = client.post(
        f'/credentials/edit/{cred_id}',
        data={
            'entry_type': 'pin',
            'website_name': 'Tresor Keller',
            'password': '',
            'notes': 'Aktualisierte Beschreibung',
            'storage_location': 'scope:private',
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302

    with app.app_context():
        cred = db.session.get(Credential, cred_id)
        assert cred.entry_type == 'pin'
        assert cred.website_name == 'Tresor Keller'
        assert cred.notes == 'Aktualisierte Beschreibung'


def test_credentials_filter_and_sort(app, client, cred_setup):
    _login(client)
    key = Fernet.generate_key()

    with app.app_context():
        c1 = Credential(
            entry_type='website',
            website_name='Alpha Portal',
            website_url='https://alpha.example.com',
            username='alice',
            visibility='private',
            created_by=cred_setup['user_id'],
        )
        c1.set_password('pw1', key)
        c2 = Credential(
            entry_type='pin',
            website_name='Zeta PIN',
            website_url='',
            username='',
            notes='Eingangstür',
            visibility='private',
            created_by=cred_setup['user_id'],
        )
        c2.set_password('9988', key)
        db.session.add_all([c1, c2])
        db.session.commit()

    # Filter dropdown is rendered next to view toggle and PIN card falls back to app_logo
    resp = client.get('/credentials/')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'credentialsFilterDropdownBtn' in html
    assert 'credentials-portal-logo' in html
    assert 'Alpha Portal' in html
    assert 'Zeta PIN' in html

    # Filter by type=pin
    resp = client.get('/credentials/?type=pin')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'Zeta PIN' in html
    assert 'Alpha Portal' not in html
    assert 'mod-filter-indicator' in html
    assert 'mod-filter-menu' in html
    assert 'data-mod-pill-select' in html
    assert 'inventory_pill_select.js' in html

    # Filter by type=website
    resp = client.get('/credentials/?type=website')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'Alpha Portal' in html
    assert 'Zeta PIN' not in html

    # Sort name_desc puts Zeta PIN before Alpha Portal
    resp = client.get('/credentials/?sort=name_desc')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert html.index('Zeta PIN') < html.index('Alpha Portal')


def test_team_and_public_credentials_editable_by_other_users_with_access(app, client, cred_setup):
    from app.blueprints.credentials import get_encryption_key
    from app.utils.module_visibility import can_edit_item

    team_id = cred_setup['team_id']

    with app.app_context():
        key = get_encryption_key()
        member = User(
            email='member@example.com',
            first_name='Team',
            last_name='Member',
            is_admin=False,
            is_active=True,
            is_email_confirmed=True,
            has_full_access=True,
        )
        member.set_password('TestPass123!')
        outsider = User(
            email='outsider@example.com',
            first_name='Out',
            last_name='Sider',
            is_admin=False,
            is_active=True,
            is_email_confirmed=True,
            has_full_access=True,
        )
        outsider.set_password('TestPass123!')
        db.session.add_all([member, outsider])
        db.session.flush()
        db.session.add(TeamMember(team_id=team_id, user_id=member.id))

        team_cred = Credential(
            website_url='https://team.example.com',
            website_name='Team App',
            username='team_old',
            visibility='team',
            team_id=team_id,
            created_by=cred_setup['user_id'],
        )
        team_cred.set_password('old-team-pw', key)

        public_cred = Credential(
            website_url='https://public.example.com',
            website_name='Public App',
            username='pub_old',
            visibility='public',
            created_by=cred_setup['user_id'],
        )
        public_cred.set_password('old-pub-pw', key)

        private_cred = Credential(
            website_url='https://private.example.com',
            website_name='Private App',
            username='priv_old',
            visibility='private',
            created_by=cred_setup['user_id'],
        )
        private_cred.set_password('old-priv-pw', key)

        db.session.add_all([team_cred, public_cred, private_cred])
        db.session.commit()

        team_cred_id = team_cred.id
        public_cred_id = public_cred.id
        private_cred_id = private_cred.id

        assert can_edit_item(member, team_cred, 'credentials') is True
        assert can_edit_item(member, public_cred, 'credentials') is True
        assert can_edit_item(member, private_cred, 'credentials') is False
        assert can_edit_item(outsider, team_cred, 'credentials') is False
        assert can_edit_item(outsider, public_cred, 'credentials') is True
        assert can_edit_item(outsider, private_cred, 'credentials') is False

    # Team member edits team credential (changes username and password)
    _login(client, email='member@example.com')
    resp = client.post(
        f'/credentials/edit/{team_cred_id}',
        data={
            'website_name': 'Team App',
            'website_url': 'https://team.example.com',
            'username': 'team_new',
            'password': 'new-team-pw',
            'storage_location': f'scope:team:{team_id}',
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302

    with app.app_context():
        updated_team = db.session.get(Credential, team_cred_id)
        assert updated_team.username == 'team_new'
        assert updated_team.get_password(key) == 'new-team-pw'

    # Outsider cannot edit team or private credential, but can edit public credential
    resp_logout = client.post('/logout', follow_redirects=True)
    assert resp_logout.status_code == 200
    _login(client, email='outsider@example.com')

    resp = client.post(
        f'/credentials/edit/{team_cred_id}',
        data={
            'website_name': 'Hacked',
            'website_url': 'https://team.example.com',
            'username': 'hacked',
            'password': 'hacked-pw',
            'storage_location': 'scope:public',
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    with app.app_context():
        still_team = db.session.get(Credential, team_cred_id)
        assert still_team.username == 'team_new'
        assert still_team.get_password(key) == 'new-team-pw'

    resp = client.post(
        f'/credentials/edit/{private_cred_id}',
        data={
            'website_name': 'Hacked',
            'website_url': 'https://private.example.com',
            'username': 'hacked',
            'password': 'hacked-pw',
            'storage_location': 'scope:public',
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    with app.app_context():
        still_priv = db.session.get(Credential, private_cred_id)
        assert still_priv.username == 'priv_old'
        assert still_priv.get_password(key) == 'old-priv-pw'

    resp = client.post(
        f'/credentials/edit/{public_cred_id}',
        data={
            'website_name': 'Public App',
            'website_url': 'https://public.example.com',
            'username': 'pub_new',
            'password': 'new-pub-pw',
            'storage_location': 'scope:public',
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    with app.app_context():
        updated_pub = db.session.get(Credential, public_cred_id)
        assert updated_pub.username == 'pub_new'
        assert updated_pub.get_password(key) == 'new-pub-pw'
