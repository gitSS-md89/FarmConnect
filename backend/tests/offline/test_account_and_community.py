import base64
import re
from farmhand import config as cfg, core
from farmhand.routers import auth

PNG = base64.b64encode(bytes.fromhex(
    '89504E470D0A1A0A0000000D49484452000000010000000108060000001F15C4890000000D4944415478DA63FCFFFF3F0300050001007A6D3F430000000049454E44AE426082')).decode()


def test_password_reset_flow(client, make_user, monkeypatch):
    sent = {}

    async def fake_send(to, subject, text):
        sent['code'] = re.search(r'\b(\d{6})\b', text).group(1)
    monkeypatch.setattr(auth, 'send_email', fake_send)
    old_h, _ = make_user(email='reset@x.com', password='oldpassword')

    r = client.post('/api/auth/password/forgot', json={'email': 'nobody@x.com'})
    assert r.status_code == 200 and 'code' not in sent        # same answer, nothing sent
    client.post('/api/auth/password/forgot', json={'email': 'reset@x.com'})
    code = sent['code']

    bad = '000000' if code != '000000' else '111111'
    assert client.post('/api/auth/password/reset', json={'email': 'reset@x.com', 'code': bad, 'new_password': 'newpassword'}).status_code == 400
    r = client.post('/api/auth/password/reset', json={'email': 'reset@x.com', 'code': code, 'new_password': 'newpassword'})
    assert r.status_code == 200
    assert client.get('/api/me', headers=old_h).status_code == 401           # old sessions signed out
    assert client.post('/api/auth/login', json={'email': 'reset@x.com', 'password': 'newpassword'}).status_code == 200
    # Code is single-use
    assert client.post('/api/auth/password/reset', json={'email': 'reset@x.com', 'code': code, 'new_password': 'another1'}).status_code == 400


def test_reset_code_locks_after_5_wrong_attempts(client, make_user, monkeypatch):
    sent = {}

    async def fake_send(to, subject, text):
        sent['code'] = re.search(r'\b(\d{6})\b', text).group(1)
    monkeypatch.setattr(auth, 'send_email', fake_send)
    make_user(email='brute@x.com')
    client.post('/api/auth/password/forgot', json={'email': 'brute@x.com'})
    wrong = [c for c in ('000001', '000002', '000003', '000004', '000005', '000006') if c != sent['code']][:5]
    for c in wrong:
        client.post('/api/auth/password/reset', json={'email': 'brute@x.com', 'code': c, 'new_password': 'whatever1'})
    r = client.post('/api/auth/password/reset', json={'email': 'brute@x.com', 'code': sent['code'], 'new_password': 'whatever1'})
    assert r.status_code == 400


def test_change_password(client, make_user):
    h, _ = make_user(email='chg@x.com', password='password123')
    assert client.post('/api/auth/password/change', json={'current_password': 'nope', 'new_password': 'password456'}, headers=h).status_code == 400
    r = client.post('/api/auth/password/change', json={'current_password': 'password123', 'new_password': 'password456'}, headers=h)
    assert r.status_code == 200
    assert client.get('/api/me', headers=h).status_code == 401
    assert client.get('/api/me', headers={'Authorization': f"Bearer {r.json()['token']}"}).status_code == 200


def test_delete_account_removes_everything(client, farm, make_user):
    h = farm['h']
    other_h, _ = make_user()
    post = client.post('/api/community/posts', json={'content': 'hello'}, headers=h).json()
    other_post = client.post('/api/community/posts', json={'content': 'hi'}, headers=other_h).json()
    client.post(f"/api/community/posts/{other_post['post_id']}/like", headers=h)
    client.post('/api/sales', json={'farm_id': farm['farm']['farm_id'], 'produce_id': farm['produce']['produce_id'],
                                    'seller_id': farm['seller']['seller_id'], 'quantity': 1, 'rate': 10}, headers=h)

    assert client.request('DELETE', '/api/users/me', json={'confirm': 'DELETE', 'password': 'wrong'}, headers=h).status_code == 400
    assert client.request('DELETE', '/api/users/me', json={'confirm': 'nope', 'password': 'password123'}, headers=h).status_code == 400
    r = client.request('DELETE', '/api/users/me', json={'confirm': 'DELETE', 'password': 'password123'}, headers=h)
    assert r.status_code == 200
    assert client.get('/api/me', headers=h).status_code == 401
    feed = client.get('/api/community/posts', headers=other_h).json()
    assert [p['post_id'] for p in feed] == [other_post['post_id']]
    assert feed[0]['likes'] == 0
    import asyncio
    for coll in ('farms', 'produce', 'sellers', 'sales'):
        assert asyncio.get_event_loop().run_until_complete(core.db[coll].count_documents({})) == 0


def test_report_hides_after_three_and_block_filters_feed(client, make_user):
    author_h, author = make_user()
    post = client.post('/api/community/posts', json={'content': 'spam'}, headers=author_h).json()
    assert client.post(f"/api/community/posts/{post['post_id']}/report", json={'reason': 'spam'}, headers=author_h).status_code == 400
    reporters = [make_user()[0] for _ in range(3)]
    # Blocking hides the author's posts for that user only.
    client.post(f"/api/community/users/{author['user_id']}/block", headers=reporters[0])
    assert client.get('/api/community/posts', headers=reporters[0]).json() == []
    assert len(client.get('/api/community/posts', headers=reporters[1]).json()) == 1
    for h in reporters[:2]:
        client.post(f"/api/community/posts/{post['post_id']}/report", json={'reason': 'spam'}, headers=h)
    client.post(f"/api/community/posts/{post['post_id']}/report", json={'reason': 'spam'}, headers=reporters[1])  # duplicate ignored
    assert len(client.get('/api/community/posts', headers=reporters[1]).json()) == 1
    client.post(f"/api/community/posts/{post['post_id']}/report", json={'reason': 'abuse'}, headers=reporters[2])
    assert client.get('/api/community/posts', headers=reporters[1]).json() == []


def test_admin_moderation(client, make_user, monkeypatch):
    monkeypatch.setattr(cfg, 'ADMIN_EMAILS', {'admin@x.com'})
    admin_h, _ = make_user(email='admin@x.com')
    user_h, _ = make_user()
    reporter_h, _ = make_user()
    post = client.post('/api/community/posts', json={'content': 'bad'}, headers=user_h).json()
    client.post(f"/api/community/posts/{post['post_id']}/report", json={'reason': 'abuse'}, headers=reporter_h)
    assert client.get('/api/admin/reports', headers=user_h).status_code == 404
    reports = client.get('/api/admin/reports', headers=admin_h).json()
    assert reports[0]['post']['content'] == 'bad'
    client.post(f"/api/admin/posts/{post['post_id']}/hide", headers=admin_h)
    assert client.get('/api/community/posts', headers=reporter_h).json() == []
    assert client.get('/api/admin/reports', headers=admin_h).json() == []


def test_post_delete_and_pagination(client, make_user):
    h, _ = make_user()
    other, _ = make_user()
    ids = [client.post('/api/community/posts', json={'content': f'p{i}'}, headers=h).json()['post_id'] for i in range(5)]
    page1 = client.get('/api/community/posts?limit=3', headers=h).json()
    assert len(page1) == 3 and page1[0]['is_mine']
    page2 = client.get(f"/api/community/posts?limit=3&before={page1[-1]['created_at']}", headers=h).json()
    assert len(page2) == 2
    assert client.delete(f'/api/community/posts/{ids[0]}', headers=other).status_code == 404
    assert client.delete(f'/api/community/posts/{ids[0]}', headers=h).status_code == 200


def test_marketplace_is_coming_soon(client, make_user):
    h, _ = make_user()
    r = client.get('/api/market/listings', headers=h).json()
    assert r['coming_soon'] is True and r['listings'] == []
    assert client.post('/api/market/subscribe', headers=h).status_code == 403


def test_images_validated_and_stored(client, make_user, monkeypatch):
    h, _ = make_user()
    assert client.patch('/api/users/me/settings', json={'picture': 'data:image/png;base64,' + base64.b64encode(b'not an image').decode()},
                        headers=h).status_code == 400
    # Without S3 configured, falls back to a data URL
    r = client.patch('/api/users/me/settings', json={'picture': 'data:image/png;base64,' + PNG}, headers=h)
    assert r.status_code == 200 and r.json()['picture'].startswith('data:image/png;base64,')
    # With S3 configured, uploads and stores the URL
    uploaded = {}

    class FakeS3:
        def put_object(self, **kw): uploaded.update(kw)
        def delete_object(self, **kw): uploaded['deleted'] = kw['Key']
    monkeypatch.setattr(cfg, 'S3_BUCKET', 'b')
    monkeypatch.setattr(cfg, 'S3_PUBLIC_BASE_URL', 'https://img.example.com')
    monkeypatch.setattr(core, '_s3', FakeS3())
    r = client.patch('/api/users/me/settings', json={'picture': PNG}, headers=h).json()
    assert r['picture'].startswith('https://img.example.com/avatars/') and uploaded['ContentType'] == 'image/png'
    client.patch('/api/users/me/settings', json={'picture': ''}, headers=h)
    assert uploaded['deleted'] == r['picture'].split('img.example.com/')[1]
