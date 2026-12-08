"""Tests for 'Deleted User' sentinel transfer on account deletion and ownership claiming."""

from app import db
from app.models.comment import Comment
from app.models.kanban import KanbanBoard
from app.models.shortlink import ShortLink
from app.models.team import Team, TeamMember
from app.models.user import User
from app.models.wiki import WikiPage
from app.utils.account_deletion import (
    DELETED_USER_EMAIL,
    erase_user_account,
    get_or_create_deleted_user,
    is_deleted_user_sentinel,
)
from app.utils.ownership_claim import claim_resource_ownership, list_claimable_resources_for_user


def _make_user(email: str, first: str = 'Test', last: str = 'User', *, admin: bool = False) -> User:
    u = User(
        email=email,
        first_name=first,
        last_name=last,
        is_active=True,
        is_admin=admin,
        is_email_confirmed=True,
        has_full_access=True,
    )
    u.set_password('StrongPass!12345')
    db.session.add(u)
    db.session.flush()
    return u


def test_erase_transfers_shared_content_to_deleted_user_and_allows_claim(app, client):
    with app.app_context():
        import app.models.passkey  # ensure user_passkeys table is registered before create_all
        db.create_all()
        leaver = _make_user('leaver@example.com', 'Max', 'Mustermann')
        colleague = _make_user('colleague@example.com', 'Erika', 'Musterfrau')
        third_user = _make_user('third@example.com', 'Alex', 'Third')

        team = Team(name='Alpha Team', color='#123456')
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=leaver.id))
        db.session.add(TeamMember(team_id=team.id, user_id=colleague.id))
        db.session.add(TeamMember(team_id=team.id, user_id=third_user.id))

        team_board = KanbanBoard(
            title='Team Alpha Board',
            visibility='team',
            team_id=team.id,
            created_by=leaver.id,
        )
        private_board = KanbanBoard(
            title='Leaver Private Board',
            visibility='private',
            created_by=leaver.id,
        )
        wiki = WikiPage(
            title='Team Handbuch',
            slug='team-handbuch',
            content='Wichtige Doku',
            file_path='team-handbuch.md',
            created_by=leaver.id,
        )
        shortlink = ShortLink(
            slug='team-link',
            target_url='https://example.org',
            created_by=leaver.id,
        )
        db.session.add_all([team_board, private_board, wiki, shortlink])
        db.session.flush()

        comment = Comment(
            content_type='wiki',
            content_id=wiki.id,
            content='Hilfreicher Kommentar',
            author_id=leaver.id,
        )
        db.session.add(comment)
        db.session.commit()

        leaver_id = leaver.id
        team_board_id = team_board.id
        private_board_id = private_board.id
        wiki_id = wiki.id
        shortlink_id = shortlink.id
        comment_id = comment.id

        erase_user_account(leaver)
        db.session.commit()

        # Leaver is gone
        assert db.session.get(User, leaver_id) is None

        # Sentinel exists with display name "Deleted User" and cannot log in
        sentinel = get_or_create_deleted_user()
        assert sentinel.email == DELETED_USER_EMAIL
        assert sentinel.full_name == 'Deleted User'
        assert sentinel.is_active is False
        assert is_deleted_user_sentinel(sentinel) is True

        # Shared/team resources remain intact and owned by sentinel
        board_after = db.session.get(KanbanBoard, team_board_id)
        assert board_after is not None
        assert board_after.created_by == sentinel.id
        assert db.session.get(WikiPage, wiki_id).created_by == sentinel.id
        assert db.session.get(ShortLink, shortlink_id).created_by == sentinel.id
        assert db.session.get(Comment, comment_id).author_id == sentinel.id

        # Colleague sees team board in claimable list, but NOT leaver's private board
        claimable = list_claimable_resources_for_user(colleague)
        claimable_pairs = {(item['resource_type'], item['resource_id']) for item in claimable}
        assert ('kanban_board', team_board_id) in claimable_pairs
        assert ('kanban_board', private_board_id) not in claimable_pairs

        # Colleague cannot claim someone else's private board
        ok_priv, code_priv, _ = claim_resource_ownership(colleague, 'kanban_board', private_board_id)
        assert ok_priv is False
        assert code_priv == 'forbidden'

        # Colleague claims the team board
        ok, code, claimed = claim_resource_ownership(colleague, 'kanban_board', team_board_id)
        assert ok is True
        assert code == 'ok'
        assert claimed.created_by == colleague.id

        # Third user cannot re-claim an already claimed board
        ok2, code2, _ = claim_resource_ownership(third_user, 'kanban_board', team_board_id)
        assert ok2 is False
        assert code2 == 'already_claimed'


def test_legal_links_in_profile_menu_and_register_consent(app, client):
    with app.app_context():
        db.create_all()
        user = _make_user('navcheck@example.com', 'Nav', 'Check')
        db.session.commit()
        user_id = user.id

    # Registration requires privacy_accepted checkbox
    resp_get = client.get('/register')
    assert resp_get.status_code == 200
    assert b'name="privacy_accepted"' in resp_get.data

    resp_post = client.post(
        '/register',
        data={
            'email': 'newuser@example.com',
            'first_name': 'New',
            'last_name': 'User',
            'password': 'StrongPass!12345',
            'password_confirm': 'StrongPass!12345',
        },
        follow_redirects=False,
    )
    assert resp_post.status_code == 200
    with app.app_context():
        assert User.query.filter_by(email='newuser@example.com').first() is None

    # Logged-in profile menu contains subtle Datenschutz / AGB / Impressum links
    dash = client.post(
        '/login',
        data={'email': 'navcheck@example.com', 'password': 'StrongPass!12345'},
        follow_redirects=True,
    )
    assert dash.status_code == 200
    assert b'account-popup-legal' in dash.data
    assert b'/datenschutz' in dash.data
    assert b'/terms' in dash.data
    assert b'/impressum' in dash.data


def test_user_data_export_and_cookie_consent_retention(app):
    from datetime import datetime, timedelta
    from app.models.cookie_consent import CookieConsentLog
    from app.utils.access_log_retention import purge_expired_access_logs
    from app.utils.user_data_export import build_user_data_export

    with app.app_context():
        db.create_all()
        user = _make_user('exportcheck@example.com', 'Export', 'Check')
        db.session.flush()

        old_consent = CookieConsentLog(
            user_id=user.id,
            anon_id='old-anon-id',
            consent_version=1,
            necessary=True,
            functional=False,
            analytics=False,
            created_at=datetime.utcnow() - timedelta(days=400),
        )
        fresh_consent = CookieConsentLog(
            user_id=user.id,
            anon_id='fresh-anon-id',
            consent_version=1,
            necessary=True,
            functional=True,
            analytics=False,
            created_at=datetime.utcnow(),
        )
        db.session.add_all([old_consent, fresh_consent])
        db.session.commit()

        payload = build_user_data_export(user)
        for key in (
            'comments', 'todos', 'wiki', 'kanban', 'emails',
            'events', 'protocols', 'meetings', 'duty_roster',
            'booking_personal', 'keys', 'creative_and_links',
        ):
            assert key in payload

        res = purge_expired_access_logs()
        assert res['deleted_cookie_consent_logs'] >= 1
        assert CookieConsentLog.query.filter_by(anon_id='old-anon-id').first() is None
        assert CookieConsentLog.query.filter_by(anon_id='fresh-anon-id').first() is not None

