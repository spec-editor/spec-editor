"""Exercise browser callbacks, verified identity and credential lifecycle."""

import base64
import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import urlopen

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from src.providers import chatgpt_auth as auth


def record(**extra):
    return {
        "client_id": "oaiapp_test",
        "subject": "user-1",
        "access_token": "old-access",
        "refresh_token": "old-refresh",
        "scopes": [auth.PLAN_SCOPE],
        "expires_at": time.time() - 1,
        **extra,
    }


@pytest.fixture
def oauth(monkeypatch, tmp_path):
    store = auth.ChatGPTAccounts(tmp_path)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    public.update(kid="test-key", alg="RS256", use="sig")
    state = {
        "query": {},
        "forms": [],
        "claims": {},
        "tokens": {},
        "revocation_status": 200,
    }

    def handle(request):
        if request.url.path.endswith("openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": auth.ISSUER,
                    "jwks_uri": auth.ISSUER + "/jwks",
                    "revocation_endpoint": auth.ISSUER + "/revoke",
                },
            )
        if request.url.path == "/jwks":
            return httpx.Response(200, json={"keys": [public]})
        if request.url.path == "/revoke":
            return httpx.Response(state["revocation_status"])
        assert request.url.path.endswith("oauth/token")
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        state["forms"].append(form)
        claims = {
            "iss": auth.ISSUER,
            "aud": "oaiapp_test",
            "sub": "user-1",
            "iat": int(time.time()),
            "exp": int(time.time()) + 3600,
            "nonce": state["query"].get("nonce", [""])[0],
            "email": "user@example.test",
            **state["claims"],
        }
        return httpx.Response(
            200,
            json={
                "access_token": "new-access",
                "refresh_token": "rotated-refresh",
                "expires_in": 3600,
                "scope": auth.SCOPES,
                "token_type": "Bearer",
                "id_token": jwt.encode(
                    claims, key, algorithm="RS256", headers={"kid": "test-key"}
                ),
                **state["tokens"],
            },
        )

    original = httpx.Client
    monkeypatch.setattr(
        auth.httpx,
        "Client",
        lambda **kw: original(transport=httpx.MockTransport(handle), **kw),
    )
    return store, state


def browser(state, **callback):
    threads = []

    def present(url):
        query = parse_qs(urlparse(url).query)
        state["query"] = query
        assert query["code_challenge_method"] == ["S256"]

        def redirect():
            target = query["redirect_uri"][0]
            params = {
                "state": query["state"][0],
                "code": "auth-code",
                "client_id": "oaiapp_test",
                **callback,
            }
            with urlopen(target + "?" + urlencode(params), timeout=5) as response:
                assert response.status == 200

        thread = threading.Thread(target=redirect)
        thread.start()
        threads.append(thread)

    return present, threads


def test_browser_login_validates_identity_and_persists_issued_client(
    oauth, loopback_listener
):
    store, state = oauth
    present, threads = browser(state)
    status = auth.login(store=store, present_url=present, timeout=5)
    for thread in threads:
        thread.join()
    data = store.read("default")
    assert status["connected"] and data["subject"] == "user-1"
    assert data["client_id"] == "oaiapp_test"
    form = state["forms"][0]
    challenge = (
        base64.urlsafe_b64encode(
            hashlib.sha256(form["code_verifier"].encode()).digest()
        )
        .rstrip(b"=")
        .decode()
    )
    assert challenge == state["query"]["code_challenge"][0]
    assert form["redirect_uri"] == state["query"]["redirect_uri"][0]
    assert form["client_id"] != "dynamic_agent_client"
    assert store.host_id() == data["ext_agent_host_id"]


@pytest.mark.parametrize(
    "claims,tokens,match",
    [
        ({"nonce": "wrong"}, {}, "verification"),
        ({"iss": "https://evil.example"}, {}, "verification"),
        ({"aud": "another-client"}, {}, "verification"),
        ({"exp": 1}, {}, "verification"),
        ({"sub": "other-user"}, {}, "identity differs"),
        ({}, {"scope": "openid email"}, "not authorized"),
    ],
)
def test_invalid_identity_or_missing_consent_preserves_previous_account(
    oauth, claims, tokens, match, loopback_listener
):
    store, state = oauth
    old = record()
    store.write("default", old)
    state["claims"], state["tokens"] = claims, tokens
    present, threads = browser(state)
    with pytest.raises(auth.ChatGPTAuthError, match=match):
        auth.login(store=store, present_url=present, timeout=5)
    for thread in threads:
        thread.join()
    assert store.read("default") == old


@pytest.mark.parametrize(
    "callback,match",
    [
        ({"error": "access_denied"}, "declined"),
        ({"client_id": "changed"}, "changed"),
    ],
)
def test_denied_or_changed_callback_is_never_exchanged(
    oauth, callback, match, loopback_listener
):
    store, state = oauth
    store.write("default", record())
    present, threads = browser(state, **callback)
    with pytest.raises(auth.ChatGPTAuthError, match=match):
        auth.login(store=store, present_url=present, timeout=5)
    for thread in threads:
        thread.join()
    assert state["forms"] == []


def test_concurrent_workers_refresh_once_and_keep_rotated_token(oauth):
    store, state = oauth
    store.write("default", record())
    source = auth.LocalChatGPTTokenSource(store=store)
    with ThreadPoolExecutor(max_workers=4) as workers:
        assert (
            list(workers.map(lambda _: source.access_token(), range(8)))
            == ["new-access"] * 8
        )
    assert len(state["forms"]) == 1
    assert state["forms"][0]["grant_type"] == "refresh_token"
    assert store.read("default")["refresh_token"] == "rotated-refresh"


def test_logout_clears_tokens_but_keeps_registration(oauth):
    store, _ = oauth
    store.write("default", record())
    host = store.host_id()
    auth.logout(store=store)
    assert not store.status("default")["connected"]
    data = store.read("default")
    assert data["client_id"] == "oaiapp_test"
    assert not {"access_token", "refresh_token", "id_token"} & data.keys()
    assert store.host_id() == host


def test_insecure_credential_file_is_refused(tmp_path):
    store = auth.ChatGPTAccounts(tmp_path)
    store.write("default", record())
    store._path("default").chmod(0o644)
    with pytest.raises(auth.ChatGPTAuthError, match="owner-only"):
        store.read("default")


def test_remote_logout_outage_still_stops_local_requests(oauth):
    store, state = oauth
    store.write("default", record())
    state["revocation_status"] = 503
    with pytest.raises(auth.ChatGPTAuthError, match="Signed out locally"):
        auth.logout(store=store)
    assert not store.status("default")["connected"]
    with pytest.raises(auth.ChatGPTAuthError):
        auth.LocalChatGPTTokenSource(store=store).access_token()
