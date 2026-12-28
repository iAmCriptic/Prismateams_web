"""Black-box acceptance & regression tests for the Surveys module overhaul (R1-R4)."""

from __future__ import annotations

import base64
import csv
import io
import re
import zlib
from datetime import datetime, timedelta

import pytest

from app import db
from app.models.survey import (
    DEFAULT_SURVEY_SETTINGS,
    Survey,
    SurveyAnswer,
    SurveyEmailVerification,
    SurveyLogicRule,
    SurveyPage,
    SurveyQuestion,
    SurveyResponse,
    SurveyResponseLock,
)
from app.models.team import Team, TeamMember
from app.models.user import User


def _make_user(
    email: str,
    *,
    first_name: str = 'Survey',
    last_name: str = 'Tester',
    full_access: bool = True,
    is_admin: bool = False,
) -> User:
    user = User(
        email=email,
        first_name=first_name,
        last_name=last_name,
        is_active=True,
        is_admin=is_admin,
        is_email_confirmed=True,
        has_full_access=full_access,
        can_access_public=True,
        can_access_team=True,
        can_access_private=True,
    )
    user.set_password('StrongPass#2026!')
    db.session.add(user)
    db.session.commit()
    return user


def _login(client, email: str, password: str = 'StrongPass#2026!'):
    client.post('/logout', follow_redirects=False)
    resp = client.post(
        '/login',
        data={'email': email, 'password': password},
        follow_redirects=False,
    )
    assert resp.status_code in (200, 302)
    return resp


def _create_survey(
    owner: User,
    *,
    title: str = 'Kundenfeedback 2026',
    description: str = 'Kurze Beschreibung',
    visibility: str = 'private',
    team_id: int | None = None,
    is_active: bool = True,
    is_anonymous: bool = False,
    is_publicly_fillable: bool = True,
    layout_mode: str = 'scroll',
    settings_overrides: dict | None = None,
) -> Survey:
    survey = Survey(
        title=title,
        description=description,
        created_by=owner.id,
        visibility=visibility,
        team_id=team_id,
        is_active=is_active,
        is_anonymous=is_anonymous,
        is_publicly_fillable=is_publicly_fillable,
        layout_mode=layout_mode,
    )
    settings = dict(DEFAULT_SURVEY_SETTINGS)
    settings['is_anonymous'] = is_anonymous
    if settings_overrides:
        settings.update(settings_overrides)
    survey.set_settings(settings)
    survey.ensure_public_token()
    db.session.add(survey)
    db.session.flush()
    page = SurveyPage(survey_id=survey.id, title='Seite 1', page_order=0)
    db.session.add(page)
    db.session.commit()
    return survey


def _add_question(
    page: SurveyPage,
    *,
    question_type: str = 'short_text',
    label: str = 'Frage 1',
    is_required: bool = False,
    order: int = 0,
    config: dict | None = None,
) -> SurveyQuestion:
    q = SurveyQuestion(
        page_id=page.id,
        question_type=question_type,
        label=label,
        is_required=is_required,
        question_order=order,
    )
    q.set_config(config or {})
    db.session.add(q)
    db.session.commit()
    return q


def _extract_pdf_text(pdf_bytes: bytes) -> str:
    """Decompress ReportLab PDF streams (FlateDecode / ASCII85+Flate) to inspect text."""
    chunks: list[str] = [pdf_bytes.decode('latin-1', errors='ignore')]
    for match in re.finditer(rb'stream\r?\n(.*?)endstream', pdf_bytes, flags=re.S):
        raw = match.group(1).strip()
        for candidate in (raw,):
            decoded = None
            if candidate.endswith(b'~>'):
                try:
                    a85 = base64.a85decode(candidate, adobe=True)
                    decoded = zlib.decompress(a85)
                except Exception:
                    decoded = None
            if decoded is None:
                try:
                    decoded = zlib.decompress(candidate)
                except zlib.error:
                    decoded = candidate
            chunks.append(decoded.decode('latin-1', errors='ignore'))
    return '\n'.join(chunks)


# ---------------------------------------------------------------------------
# R1: Dashboard Gridview & Hover Actions
# ---------------------------------------------------------------------------

def test_r1_dashboard_gridview_full_width_and_hover_actions(client, app):
    with app.app_context():
        owner = _make_user('r1_owner@example.com')
        s1 = _create_survey(owner, title='Umfrage Eins', is_active=True, is_anonymous=True)
        s2 = _create_survey(owner, title='Umfrage Zwei', is_active=False, is_publicly_fillable=False)
        s1_id, s2_id, s1_token = s1.id, s2.id, s1.public_token

    _login(client, 'r1_owner@example.com')
    resp = client.get('/surveys/')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    grid_match = re.search(
        r'<div id="gridView"[^>]*>(.*?)</div>\s*</div>\s*<div id="listViewContainer"',
        html,
        flags=re.S,
    )
    assert grid_match is not None
    grid_html = grid_match.group(1)

    assert '<div class="col-12" data-lazy-item' in grid_html
    assert 'col-md-6' not in grid_html
    assert 'col-lg-3' not in grid_html
    assert 'col-lg-4' not in grid_html

    assert 'mod-grid-hover-actions' in grid_html
    assert 'mod-dropdown-menu' in grid_html
    assert f'/surveys/{s1_id}' in grid_html
    assert f'/surveys/{s1_id}/edit' in grid_html
    assert f'/surveys/{s1_id}/results' in grid_html
    assert f'/surveys/{s1_id}/duplicate' in grid_html
    assert f'/surveys/fill/{s1_token}' in grid_html
    assert f'/surveys/{s2_id}/edit' in grid_html
    assert 'bg-light text-dark' not in html

    filtered = client.get('/surveys/?q=Eins')
    assert filtered.status_code == 200
    filtered_html = filtered.get_data(as_text=True)
    assert 'Umfrage Eins' in filtered_html
    assert 'Umfrage Zwei' not in filtered_html


# ---------------------------------------------------------------------------
# R2: Direct Open, Editor, Portal Pickers, Structure Persistence & Duplicate
# ---------------------------------------------------------------------------

def test_r2_open_survey_redirects_editor_and_view_only(client, app, monkeypatch):
    with app.app_context():
        owner = _make_user('r2_owner@example.com')
        viewer = _make_user('r2_viewer@example.com')
        survey = _create_survey(owner, title='Öffentliche Umfrage', visibility='public')
        survey_id = survey.id

    _login(client, 'r2_owner@example.com')
    resp_edit = client.get(f'/surveys/{survey_id}', follow_redirects=False)
    assert resp_edit.status_code == 302
    assert resp_edit.headers['Location'].endswith(f'/surveys/{survey_id}/edit')

    _login(client, 'r2_viewer@example.com')
    monkeypatch.setattr('app.blueprints.surveys.can_edit_item', lambda *a, **kw: False)
    resp_view = client.get(f'/surveys/{survey_id}', follow_redirects=False)
    assert resp_view.status_code == 302
    assert resp_view.headers['Location'].endswith(f'/surveys/{survey_id}/results')


def test_r2_toggle_active_persists_state(client, app):
    with app.app_context():
        owner = _make_user('r2_toggle@example.com')
        survey = _create_survey(owner, is_active=True)
        survey_id = survey.id

    _login(client, 'r2_toggle@example.com')
    r1 = client.post(f'/surveys/{survey_id}/toggle-active', json={})
    assert r1.status_code == 200
    assert r1.get_json() == {'ok': True, 'is_active': False}

    r2 = client.post(f'/surveys/{survey_id}/toggle-active', json={'is_active': True})
    assert r2.status_code == 200
    assert r2.get_json() == {'ok': True, 'is_active': True}

    with app.app_context():
        refreshed = db.session.get(Survey, survey_id)
        assert refreshed.is_active is True


def test_r2_editor_and_fill_include_portal_pickers_and_csrf(client, app):
    with app.app_context():
        owner = _make_user('r2_pickers@example.com')
        survey = _create_survey(owner, title='Picker Test', is_publicly_fillable=True)
        page = survey.pages[0]
        _add_question(
            page,
            question_type='dropdown',
            label='Abteilung',
            order=0,
            config={'options': [{'id': 'it', 'label': 'IT'}, {'id': 'hr', 'label': 'HR'}]},
        )
        _add_question(page, question_type='date', label='Datum', order=1)
        _add_question(page, question_type='time', label='Uhrzeit', order=2)
        _add_question(page, question_type='datetime', label='Termin', order=3)
        _add_question(page, question_type='color', label='Lieblingsfarbe', order=4, config={'default_color': '#22c55e'})
        survey_id, token = survey.id, survey.public_token

    _login(client, 'r2_pickers@example.com')
    edit_resp = client.get(f'/surveys/{survey_id}/edit')
    assert edit_resp.status_code == 200
    edit_html = edit_resp.get_data(as_text=True)
    assert 'mod-pill-btn--outline-muted' in edit_html
    assert 'bi-arrow-left' in edit_html
    assert 'id="settingThemeColor"' in edit_html
    assert 'id="settingStartsAt"' in edit_html
    assert 'id="settingEndsAt"' in edit_html
    assert 'data-mod-pill-datetime' in edit_html
    assert 'data-mod-pill-select' in edit_html
    assert 'survey_builder.js' in edit_html
    assert 'mod-color-picker.js' in edit_html

    fill_resp = client.get(f'/surveys/fill/{token}')
    assert fill_resp.status_code == 200
    fill_html = fill_resp.get_data(as_text=True)
    assert '<meta name="csrf-token"' in fill_html
    assert 'name="csrf_token"' in fill_html
    assert 'data-mod-pill-select' in fill_html
    assert 'data-mod-pill-datetime' in fill_html
    assert 'data-date-only="true"' in fill_html
    assert 'data-time-only="true"' in fill_html
    assert 'type="color"' in fill_html
    assert 'mod-color-picker.js' in fill_html
    assert 'mod-wheel-picker.js' in fill_html
    assert 'inventory_pill_select.js' in fill_html
    assert 'csrf.js' in fill_html


def test_r2_api_structure_saves_and_restores_all_fields(client, app):
    with app.app_context():
        owner = _make_user('r2_struct@example.com')
        survey = _create_survey(owner, title='Initial', is_active=True, is_anonymous=False)
        survey_id, token = survey.id, survey.public_token

    _login(client, 'r2_struct@example.com')
    payload = {
        'title': 'Überarbeitete Umfrage',
        'description': 'Mit allen neuen Feldtypen',
        'is_active': True,
        'is_anonymous': True,
        'layout_mode': 'pages',
        'settings': {
            'is_anonymous': True,
            'theme_color': '#14b8a6',
            'starts_at': '2026-01-01T08:00',
            'ends_at': '2030-12-31T23:59',
            'show_progress_bar': True,
            'confirmation_message': 'Vielen Dank!',
        },
        'pages': [
            {
                'id': -1,
                'title': 'Basisdaten',
                'description': 'Seite 1 Beschreibung',
                'page_order': 0,
                'show_title': True,
                'show_description': True,
                'questions': [
                    {
                        'id': -10,
                        'question_type': 'dropdown',
                        'label': 'Bereich',
                        'is_required': True,
                        'question_order': 0,
                        'config': {'options': [{'id': 'a', 'label': 'A'}, {'id': 'b', 'label': 'B'}]},
                    },
                    {'id': -11, 'question_type': 'date', 'label': 'Datum', 'is_required': False, 'question_order': 1, 'config': {}},
                    {'id': -12, 'question_type': 'time', 'label': 'Zeit', 'is_required': False, 'question_order': 2, 'config': {}},
                    {'id': -13, 'question_type': 'datetime', 'label': 'Datum+Zeit', 'is_required': False, 'question_order': 3, 'config': {}},
                    {'id': -14, 'question_type': 'color', 'label': 'Farbe', 'is_required': False, 'question_order': 4, 'config': {'default_color': '#3b82f6'}},
                ],
            },
            {
                'id': -2,
                'title': 'Details',
                'description': 'Seite 2 Beschreibung',
                'page_order': 1,
                'show_title': True,
                'show_description': False,
                'questions': [
                    {'id': -15, 'question_type': 'short_text', 'label': 'Kommentar', 'is_required': False, 'question_order': 0, 'config': {}},
                ],
            },
        ],
        'logic_rules': [
            {
                'source_question_id': -10,
                'operator': 'equals',
                'value': 'b',
                'action': 'skip_page',
                'target_page_id': -2,
            },
        ],
    }

    save_resp = client.post(f'/surveys/{survey_id}/api/structure', json=payload)
    assert save_resp.status_code == 200
    assert save_resp.get_json()['ok'] is True

    get_resp = client.get(f'/surveys/{survey_id}/api/structure')
    assert get_resp.status_code == 200
    restored = get_resp.get_json()
    assert restored['title'] == 'Überarbeitete Umfrage'
    assert restored['is_active'] is True
    assert restored['is_anonymous'] is True
    assert restored['layout_mode'] == 'pages'
    assert restored['settings']['theme_color'] == '#14b8a6'
    assert restored['settings']['starts_at'] == '2026-01-01T08:00'
    assert restored['settings']['ends_at'] == '2030-12-31T23:59'
    assert len(restored['pages']) == 2
    assert restored['pages'][0]['show_title'] is True
    assert restored['pages'][0]['show_description'] is True
    assert [q['question_type'] for q in restored['pages'][0]['questions']] == [
        'dropdown', 'date', 'time', 'datetime', 'color',
    ]
    assert len(restored['logic_rules']) == 1
    assert restored['logic_rules'][0]['action'] == 'skip_page'
    assert restored['logic_rules'][0]['target_page_id'] == restored['pages'][1]['id']

    # Multi-page fill keeps all pages in DOM for client stepping without losing inputs
    fill_html = client.get(f'/surveys/fill/{token}').get_data(as_text=True)
    assert f'data-page-id="{restored["pages"][0]["id"]}"' in fill_html
    assert f'data-page-id="{restored["pages"][1]["id"]}"' in fill_html
    assert '--accent-color: #14b8a6' in fill_html


def test_r2_duplicate_preserves_anonymity_page_ui_and_remaps_logic_rules(client, app):
    with app.app_context():
        owner = _make_user('r2_dup@example.com')
        survey = _create_survey(owner, title='Original', is_active=True, is_anonymous=True, is_publicly_fillable=True)
        p1 = survey.pages[0]
        p2 = SurveyPage(survey_id=survey.id, title='Seite 2', page_order=1)
        db.session.add(p2)
        db.session.flush()
        q1 = _add_question(
            p1,
            question_type='single_choice',
            label='Auswahl',
            config={'options': [{'id': 'ja', 'label': 'Ja'}, {'id': 'nein', 'label': 'Nein'}]},
        )
        q2 = _add_question(p2, question_type='short_text', label='Folgefrage')
        settings = survey.get_settings()
        settings['page_ui'] = {
            str(p1.id): {'show_title': True, 'show_description': False},
            str(p2.id): {'show_title': False, 'show_description': True},
        }
        survey.set_settings(settings)
        db.session.add(SurveyLogicRule(
            survey_id=survey.id,
            source_question_id=q1.id,
            operator='equals',
            value_json='"ja"',
            action='hide_question',
            target_question_id=q2.id,
        ))
        db.session.add(SurveyLogicRule(
            survey_id=survey.id,
            source_question_id=q1.id,
            operator='equals',
            value_json='"nein"',
            action='goto_page',
            target_page_id=p2.id,
        ))
        db.session.commit()
        orig_id, orig_p1, orig_p2, orig_q1, orig_q2 = survey.id, p1.id, p2.id, q1.id, q2.id

    _login(client, 'r2_dup@example.com')
    resp = client.post(f'/surveys/{orig_id}/duplicate', follow_redirects=False)
    assert resp.status_code == 302
    loc = resp.headers['Location']
    match = re.search(r'/surveys/(\d+)/edit$', loc)
    assert match is not None
    copy_id = int(match.group(1))
    assert copy_id != orig_id

    with app.app_context():
        copy = db.session.get(Survey, copy_id)
        assert copy.is_anonymous is True
        assert copy.is_active is False
        assert copy.is_publicly_fillable is False
        copy_pages = sorted(copy.pages, key=lambda p: p.page_order)
        assert len(copy_pages) == 2
        copy_p1, copy_p2 = copy_pages[0], copy_pages[1]
        assert copy_p1.id != orig_p1 and copy_p2.id != orig_p2
        copy_q1 = copy_p1.questions[0]
        copy_q2 = copy_p2.questions[0]
        assert copy_q1.id != orig_q1 and copy_q2.id != orig_q2

        copy_page_ui = copy.get_settings().get('page_ui', {})
        assert str(orig_p1) not in copy_page_ui
        assert str(orig_p2) not in copy_page_ui
        assert copy_page_ui[str(copy_p1.id)] == {'show_title': True, 'show_description': False}
        assert copy_page_ui[str(copy_p2.id)] == {'show_title': False, 'show_description': True}

        rules = sorted(copy.logic_rules, key=lambda r: r.id)
        assert len(rules) == 2
        by_action = {r.action: r for r in rules}
        assert by_action['hide_question'].source_question_id == copy_q1.id
        assert by_action['hide_question'].target_question_id == copy_q2.id
        assert by_action['goto_page'].source_question_id == copy_q1.id
        assert by_action['goto_page'].target_page_id == copy_p2.id


# ---------------------------------------------------------------------------
# R3: Results, Switchable Charts, Individual Responses & Strict Anonymity
# ---------------------------------------------------------------------------

def test_r3_results_renders_switchable_charts_and_api_distributions(client, app):
    with app.app_context():
        owner = _make_user('r3_owner@example.com')
        survey = _create_survey(owner, title='Auswertungs-Test', is_anonymous=False)
        page = survey.pages[0]
        q_drop = _add_question(
            page,
            question_type='dropdown',
            label='Lieblingsmodul',
            order=0,
            config={'options': [{'id': 'files', 'label': 'Dateien'}, {'id': 'chat', 'label': 'Chat'}]},
        )
        q_star = _add_question(
            page,
            question_type='rating_stars',
            label='Bewertung',
            order=1,
            config={'max_stars': 5},
        )
        q_color = _add_question(page, question_type='color', label='Farbe', order=2)

        for idx, (drop_v, star_v, col_v) in enumerate([
            ('files', '5', '#3b82f6'),
            ('files', '4', '#3b82f6'),
            ('chat', '3', '#22c55e'),
        ]):
            r = SurveyResponse(
                survey_id=survey.id,
                status='submitted',
                submitted_at=datetime(2026, 12, 1, 10, idx),
                respondent_email=f'p{idx}@example.com',
            )
            r.ensure_public_token()
            db.session.add(r)
            db.session.flush()
            db.session.add_all([
                SurveyAnswer(response_id=r.id, question_id=q_drop.id, value_text=drop_v),
                SurveyAnswer(response_id=r.id, question_id=q_star.id, value_text=star_v),
                SurveyAnswer(response_id=r.id, question_id=q_color.id, value_text=col_v),
            ])
        db.session.commit()
        survey_id, first_resp_id = survey.id, survey.responses[0].id

    _login(client, 'r3_owner@example.com')
    html_resp = client.get(f'/surveys/{survey_id}/results')
    assert html_resp.status_code == 200
    html = html_resp.get_data(as_text=True)
    assert 'data-global-chart-mode="pie"' in html
    assert 'data-global-chart-mode="bar"' in html
    assert 'data-global-chart-mode="list"' in html
    assert 'Säulendiagramm' in html
    assert 'data-chart-view="pie"' in html
    assert 'data-chart-view="bar"' in html
    assert 'data-chart-view="list"' in html
    assert 'class="surveys-svg-pie"' in html
    assert 'class="surveys-svg-bar"' in html
    assert 'id="resultsTabResponses"' in html
    assert f'/surveys/{survey_id}/results/{first_resp_id}' in html

    api_res = client.get(f'/surveys/{survey_id}/api/results')
    assert api_res.status_code == 200
    payload = api_res.get_json()
    assert payload['summary']['total_submitted'] == 3
    assert len(payload['responses']) == 3
    drop_stat = payload['summary']['question_stats'][0]
    assert drop_stat['distribution'][0]['label'] == 'Dateien'
    assert drop_stat['distribution'][0]['count'] == 2
    assert drop_stat['distribution'][1]['label'] == 'Chat'
    assert drop_stat['distribution'][1]['count'] == 1
    star_stat = payload['summary']['question_stats'][1]
    assert star_stat['average'] == 4.0

    detail_res = client.get(f'/surveys/{survey_id}/api/results/{first_resp_id}')
    assert detail_res.status_code == 200
    detail = detail_res.get_json()
    assert detail['id'] == first_resp_id
    assert len(detail['answers']) == 3


def test_r3_strict_anonymity_across_all_surfaces(client, app):
    secret_email = 'secret.participant@example.com'
    secret_first = 'Geheimer'
    secret_last = 'Inkognitomann'

    with app.app_context():
        owner = _make_user('r3_anon_owner@example.com')
        participant = _make_user(
            secret_email,
            first_name=secret_first,
            last_name=secret_last,
        )
        survey = _create_survey(
            owner,
            title='Streng Anonyme Umfrage',
            visibility='public',
            is_active=True,
            is_anonymous=True,
            is_publicly_fillable=True,
            settings_overrides={
                'is_anonymous': True,
                'one_response_per_user': True,
                'one_response_per_email': True,
            },
        )
        q = _add_question(survey.pages[0], question_type='short_text', label='Feedback', is_required=True)
        survey_id, token, q_id, participant_id = survey.id, survey.public_token, q.id, participant.id

    # 1. Authenticated internal fill submission
    _login(client, secret_email)
    get_internal = client.get(f'/surveys/{survey_id}/fill')
    assert get_internal.status_code == 200
    post_internal = client.post(
        f'/surveys/{survey_id}/fill',
        data={f'q_{q_id}': 'Anonyme interne Antwort'},
        follow_redirects=False,
    )
    assert post_internal.status_code == 200

    # Duplicate internal submission must be blocked by one_response_per_user lock
    dup_internal = client.get(f'/surveys/{survey_id}/fill')
    assert dup_internal.status_code == 200
    assert 'bereits' in dup_internal.get_data(as_text=True).lower() or 'already' in dup_internal.get_data(as_text=True).lower()

    # 2. Public fill submission with verified email in session (logged out)
    client.post('/logout', follow_redirects=False)
    with client.session_transaction() as sess:
        sess[f'survey_verified_{token}'] = secret_email

    get_pub = client.get(f'/surveys/fill/{token}')
    assert get_pub.status_code == 200
    # Even the draft created on GET must not record respondent_email when anonymous
    with app.app_context():
        drafts = SurveyResponse.query.filter_by(survey_id=survey_id, status='draft').all()
        assert all(d.respondent_email is None and d.user_id is None for d in drafts)

    post_pub = client.post(
        f'/surveys/fill/{token}/submit',
        data={f'q_{q_id}': 'Anonyme öffentliche Antwort'},
        follow_redirects=False,
    )
    assert post_pub.status_code == 302

    # Verify DB records contain ZERO identifying links
    with app.app_context():
        submitted = SurveyResponse.query.filter_by(survey_id=survey_id, status='submitted').order_by(SurveyResponse.id).all()
        assert len(submitted) == 2
        for resp_row in submitted:
            assert resp_row.user_id is None
            assert resp_row.respondent_email is None
            assert resp_row.email_verified_at is None
            assert resp_row.ip_hash is None
        locks = SurveyResponseLock.query.filter_by(survey_id=survey_id).all()
        assert len(locks) == 2
        assert all(lock.response_id is None for lock in locks)
        first_submitted_id = submitted[0].id

    # 3. Verify owner views, APIs, CSV, and PDF never expose participant identity
    _login(client, 'r3_anon_owner@example.com')

    for url in (
        f'/surveys/{survey_id}/results',
        f'/surveys/{survey_id}/results/{first_submitted_id}',
        f'/surveys/{survey_id}/api/results',
        f'/surveys/{survey_id}/api/results/{first_submitted_id}',
        f'/surveys/{survey_id}/export.csv',
    ):
        r = client.get(url)
        assert r.status_code == 200
        body = r.get_data(as_text=True)
        assert secret_email not in body
        assert secret_first not in body
        assert secret_last not in body
        assert 'ip_hash' not in body

    api_all = client.get(f'/surveys/{survey_id}/api/results').get_json()
    assert api_all['is_anonymous'] is True
    assert all(item['is_anonymous'] is True and item['respondent'] is None for item in api_all['responses'])

    api_one = client.get(f'/surveys/{survey_id}/api/results/{first_submitted_id}').get_json()
    assert api_one['is_anonymous'] is True
    assert api_one['respondent'] is None
    assert str(participant_id) not in str(api_one.get('respondent') or '')

    pdf_resp = client.get(f'/surveys/{survey_id}/export.pdf')
    assert pdf_resp.status_code == 200
    pdf_text = _extract_pdf_text(pdf_resp.data)
    assert secret_email not in pdf_text
    assert secret_first not in pdf_text
    assert secret_last not in pdf_text


def test_r3_non_anonymous_displays_user_attribution(client, app):
    with app.app_context():
        owner = _make_user('r3_ident_owner@example.com')
        participant = _make_user(
            'visible.user@example.com',
            first_name='Clara',
            last_name='Sichtbar',
        )
        survey = _create_survey(
            owner,
            title='Offene Mitarbeiterumfrage',
            visibility='public',
            is_active=True,
            is_anonymous=False,
        )
        q = _add_question(survey.pages[0], question_type='short_text', label='Meinung')
        survey_id, q_id = survey.id, q.id

    _login(client, 'visible.user@example.com')
    sub = client.post(f'/surveys/{survey_id}/fill', data={f'q_{q_id}': 'Alles gut'})
    assert sub.status_code == 200

    with app.app_context():
        resp_row = SurveyResponse.query.filter_by(survey_id=survey_id, status='submitted').first()
        assert resp_row is not None
        assert resp_row.user_id is not None
        resp_id = resp_row.id

    _login(client, 'r3_ident_owner@example.com')

    results_html = client.get(f'/surveys/{survey_id}/results').get_data(as_text=True)
    assert 'Clara Sichtbar' in results_html
    assert 'visible.user@example.com' in results_html

    detail_html = client.get(f'/surveys/{survey_id}/results/{resp_id}').get_data(as_text=True)
    assert 'Clara Sichtbar' in detail_html
    assert 'visible.user@example.com' in detail_html

    api_one = client.get(f'/surveys/{survey_id}/api/results/{resp_id}').get_json()
    assert api_one['is_anonymous'] is False
    assert api_one['respondent']['email'] == 'visible.user@example.com'
    assert api_one['respondent']['label'] == 'Clara Sichtbar'

    csv_body = client.get(f'/surveys/{survey_id}/export.csv').get_data(as_text=True)
    assert 'Clara Sichtbar' in csv_body
    assert 'visible.user@example.com' in csv_body

    pdf_text = _extract_pdf_text(client.get(f'/surveys/{survey_id}/export.pdf').data)
    assert 'Clara Sichtbar' in pdf_text


# ---------------------------------------------------------------------------
# R3: CSV & Apple-Compatible PDF Export
# ---------------------------------------------------------------------------

def test_r3_csv_export_bom_headers_and_formula_neutralization(client, app):
    with app.app_context():
        owner = _make_user('r3_csv@example.com')
        survey = _create_survey(owner, title='CSV Export & Formeltest', is_anonymous=True)
        q = _add_question(survey.pages[0], question_type='short_text', label='=SUM(A1)')
        for idx, payload in enumerate(['=1+1', '+cmd', '-cmd', '@evil']):
            r = SurveyResponse(survey_id=survey.id, status='submitted', submitted_at=datetime(2026, 12, 2, 12, idx))
            r.ensure_public_token()
            db.session.add(r)
            db.session.flush()
            db.session.add(SurveyAnswer(response_id=r.id, question_id=q.id, value_text=payload))
        db.session.commit()
        survey_id = survey.id

    _login(client, 'r3_csv@example.com')
    resp = client.get(f'/surveys/{survey_id}/export.csv')
    assert resp.status_code == 200
    assert resp.headers.get('Content-Type') == 'text/csv; charset=utf-8'
    assert resp.headers.get('X-Content-Type-Options') == 'nosniff'
    cd = resp.headers.get('Content-Disposition', '')
    assert 'attachment;' in cd
    assert 'filename="' in cd
    assert "filename*=UTF-8''" in cd

    raw_bytes = resp.data
    assert raw_bytes.startswith(b'\xef\xbb\xbf')
    text = raw_bytes.decode('utf-8-sig')
    rows = list(csv.reader(io.StringIO(text), delimiter=';'))
    assert len(rows) == 5  # header + 4 responses
    assert rows[0][-1].startswith("'")
    submitted_cells = {row[-1] for row in rows[1:]}
    assert submitted_cells == {"'=1+1", "'+cmd", "'-cmd", "'@evil"}


def test_r3_pdf_export_apple_headers_empty_and_special_chars(client, app):
    with app.app_context():
        owner = _make_user('r3_pdf@example.com')
        empty_survey = _create_survey(owner, title='Leere Umfrage', is_anonymous=True)
        _add_question(empty_survey.pages[0], question_type='short_text', label='Offene Frage')

        rich_survey = _create_survey(
            owner,
            title='Umfrage <Büro & Team> äöüß ÄÖÜ €',
            is_anonymous=False,
        )
        q_txt = _add_question(
            rich_survey.pages[0],
            question_type='short_text',
            label='Preis < 50€ & Kommentar > 0?',
        )
        q_choice = _add_question(
            rich_survey.pages[0],
            question_type='single_choice',
            label='Auswahl <Option>',
            order=1,
            config={'options': [{'id': 'o1', 'label': 'Grün & Weiß <10€>'}, {'id': 'o2', 'label': 'Blau'}]},
        )
        r = SurveyResponse(
            survey_id=rich_survey.id,
            status='submitted',
            submitted_at=datetime(2026, 12, 3, 14, 30),
            user_id=owner.id,
            respondent_email=owner.email,
        )
        r.ensure_public_token()
        db.session.add(r)
        db.session.flush()
        db.session.add_all([
            SurveyAnswer(response_id=r.id, question_id=q_txt.id, value_text='Top <Service> & 25€ äöüß'),
            SurveyAnswer(response_id=r.id, question_id=q_choice.id, value_text='o1'),
        ])
        db.session.commit()
        empty_id, rich_id = empty_survey.id, rich_survey.id

    _login(client, 'r3_pdf@example.com')

    for sid in (empty_id, rich_id):
        resp = client.get(f'/surveys/{sid}/export.pdf')
        assert resp.status_code == 200
        assert resp.headers.get('Content-Type') == 'application/pdf'
        assert 'charset' not in (resp.headers.get('Content-Type') or '').lower()
        assert resp.headers.get('X-Content-Type-Options') == 'nosniff'
        assert 'no-store' in (resp.headers.get('Cache-Control') or '')
        assert resp.headers.get('Pragma') == 'no-cache'
        assert resp.headers.get('Content-Length') == str(len(resp.data))

        cd = resp.headers.get('Content-Disposition', '')
        assert cd.startswith('attachment; filename="')
        assert "filename*=UTF-8''" in cd
        ascii_match = re.search(r'filename="([^"]+)"', cd)
        assert ascii_match is not None
        ascii_name = ascii_match.group(1)
        assert ascii_name.isascii()
        assert ascii_name.endswith('.pdf')

        data = resp.data
        assert len(data) > 500
        assert data.startswith(b'%PDF-')
        assert data.rstrip().endswith(b'%%EOF')

    rich_pdf_text = _extract_pdf_text(client.get(f'/surveys/{rich_id}/export.pdf').data)
    assert 'Service' in rich_pdf_text


# ---------------------------------------------------------------------------
# R4: Security, Validation & Status Enforcement
# ---------------------------------------------------------------------------

def test_r4_unauthenticated_api_returns_401_json(client, app):
    with app.app_context():
        owner = _make_user('r4_unauth@example.com')
        survey = _create_survey(owner)
        sid = survey.id

    for method, url in (
        ('GET', f'/surveys/{sid}/api/structure'),
        ('POST', f'/surveys/{sid}/api/structure'),
        ('POST', f'/surveys/{sid}/toggle-active'),
        ('POST', f'/surveys/{sid}/toggle-public-fill'),
        ('POST', f'/surveys/{sid}/header-image'),
        ('GET', f'/surveys/{sid}/api/results'),
        ('GET', f'/surveys/{sid}/api/results/1'),
    ):
        resp = client.open(url, method=method)
        assert resp.status_code == 401, f'{method} {url} returned {resp.status_code}'
        assert resp.is_json
        assert resp.get_json()['error'] == 'auth_required'


def test_r4_unauthorized_users_receive_403_not_302(client, app):
    with app.app_context():
        owner = _make_user('r4_owner@example.com')
        outsider = _make_user('r4_outsider@example.com', full_access=True)
        no_module = _make_user('r4_nomod@example.com', full_access=False)

        team = Team(name='Geheimteam')
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=owner.id))

        priv_survey = _create_survey(owner, title='Privat', visibility='private')
        team_survey = _create_survey(owner, title='Team', visibility='team', team_id=team.id)
        resp_row = SurveyResponse(survey_id=priv_survey.id, status='submitted', submitted_at=datetime.utcnow())
        resp_row.ensure_public_token()
        db.session.add(resp_row)
        db.session.commit()
        priv_id, team_id, resp_id = priv_survey.id, team_survey.id, resp_row.id

    for email in ('r4_nomod@example.com', 'r4_outsider@example.com'):
        _login(client, email)
        for sid in (priv_id, team_id):
            for method, url in (
                ('GET', f'/surveys/{sid}'),
                ('GET', f'/surveys/{sid}/edit'),
                ('GET', f'/surveys/{sid}/fill'),
                ('GET', f'/surveys/{sid}/results'),
                ('GET', f'/surveys/{sid}/export.csv'),
                ('GET', f'/surveys/{sid}/export.pdf'),
                ('GET', f'/surveys/{sid}/api/structure'),
                ('POST', f'/surveys/{sid}/api/structure'),
                ('GET', f'/surveys/{sid}/api/results'),
                ('POST', f'/surveys/{sid}/toggle-active'),
                ('POST', f'/surveys/{sid}/toggle-public-fill'),
                ('POST', f'/surveys/{sid}/duplicate'),
                ('POST', f'/surveys/{sid}/delete'),
            ):
                r = client.open(url, method=method, follow_redirects=False)
                assert r.status_code == 403, f'{email} {method} {url} -> {r.status_code}'

        r_detail = client.get(f'/surveys/{priv_id}/results/{resp_id}', follow_redirects=False)
        assert r_detail.status_code == 403
        r_api_detail = client.get(f'/surveys/{priv_id}/api/results/{resp_id}', follow_redirects=False)
        assert r_api_detail.status_code == 403


def test_r4_invalid_structure_rejected_with_400_and_idor_blocked(client, app):
    with app.app_context():
        owner = _make_user('r4_struct@example.com')
        victim = _make_user('r4_victim@example.com')
        s_own = _create_survey(owner, title='Meine Umfrage')
        s_foreign = _create_survey(victim, title='Fremde Umfrage')
        foreign_page = s_foreign.pages[0]
        foreign_q = _add_question(foreign_page, question_type='short_text', label='Fremdfrage')
        own_q = _add_question(s_own.pages[0], question_type='short_text', label='Eigene Frage')
        sid = s_own.id
        own_pid, own_qid = s_own.pages[0].id, own_q.id
        foreign_pid, foreign_qid = foreign_page.id, foreign_q.id

    _login(client, 'r4_struct@example.com')

    invalid_payloads = [
        {'title': '   '},
        {'title': 'Valid', 'layout_mode': 'kanban'},
        {'title': 'Valid', 'settings': {'theme_color': 'red'}},
        {'title': 'Valid', 'settings': {'theme_color': '#12345'}},
        {'title': 'Valid', 'settings': {'starts_at': '2026-12-10T10:00', 'ends_at': '2026-12-01T10:00'}},
        {'title': 'Valid', 'settings': {'starts_at': 'not-a-date'}},
        {
            'title': 'Valid',
            'pages': [{'id': own_pid, 'title': 'S1', 'questions': [{'question_type': 'hacked_type', 'label': 'X'}]}],
        },
        # Foreign-survey IDOR in logic_rules
        {
            'title': 'Valid',
            'logic_rules': [
                {'source_question_id': foreign_qid, 'operator': 'is_not_empty', 'action': 'hide_question', 'target_question_id': own_qid},
            ],
        },
        {
            'title': 'Valid',
            'logic_rules': [
                {'source_question_id': own_qid, 'operator': 'is_not_empty', 'action': 'hide_question', 'target_question_id': foreign_qid},
            ],
        },
        {
            'title': 'Valid',
            'logic_rules': [
                {'source_question_id': own_qid, 'operator': 'is_not_empty', 'action': 'goto_page', 'target_page_id': foreign_pid},
            ],
        },
    ]

    for idx, bad_payload in enumerate(invalid_payloads):
        r = client.post(f'/surveys/{sid}/api/structure', json=bad_payload)
        assert r.status_code == 400, f'Case {idx} returned {r.status_code}: {r.get_data(as_text=True)}'


def test_r4_anonymity_toggle_after_submission_returns_409(client, app):
    with app.app_context():
        owner = _make_user('r4_lockanon@example.com')
        survey = _create_survey(owner, title='Anonymität fixiert', is_anonymous=True)
        resp_row = SurveyResponse(survey_id=survey.id, status='submitted', submitted_at=datetime.utcnow())
        resp_row.ensure_public_token()
        db.session.add(resp_row)
        db.session.commit()
        sid = survey.id

    _login(client, 'r4_lockanon@example.com')
    r = client.post(f'/surveys/{sid}/api/structure', json={'title': 'Anonymität fixiert', 'is_anonymous': False})
    assert r.status_code == 409
    assert r.get_json()['error'] == 'anonymity_locked'


@pytest.mark.parametrize(
    'scenario',
    ['inactive', 'not_public', 'not_started', 'ended'],
)
def test_r4_inactive_and_out_of_schedule_surveys_return_404(client, app, scenario):
    now = datetime.utcnow()
    with app.app_context():
        owner = _make_user(f'r4_{scenario}@example.com')
        overrides = {}
        is_active = True
        is_public = True
        if scenario == 'inactive':
            is_active = False
        elif scenario == 'not_public':
            is_public = False
        elif scenario == 'not_started':
            overrides['starts_at'] = (now + timedelta(days=2)).strftime('%Y-%m-%dT%H:%M')
        elif scenario == 'ended':
            overrides['ends_at'] = (now - timedelta(days=2)).strftime('%Y-%m-%dT%H:%M')

        survey = _create_survey(
            owner,
            is_active=is_active,
            is_publicly_fillable=is_public,
            settings_overrides=overrides,
        )
        q = _add_question(survey.pages[0], question_type='short_text', label='Frage')
        sid, token, qid = survey.id, survey.public_token, q.id

    assert client.get(f'/surveys/fill/{token}').status_code == 404
    assert client.post(f'/surveys/fill/{token}/submit', data={f'q_{qid}': 'x'}).status_code == 404

    if scenario in ('inactive', 'not_started', 'ended'):
        _login(client, f'r4_{scenario}@example.com')
        assert client.get(f'/surveys/{sid}/fill').status_code == 404
        assert client.post(f'/surveys/{sid}/fill', data={f'q_{qid}': 'x'}).status_code == 404


def test_r4_invalid_answer_types_rejected_with_400_and_hidden_required_allowed(client, app):
    with app.app_context():
        owner = _make_user('r4_ansval@example.com')
        survey = _create_survey(owner, title='Typenvalidierung', is_active=True, is_publicly_fillable=True)
        page = survey.pages[0]
        q_slider = _add_question(page, question_type='slider', label='Slider', order=0, config={'min': 0, 'max': 10, 'step': 1})
        q_star = _add_question(page, question_type='rating_stars', label='Sterne', order=1, config={'max_stars': 5})
        q_email = _add_question(page, question_type='email', label='E-Mail', order=2)
        q_url = _add_question(page, question_type='url', label='URL', order=3)
        q_date = _add_question(page, question_type='date', label='Datum', order=4)
        q_time = _add_question(page, question_type='time', label='Zeit', order=5)
        q_dt = _add_question(page, question_type='datetime', label='Datum+Zeit', order=6)
        q_color = _add_question(page, question_type='color', label='Farbe', order=7)
        q_drop = _add_question(
            page,
            question_type='dropdown',
            label='Dropdown',
            order=8,
            config={'options': [{'id': 'a', 'label': 'A'}, {'id': 'b', 'label': 'B'}]},
        )
        q_gate = _add_question(
            page,
            question_type='single_choice',
            label='Gate',
            is_required=True,
            order=9,
            config={'options': [{'id': 'hide', 'label': 'Hide'}, {'id': 'show', 'label': 'Show'}]},
        )
        q_cond = _add_question(page, question_type='short_text', label='Bedingtes Pflichtfeld', is_required=True, order=10)
        db.session.add(SurveyLogicRule(
            survey_id=survey.id,
            source_question_id=q_gate.id,
            operator='equals',
            value_json='"hide"',
            action='hide_question',
            target_question_id=q_cond.id,
        ))
        db.session.commit()
        token = survey.public_token
        ids = {
            'slider': q_slider.id, 'star': q_star.id, 'email': q_email.id,
            'url': q_url.id, 'date': q_date.id, 'time': q_time.id,
            'dt': q_dt.id, 'color': q_color.id, 'drop': q_drop.id,
            'gate': q_gate.id, 'cond': q_cond.id,
        }

    base_valid = {f'q_{ids["gate"]}': 'hide'}

    bad_cases = [
        {**base_valid, f'q_{ids["slider"]}': '99'},
        {**base_valid, f'q_{ids["star"]}': '7'},
        {**base_valid, f'q_{ids["email"]}': 'not-an-email'},
        {**base_valid, f'q_{ids["url"]}': 'javascript:alert(1)'},
        {**base_valid, f'q_{ids["date"]}': '2026-99-99'},
        {**base_valid, f'q_{ids["time"]}': '25:61'},
        {**base_valid, f'q_{ids["dt"]}': 'invalid-dt'},
        {**base_valid, f'q_{ids["color"]}': 'blue'},
        {**base_valid, f'q_{ids["drop"]}': 'unknown_option'},
        {},  # missing visible required question q_gate
        {f'q_{ids["gate"]}': 'show'},  # q_cond is visible & required, missing
    ]

    for idx, form_data in enumerate(bad_cases):
        r = client.post(f'/surveys/fill/{token}/submit', data=form_data)
        assert r.status_code == 400, f'Invalid answer case {idx} returned {r.status_code}'

    # Valid submission with hidden conditional required question omitted must succeed
    good_data = {
        f'q_{ids["slider"]}': '8',
        f'q_{ids["star"]}': '4',
        f'q_{ids["email"]}': 'ok@example.com',
        f'q_{ids["url"]}': 'https://prismateams.example',
        f'q_{ids["date"]}': '2026-12-26',
        f'q_{ids["time"]}': '14:30',
        f'q_{ids["dt"]}': '2026-12-26T14:30',
        f'q_{ids["color"]}': '#3b82f6',
        f'q_{ids["drop"]}': 'a',
        f'q_{ids["gate"]}': 'hide',
    }
    ok_resp = client.post(f'/surveys/fill/{token}/submit', data=good_data, follow_redirects=False)
    assert ok_resp.status_code == 302


def test_r4_submit_another_does_not_overwrite_when_allow_edit_false(client, app):
    with app.app_context():
        owner = _make_user('r4_nooverwrite@example.com')
        survey = _create_survey(
            owner,
            title='Mehrfachteilnahme',
            is_active=True,
            is_publicly_fillable=True,
            settings_overrides={
                'allow_edit_response': False,
                'show_submit_another_link': True,
            },
        )
        q = _add_question(survey.pages[0], question_type='short_text', label='Antwort')
        sid, token, qid = survey.id, survey.public_token, q.id

    r1 = client.post(f'/surveys/fill/{token}/submit', data={f'q_{qid}': 'Erste Antwort'}, follow_redirects=False)
    assert r1.status_code == 302
    r2 = client.post(f'/surveys/fill/{token}/submit', data={f'q_{qid}': 'Zweite Antwort'}, follow_redirects=False)
    assert r2.status_code == 302

    with app.app_context():
        submitted = SurveyResponse.query.filter_by(survey_id=sid, status='submitted').order_by(SurveyResponse.id).all()
        assert len(submitted) == 2
        values = [ans.value_text for resp_row in submitted for ans in resp_row.answers]
        assert values == ['Erste Antwort', 'Zweite Antwort']


def test_r4_draft_response_detail_returns_404(client, app):
    with app.app_context():
        owner = _make_user('r4_draft@example.com')
        survey = _create_survey(owner)
        draft = SurveyResponse(survey_id=survey.id, status='draft')
        draft.ensure_public_token()
        db.session.add(draft)
        db.session.commit()
        sid, draft_id = survey.id, draft.id

    _login(client, 'r4_draft@example.com')
    assert client.get(f'/surveys/{sid}/results/{draft_id}').status_code == 404
    assert client.get(f'/surveys/{sid}/api/results/{draft_id}').status_code == 404


def test_r3_result_detail_renders_resolved_choice_labels(client, app):
    with app.app_context():
        owner = _make_user('r3_labels@example.com')
        survey = _create_survey(owner, title='Option-Label Test', is_anonymous=False)
        page = survey.pages[0]
        q_single = _add_question(
            page,
            question_type='single_choice',
            label='Zufriedenheit',
            order=0,
            config={'options': [{'id': 'opt_raw_s1', 'label': 'Sehr zufrieden'}, {'id': 'opt_raw_s2', 'label': 'Neutral'}]},
        )
        q_multi = _add_question(
            page,
            question_type='multiple_choice',
            label='Stärken',
            order=1,
            config={'options': [
                {'id': 'opt_raw_m1', 'label': 'Schneller Support'},
                {'id': 'opt_raw_m2', 'label': 'Gute Dokumentation'},
            ]},
        )
        q_drop = _add_question(
            page,
            question_type='dropdown',
            label='Bereich',
            order=2,
            config={'options': [{'id': 'opt_raw_d1', 'label': 'Team Nord'}, {'id': 'opt_raw_d2', 'label': 'Team Süd'}]},
        )

        resp_row = SurveyResponse(
            survey_id=survey.id,
            status='submitted',
            submitted_at=datetime(2026, 12, 5, 9, 15),
            user_id=owner.id,
            respondent_email=owner.email,
        )
        resp_row.ensure_public_token()
        db.session.add(resp_row)
        db.session.flush()
        ans_m = SurveyAnswer(response_id=resp_row.id, question_id=q_multi.id)
        ans_m.set_value_json(['opt_raw_m1', 'opt_raw_m2'])
        db.session.add_all([
            SurveyAnswer(response_id=resp_row.id, question_id=q_single.id, value_text='opt_raw_s1'),
            ans_m,
            SurveyAnswer(response_id=resp_row.id, question_id=q_drop.id, value_text='opt_raw_d1'),
        ])
        db.session.commit()
        sid, rid = survey.id, resp_row.id

    _login(client, 'r3_labels@example.com')
    detail_resp = client.get(f'/surveys/{sid}/results/{rid}')
    assert detail_resp.status_code == 200
    html = detail_resp.get_data(as_text=True)

    assert 'Sehr zufrieden' in html
    assert 'Schneller Support' in html
    assert 'Gute Dokumentation' in html
    assert 'Team Nord' in html
    for raw_id in ('opt_raw_s1', 'opt_raw_m1', 'opt_raw_m2', 'opt_raw_d1'):
        assert raw_id not in html


def test_r3_file_upload_anonymity_redaction(client, app, tmp_path):
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    secret_filename = 'CV_Max_Mustermann.pdf'
    minimal_pdf = b'%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n'

    with app.app_context():
        owner = _make_user('r3_upload_owner@example.com')
        survey = _create_survey(
            owner,
            title='Anonymer Datei-Upload',
            visibility='public',
            is_active=True,
            is_anonymous=True,
            is_publicly_fillable=True,
        )
        q_file = _add_question(
            survey.pages[0],
            question_type='file_upload',
            label='Dokument',
            is_required=True,
            config={'allowed_extensions': ['pdf']},
        )
        sid, token, qid = survey.id, survey.public_token, q_file.id

    post_resp = client.post(
        f'/surveys/fill/{token}/submit',
        data={f'q_{qid}': (io.BytesIO(minimal_pdf), secret_filename)},
        content_type='multipart/form-data',
        follow_redirects=False,
    )
    assert post_resp.status_code == 302

    with app.app_context():
        submitted = SurveyResponse.query.filter_by(survey_id=sid, status='submitted').first()
        assert submitted is not None
        rid = submitted.id

    _login(client, 'r3_upload_owner@example.com')
    for url in (
        f'/surveys/{sid}/results',
        f'/surveys/{sid}/results/{rid}',
        f'/surveys/{sid}/api/results',
        f'/surveys/{sid}/api/results/{rid}',
        f'/surveys/{sid}/export.csv',
    ):
        r = client.get(url)
        assert r.status_code == 200
        assert secret_filename not in r.get_data(as_text=True), f'Filename leaked on {url}'

    pdf_resp = client.get(f'/surveys/{sid}/export.pdf')
    assert pdf_resp.status_code == 200
    assert secret_filename not in _extract_pdf_text(pdf_resp.data)


def test_r4_public_confirm_code_five_failed_attempts_invalidates_cleanly(client, app):
    with app.app_context():
        owner = _make_user('r4_confirm_owner@example.com')
        survey = _create_survey(
            owner,
            title='E-Mail Verifizierung',
            is_active=True,
            is_publicly_fillable=True,
            settings_overrides={'require_email_verification': True},
        )
        token, sid = survey.public_token, survey.id

    verify_resp = client.post(
        f'/surveys/fill/{token}/verify-email',
        data={'email': 'verify.target@example.com'},
        follow_redirects=False,
    )
    assert verify_resp.status_code == 200

    with app.app_context():
        row = SurveyEmailVerification.query.filter_by(survey_id=sid, email='verify.target@example.com').first()
        assert row is not None
        real_code = row.code
        assert real_code

    wrong_code = '000000' if real_code != '000000' else '999999'
    for attempt in range(5):
        r = client.post(
            f'/surveys/fill/{token}/confirm-code',
            data={'email': 'verify.target@example.com', 'code': wrong_code},
            follow_redirects=False,
        )
        assert r.status_code == 302, f'Attempt {attempt + 1} failed with {r.status_code}'

    with app.app_context():
        row_after = SurveyEmailVerification.query.filter_by(survey_id=sid, email='verify.target@example.com').first()
        assert row_after is None or (row_after.verified_at is None and not row_after.code)

    # Even submitting the original code afterwards must no longer verify
    retry_real = client.post(
        f'/surveys/fill/{token}/confirm-code',
        data={'email': 'verify.target@example.com', 'code': real_code},
        follow_redirects=False,
    )
    assert retry_real.status_code == 302
    with client.session_transaction() as sess:
        assert f'survey_verified_{token}' not in sess
