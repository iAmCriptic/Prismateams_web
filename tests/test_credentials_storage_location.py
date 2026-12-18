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


def test_credentials_rejects_unsafe_url_schemes_and_protects_template(app, client, cred_setup):
    from app.blueprints.credentials import get_encryption_key

    _login(client)
    team_id = cred_setup['team_id']

    # Create with javascript: URL must be rejected
    resp = client.post(
        '/credentials/create',
        data={
            'website_name': 'XSS Attempt',
            'website_url': 'javascript:alert(1)',
            'username': 'attacker',
            'password': 'secret',
            'storage_location': f'scope:team:{team_id}',
        },
        follow_redirects=False,
    )
    assert resp.status_code == 200
    with app.app_context():
        assert Credential.query.filter_by(website_name='XSS Attempt').first() is None

    # Legacy DB row with javascript: URL must not be rendered as clickable href
    with app.app_context():
        key = get_encryption_key()
        legacy = Credential(
            website_name='Legacy Unsafe',
            website_url='javascript:alert(document.cookie)',
            username='user',
            visibility='private',
            created_by=cred_setup['user_id'],
        )
        legacy.set_password('pw123', key)
        db.session.add(legacy)
        db.session.commit()
        legacy_id = legacy.id

    index_resp = client.get('/credentials/')
    assert index_resp.status_code == 200
    html = index_resp.get_data(as_text=True)
    assert 'href="javascript:' not in html

    # Edit with data: URL must also be rejected
    edit_resp = client.post(
        f'/credentials/edit/{legacy_id}',
        data={
            'website_name': 'Legacy Unsafe',
            'website_url': 'data:text/html,<script>alert(1)</script>',
            'username': 'user',
            'password': '',
            'storage_location': 'scope:private',
        },
        follow_redirects=False,
    )
    assert edit_resp.status_code == 302
    with app.app_context():
        unchanged = db.session.get(Credential, legacy_id)
        assert unchanged.website_url == 'javascript:alert(document.cookie)'


def test_move_credential_blocks_unauthorized_folder_and_private_hijack(app, client, cred_setup):
    from app.blueprints.credentials import get_encryption_key

    team_id = cred_setup['team_id']
    with app.app_context():
        key = get_encryption_key()
        member = User(
            email='mover@example.com',
            first_name='Team',
            last_name='Mover',
            is_admin=False,
            is_active=True,
            is_email_confirmed=True,
            has_full_access=True,
        )
        member.set_password('TestPass123!')
        db.session.add(member)
        db.session.flush()
        db.session.add(TeamMember(team_id=team_id, user_id=member.id))

        member_private_folder = CredentialFolder(
            name='Member Private',
            visibility='private',
            created_by=member.id,
        )
        admin_private_folder = CredentialFolder(
            name='Admin Private',
            visibility='private',
            created_by=cred_setup['user_id'],
        )
        team_cred = Credential(
            website_name='Shared Team App',
            website_url='https://team.example.com',
            username='teamuser',
            visibility='team',
            team_id=team_id,
            created_by=cred_setup['user_id'],
        )
        team_cred.set_password('team-secret', key)
        db.session.add_all([member_private_folder, admin_private_folder, team_cred])
        db.session.commit()
        member_priv_id = member_private_folder.id
        admin_priv_id = admin_private_folder.id
        team_cred_id = team_cred.id

    _login(client, email='mover@example.com')

    # Moving a team credential created by someone else into own private folder must be denied
    resp = client.post(
        f'/credentials/move/{team_cred_id}',
        json={'folder_id': member_priv_id},
    )
    assert resp.status_code == 403

    # Moving into an inaccessible folder must be denied (not silently moved to root)
    resp = client.post(
        f'/credentials/move/{team_cred_id}',
        json={'folder_id': admin_priv_id},
    )
    assert resp.status_code == 403

    with app.app_context():
        cred = db.session.get(Credential, team_cred_id)
        assert cred.visibility == 'team'
        assert cred.team_id == team_id


def test_edit_does_not_embed_plaintext_password_and_sets_no_store_headers(app, client, cred_setup):
    from app.blueprints.credentials import get_encryption_key

    with app.app_context():
        key = get_encryption_key()
        cred = Credential(
            website_name='Secret Vault',
            website_url='https://vault.example.com',
            username='vault_admin',
            visibility='private',
            created_by=cred_setup['user_id'],
        )
        cred.set_password('UltraSecretValue987!', key)
        db.session.add(cred)
        db.session.commit()
        cred_id = cred.id

    _login(client)

    edit_get = client.get(f'/credentials/edit/{cred_id}')
    assert edit_get.status_code == 200
    assert 'UltraSecretValue987!' not in edit_get.get_data(as_text=True)
    assert 'no-store' in (edit_get.headers.get('Cache-Control') or '')
    assert edit_get.headers.get('Pragma') == 'no-cache'

    reveal_resp = client.get(f'/credentials/view-password/{cred_id}')
    assert reveal_resp.status_code == 200
    assert reveal_resp.get_json()['password'] == 'UltraSecretValue987!'
    assert 'no-store' in (reveal_resp.headers.get('Cache-Control') or '')
    assert reveal_resp.headers.get('Pragma') == 'no-cache'


def test_admin_cannot_claim_deleted_users_private_credentials(app, cred_setup):
    from app.blueprints.credentials import get_encryption_key
    from app.utils.account_deletion import get_or_create_deleted_user
    from app.utils.ownership_claim import can_user_claim_resource

    with app.app_context():
        key = get_encryption_key()
        admin = db.session.get(User, cred_setup['user_id'])
        sentinel = get_or_create_deleted_user()

        priv_folder = CredentialFolder(
            name='Deleted Private Folder',
            visibility='private',
            created_by=sentinel.id,
        )
        priv_cred = Credential(
            website_name='Deleted Private Secret',
            website_url='https://private.example.com',
            username='leaver',
            visibility='private',
            created_by=sentinel.id,
        )
        priv_cred.set_password('leaver-secret', key)
        team_cred = Credential(
            website_name='Deleted Team Secret',
            website_url='https://team.example.com',
            username='team_leaver',
            visibility='team',
            team_id=cred_setup['team_id'],
            created_by=sentinel.id,
        )
        team_cred.set_password('team-secret', key)
        db.session.add_all([priv_folder, priv_cred, team_cred])
        db.session.commit()

        assert can_user_claim_resource(admin, 'credential_folder', priv_folder) is False
        assert can_user_claim_resource(admin, 'credential', priv_cred) is False
        assert can_user_claim_resource(admin, 'credential', team_cred) is True


def test_backup_export_does_not_contain_plaintext_password_and_roundtrips(app, cred_setup):
    from app.blueprints.credentials import get_encryption_key
    from app.utils.backup.export import export_credentials
    from app.utils.backup.import_comms import import_credentials

    with app.app_context():
        key = get_encryption_key()
        admin = db.session.get(User, cred_setup['user_id'])
        cred = Credential(
            website_name='BackupVault',
            website_url='https://backup.example.com',
            username='bkp_user',
            visibility='private',
            created_by=admin.id,
        )
        cred.set_password('BackupPlaintextSecret!', key)
        db.session.add(cred)
        db.session.commit()

        exported = export_credentials()
        item = next(x for x in exported if x['website_name'] == 'BackupVault')
        assert 'password' not in item
        assert item['password_encrypted']
        assert 'BackupPlaintextSecret!' not in item['password_encrypted']

        db.session.delete(cred)
        db.session.commit()

        import_credentials(
            [item],
            user_map={admin.email: admin.id},
            current_user_id=admin.id,
        )
        db.session.commit()

        restored = Credential.query.filter_by(website_name='BackupVault').first()
        assert restored is not None
        assert restored.get_password(key) == 'BackupPlaintextSecret!'


def test_favicon_url_blocks_internal_hostnames_and_ips():
    from app.blueprints.credentials import get_favicon_url

    assert get_favicon_url('https://192.168.1.10/login') is None
    assert get_favicon_url('http://10.0.0.5:8080/') is None
    assert get_favicon_url('http://[fd00::1]/admin') is None
    assert get_favicon_url('https://intranet/portal') is None
    assert get_favicon_url('https://gitlab.internal/users/sign_in') is None
    assert get_favicon_url('https://router.lan/') is None
    assert get_favicon_url('https://printer.local/') is None
    assert get_favicon_url('https://github.com/login') == 'https://www.google.com/s2/favicons?domain=github.com&sz=32'


def test_view_password_rate_limit(monkeypatch):
    from config import TestingConfig
    from app import create_app, limiter
    from app.blueprints.credentials import get_encryption_key

    monkeypatch.setenv('RATELIMIT_ENABLED', 'true')
    monkeypatch.setenv('CREDENTIAL_ENCRYPTION_KEY', Fernet.generate_key().decode())
    monkeypatch.setattr(TestingConfig, 'RATELIMIT_ENABLED', True)
    rl_app = create_app('testing')
    rl_app.config.update({
        'TESTING': True,
        'WTF_CSRF_ENABLED': False,
        'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
        'RATELIMIT_ENABLED': True,
    })

    try:
        with rl_app.app_context():
            db.create_all()
            key = get_encryption_key()
            user = User(
                email='rl_tester@example.com',
                first_name='RL',
                last_name='Tester',
                is_admin=False,
                is_active=True,
                is_email_confirmed=True,
                has_full_access=True,
            )
            user.set_password('TestPass123!')
            db.session.add(user)
            db.session.flush()

            cred = Credential(
                website_name='RateLimitTest',
                website_url='https://example.com',
                username='rl_user',
                visibility='private',
                created_by=user.id,
            )
            cred.set_password('rl-secret', key)
            db.session.add(cred)
            db.session.commit()
            cred_id = cred.id

        rl_client = rl_app.test_client()
        _login(rl_client, email='rl_tester@example.com')
        statuses = [rl_client.get(f'/credentials/view-password/{cred_id}').status_code for _ in range(32)]
        assert statuses[:30] == [200] * 30
        assert 429 in statuses[30:]
    finally:
        limiter.enabled = False
        with rl_app.app_context():
            db.session.remove()
            db.drop_all()
