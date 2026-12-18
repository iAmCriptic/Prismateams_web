import uuid
from app import db
from app.models.settings import SystemSettings
from app.models.user import User
from app.models.wiki import WikiCategory, WikiPage, WikiTag


def _login_wiki_user(client, app):
    email = f'wiki_filter_{uuid.uuid4().hex[:8]}@example.com'
    with app.app_context():
        s = SystemSettings.query.filter_by(key='module_wiki').first()
        if not s:
            db.session.add(SystemSettings(key='module_wiki', value='True'))
        else:
            s.value = 'True'
        user = User(
            email=email,
            first_name='Wiki',
            last_name='Tester',
            is_admin=True,
            has_full_access=True,
            is_active=True,
            is_email_confirmed=True,
        )
        user.set_password('Secret123!@#')
        db.session.add(user)
        db.session.commit()
        user_id = user.id

    client.post('/login', data={'email': email, 'password': 'Secret123!@#'}, follow_redirects=True)
    return user_id


def test_wiki_index_toolbar_filter_and_sort(client, app):
    user_id = _login_wiki_user(client, app)

    with app.app_context():
        cat = WikiCategory(name=f'Cat-{uuid.uuid4().hex[:6]}')
        tag = WikiTag(name=f'tag-{uuid.uuid4().hex[:6]}')
        db.session.add_all([cat, tag])
        db.session.flush()

        p_alpha = WikiPage(
            title='Alpha Page',
            slug=f'alpha-{uuid.uuid4().hex[:6]}',
            content='Alpha content',
            file_path='/tmp/alpha.md',
            category_id=cat.id,
            created_by=user_id,
            visibility='public',
        )
        p_alpha.tags.append(tag)
        p_zeta = WikiPage(
            title='Zeta Page',
            slug=f'zeta-{uuid.uuid4().hex[:6]}',
            content='Zeta content',
            file_path='/tmp/zeta.md',
            created_by=user_id,
            visibility='public',
        )
        db.session.add_all([p_alpha, p_zeta])
        db.session.commit()
        cat_id = cat.id
        tag_id = tag.id

    resp = client.get('/wiki/')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'id="wikiFilterDropdownBtn"' in html
    assert 'id="wikiFilterDropdownBtnMobile"' in html
    assert 'id="wikiSortSelect"' in html
    assert 'mod-sidebar-tools' not in html

    resp_sorted = client.get('/wiki/?sort=title_asc')
    assert resp_sorted.status_code == 200
    html_sorted = resp_sorted.get_data(as_text=True)
    assert html_sorted.index('Alpha Page') < html_sorted.index('Zeta Page')

    resp_desc = client.get('/wiki/?sort=title_desc')
    assert resp_desc.status_code == 200
    html_desc = resp_desc.get_data(as_text=True)
    assert html_desc.index('Zeta Page') < html_desc.index('Alpha Page')

    resp_filtered = client.get(f'/wiki/?category={cat_id}&tag={tag_id}')
    assert resp_filtered.status_code == 200
    html_filtered = resp_filtered.get_data(as_text=True)
    assert 'Alpha Page' in html_filtered
    assert 'Zeta Page' not in html_filtered
