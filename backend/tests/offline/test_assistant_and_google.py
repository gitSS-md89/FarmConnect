from farmhand import config as cfg
from farmhand.routers import assistant, auth


def test_assistant_replays_history(client, farm, monkeypatch):
    monkeypatch.setattr(cfg, 'GEMINI_API_KEY', 'fake')
    calls = []

    async def fake_llm(system, history, text, image):
        calls.append((system, list(history), text))
        return f"reply {len(calls)}"
    monkeypatch.setattr(assistant, 'llm_reply', fake_llm)

    h = farm['h']
    r1 = client.post('/api/assistant/chat', json={'message': 'My tomatoes have spots'}, headers=h).json()
    r2 = client.post('/api/assistant/chat', json={'message': 'What spray?', 'session_id': r1['session_id']}, headers=h).json()
    assert r2['session_id'] == r1['session_id']
    # The second call carried the first exchange, oldest first.
    assert [m['role'] for m in calls[1][1]] == ['user', 'assistant']
    assert calls[1][1][0]['content'] == 'My tomatoes have spots'
    assert 'Tomato 100 kg' in calls[0][0]            # farm data is in the system prompt
    hist = client.get(f"/api/assistant/history?session_id={r1['session_id']}", headers=h).json()
    assert len(hist) == 4


def test_assistant_failure_saves_nothing_and_hides_error(client, farm, monkeypatch):
    monkeypatch.setattr(cfg, 'GEMINI_API_KEY', 'fake')

    async def boom(*a):
        raise RuntimeError('secret internal detail')
    monkeypatch.setattr(assistant, 'llm_reply', boom)
    r = client.post('/api/assistant/chat', json={'message': 'hi', 'session_id': 'chat_x'}, headers=farm['h'])
    assert r.status_code == 502 and 'secret' not in r.text
    assert client.get('/api/assistant/history?session_id=chat_x', headers=farm['h']).json() == []


def test_google_login_creates_and_reuses_account(client, make_user, monkeypatch):
    monkeypatch.setattr(cfg, 'GOOGLE_CLIENT_IDS', {'cid'})
    monkeypatch.setattr(auth, 'verify_google_id_token',
                        lambda t: {'aud': 'cid', 'email': 'Farmer@Gmail.com', 'email_verified': True, 'name': 'F', 'picture': 'p'})
    r = client.post('/api/auth/google', json={'id_token': 'x' * 20})
    assert r.status_code == 200, r.text
    uid1 = r.json()['user']['user_id']
    r = client.post('/api/auth/google', json={'id_token': 'y' * 20})
    assert r.json()['user']['user_id'] == uid1
    assert client.get('/api/me', headers={'Authorization': f"Bearer {r.json()['token']}"}).status_code == 200


def test_google_login_rejects_unverified_and_bad_tokens(client, monkeypatch):
    monkeypatch.setattr(cfg, 'GOOGLE_CLIENT_IDS', {'cid'})
    monkeypatch.setattr(auth, 'verify_google_id_token', lambda t: {'aud': 'cid', 'email': 'a@b.com', 'email_verified': False})
    assert client.post('/api/auth/google', json={'id_token': 'x' * 20}).status_code == 401

    def bad(t):
        raise ValueError('bad sig')
    monkeypatch.setattr(auth, 'verify_google_id_token', bad)
    assert client.post('/api/auth/google', json={'id_token': 'x' * 20}).status_code == 401


def test_legacy_emergent_login_is_off(client):
    assert client.post('/api/auth/google/session', json={'session_id': 'abc'}).status_code == 410
