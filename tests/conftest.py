import os
os.environ['PRISMATEAMS_SKIP_BACKGROUND_JOBS'] = '1'
os.environ['PRISMATEAMS_SKIP_SCHEMA_INIT'] = '1'
os.environ['PRISMATEAMS_RUNNING_MIGRATIONS'] = '1'
os.environ['FLASK_ENV'] = 'testing'
os.environ['RATELIMIT_ENABLED'] = 'false'
if not os.environ.get('CREDENTIAL_ENCRYPTION_KEY'):
    from cryptography.fernet import Fernet
    os.environ['CREDENTIAL_ENCRYPTION_KEY'] = Fernet.generate_key().decode()

import sys
from unittest.mock import MagicMock

for mod_name in ['redis', 'icalendar', 'webauthn']:
    if mod_name not in sys.modules:
        try:
            __import__(mod_name)
        except ImportError:
            sys.modules[mod_name] = MagicMock()

import pytest
from app import create_app, db, limiter


@pytest.fixture(scope='session')
def app_instance():
    app = create_app('testing')
    app.config.update({
        'TESTING': True,
        'WTF_CSRF_ENABLED': False,
        'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
        'RATELIMIT_ENABLED': False,
    })
    limiter.enabled = False
    return app


@pytest.fixture
def app(app_instance):
    from app.utils.system_settings_cache import invalidate_system_settings_cache

    with app_instance.app_context():
        invalidate_system_settings_cache()
        db.create_all()
        yield app_instance
        db.session.remove()
        db.drop_all()
        invalidate_system_settings_cache()


@pytest.fixture
def client(app):
    return app.test_client()
