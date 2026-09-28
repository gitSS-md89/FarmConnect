import os
import sys
import asyncio
import importlib
from farmhand import config as cfg, core
from .test_account_and_community import PNG

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'scripts'))


def test_health(client):
    assert client.get('/api/health').json() == {'ok': True}


def test_migrate_images(db, monkeypatch):
    uploaded = []

    class FakeS3:
        def put_object(self, **kw): uploaded.append(kw['Key'])
    monkeypatch.setattr(cfg, 'S3_BUCKET', 'b')
    monkeypatch.setattr(cfg, 'S3_PUBLIC_BASE_URL', 'https://img.example.com')
    monkeypatch.setattr(core, '_s3', FakeS3())
    loop = asyncio.new_event_loop()
    loop.run_until_complete(db.users.insert_one({'user_id': 'u_1', 'picture': 'data:image/png;base64,' + PNG}))
    loop.run_until_complete(db.posts.insert_one({'post_id': 'po_1', 'user_id': 'u_1', 'image_base64': PNG}))
    loop.run_until_complete(db.posts.insert_one({'post_id': 'po_2', 'user_id': 'u_1', 'image_base64': 'A' * 200}))  # junk
    mig = importlib.import_module('migrate_images')
    loop.run_until_complete(mig.main(apply=True))
    u = loop.run_until_complete(db.users.find_one({'user_id': 'u_1'}))
    p1 = loop.run_until_complete(db.posts.find_one({'post_id': 'po_1'}))
    p2 = loop.run_until_complete(db.posts.find_one({'post_id': 'po_2'}))
    assert u['picture'].startswith('https://img.example.com/avatars/u_1/')
    assert p1['image_url'].startswith('https://img.example.com/posts/u_1/') and 'image_base64' not in p1
    assert 'image_base64' not in p2 and 'image_url' not in p2
    assert len(uploaded) == 2
