def test_core_css_includes_mod_interactions(client):
    resp = client.get('/assets/core.css')
    assert resp.status_code == 200
    css = resp.get_data(as_text=True)
    assert '/* --- css/mod-interactions.css --- */' in css
    for marker in (
        'ptThemeReveal',
        'mod-stepper__line',
        'mod-skeleton',
        'pt-input-shake',
        'pt-elastic-target',
        'pt-swipe-backdrop',
        'data-hold-confirm',
        'mod-bulk-bar.is-floating',
        'pt-particle',
        'mod-bulk-bar.is-multi-stacked',
        'ptEmptyFadeIn',
        'prefers-reduced-motion: reduce',
    ):
        assert marker in css
    assert '#0d6efd' not in css.lower()


def test_base_template_loads_mod_interactions_js(client):
    resp = client.get('/login', follow_redirects=True)
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'js/mod-interactions.js' in html
