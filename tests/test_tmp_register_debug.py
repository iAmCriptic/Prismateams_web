import re


def test_tmp_register_debug(client, app):
    r = client.post('/register', data={
        'email': 'new_user@example.com',
        'password': 'StrongPass#2026!',
        'password_confirm': 'StrongPass#2026!',
        'first_name': 'New',
        'last_name': 'User',
    })
    html = r.get_data(as_text=True)
    msgs = re.findall(r'alert[^>]*>\s*(.*?)\s*<', html, re.S)
    fb = re.findall(r'invalid-feedback[^>]*>\s*(.*?)\s*<', html, re.S)
    raise AssertionError(f'status={r.status_code} alerts={msgs[:5]} feedback={fb[:5]}')
