from app.models.music import MusicWish


def test_public_wishlist_rejects_invalid_provider_xss(client, app):
    with app.app_context():
        before_count = MusicWish.query.count()

        resp = client.post(
            '/music/wishlist',
            data={
                'provider': '<img src=x onerror=alert(1)>',
                'track_id': 'track-123',
                'title': 'Test Song',
                'artist': 'Test Artist',
            },
        )
        assert resp.status_code == 400
        assert MusicWish.query.count() == before_count
