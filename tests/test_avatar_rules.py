"""Tests for the canonical 5 avatar rules (initials, hashed color, shapes, stacks, status dot, fixed sizes)."""

from flask import render_template_string

from app.utils.avatar import (
    AVATAR_PALETTE,
    AVATAR_SIZES,
    avatar_color,
    avatar_initials,
    normalize_avatar_size,
)


def test_avatar_initials_two_characters():
    assert avatar_initials('Max Mustermann') == 'MM'
    assert avatar_initials('Anna Maria Schmidt') == 'AS'
    assert avatar_initials('Admin') == 'AD'
    assert avatar_initials('max.mustermann') == 'MM'
    assert avatar_initials('team-alpha') == 'TA'
    assert avatar_initials('alice@example.com') == 'AL'
    assert avatar_initials('A') == 'A'
    assert avatar_initials('') == '??'
    assert avatar_initials(None) == '??'


def test_avatar_color_deterministic_hash():
    c1 = avatar_color('Max Mustermann')
    c2 = avatar_color('max mustermann')
    assert c1 in AVATAR_PALETTE
    assert c1 == c2
    # Different names should distribute across the palette
    colors = {avatar_color(f'User {i}') for i in range(40)}
    assert len(colors) > 3


def test_avatar_fixed_sizes():
    assert AVATAR_SIZES == (24, 32, 40, 64)
    assert normalize_avatar_size(24) == 24
    assert normalize_avatar_size(32) == 32
    assert normalize_avatar_size(40) == 40
    assert normalize_avatar_size(64) == 64
    assert normalize_avatar_size(28) == 24
    assert normalize_avatar_size(50) == 40
    assert normalize_avatar_size(None) == 40


def test_avatar_macro_people_vs_teams_and_status(app):
    with app.test_request_context():
        person_html = render_template_string(
            "{% from 'macros/avatar.html' import render_avatar %}"
            "{{ render_avatar(name='Max Mustermann', size=40, status='online') }}"
        )
        assert 'pt-avatar-wrap pt-avatar--40' in person_html
        assert 'pt-avatar pt-avatar--40' in person_html
        assert 'pt-avatar--team' not in person_html
        assert 'MM' in person_html
        assert avatar_color('Max Mustermann') in person_html
        assert 'pt-avatar-status pt-avatar-status--online' in person_html

        team_html = render_template_string(
            "{% from 'macros/avatar.html' import render_avatar %}"
            "{{ render_avatar(name='Core Engineering', is_team=True, size=64) }}"
        )
        assert 'pt-avatar pt-avatar--64 pt-avatar--team' in team_html
        assert 'CE' in team_html
        assert avatar_color('Core Engineering') in team_html


def test_avatar_stack_overflow_after_four(app):
    with app.test_request_context():
        items = [{'name': f'Person {i}'} for i in range(6)]
        html = render_template_string(
            "{% from 'macros/avatar.html' import render_avatar_stack %}"
            "{{ render_avatar_stack(items, size=32) }}",
            items=items,
        )
        assert 'pt-avatar-stack' in html
        assert html.count('pt-avatar--32') == 5  # 4 faces + 1 overflow pill
        assert 'pt-avatar--more' in html
        assert '+2' in html


def test_core_css_contains_avatar_rules(client):
    resp = client.get('/assets/core.css')
    assert resp.status_code == 200
    css = resp.get_data(as_text=True)
    assert '.pt-avatar--team' in css
    assert '.pt-avatar-stack' in css
    assert '.pt-avatar-status' in css
    assert 'calc(var(--pt-avatar-size) * 0.4)' in css
    assert 'calc(var(--pt-avatar-size) * 0.25)' in css
    assert 'calc(var(--pt-avatar-size, 32px) * -0.3)' in css
