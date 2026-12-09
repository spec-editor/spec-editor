"""Spec Editor's own local Sign in with ChatGPT registration.

Credentials are outside the project, never borrowed from Codex, and refreshes
are serialized across workers. Inference code depends on the TokenSource
protocol so an approved hosted integration can supply tenant-bound tokens.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import secrets
import time
import uuid
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from src.agents.constants import CHATGPT_SUBSCRIPTION
from src.tracing import implements

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
TOKEN_URL = f"{ISSUER}/api/accounts/oauth/token"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
PROVIDER_KEY = CHATGPT_SUBSCRIPTION


class ChatGPTAuthError(RuntimeError):
    """A connection needs user action; messages never include credentials."""


class TokenSource(Protocol):
    def access_token(self) -> str: ...


class ChatGPTAccounts:
    """Protected local account records, addressed by user-selected labels."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = (
            root
            or Path(
                os.environ.get(
                    "SPEC_EDITOR_CHATGPT_AUTH_DIR", "~/.config/spec-editor/chatgpt"
                )
            ).expanduser()
        )

    def _path(self, account: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", account):
            raise ChatGPTAuthError("Invalid ChatGPT account label.")
        return self.root / f"{account}.json"

    def _prepare_directory(self) -> None:
        if self.root.is_symlink():
            raise ChatGPTAuthError(
                "ChatGPT credential directory must not be a symlink."
            )
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.stat().st_uid != os.getuid():
            raise ChatGPTAuthError(
                "ChatGPT credential directory belongs to another user."
            )
        self.root.chmod(0o700)

    @contextlib.contextmanager
    def locked(self, account: str) -> Iterator[None]:
        # The supported local runtime is macOS/Linux. Lock a separate inode:
        # replacing the credential file must not release other workers' lock.
        import fcntl

        self._prepare_directory()
        path = self._path(account).with_suffix(".lock")
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    @implements("COM-2783", note="the suggested command parses as written.")
    def read(self, account: str) -> dict[str, Any]:
        path = self._path(account)
        try:
            if (
                path.is_symlink()
                or path.stat().st_mode & 0o077
                or path.stat().st_uid != os.getuid()
            ):
                raise ChatGPTAuthError(
                    "ChatGPT credential file must be owner-only (chmod 600)."
                )
            data = json.loads(path.read_text())
            if not isinstance(data, dict):
                raise ValueError
            return data
        except (OSError, ValueError):
            raise ChatGPTAuthError(
                f"ChatGPT account {account!r} is not connected. Run spec-editor account login --account {account}."
            ) from None

    def write(self, account: str, data: dict[str, Any]) -> None:
        self._prepare_directory()
        path = self._path(account)
        from src.storage.atomic_write import atomic_write

        with atomic_write(path, prefix=".credentials-") as temporary:
            with temporary.open("w") as handle:
                json.dump(data, handle)
                handle.flush()
                os.fsync(handle.fileno())

    def host_id(self) -> str:
        with self.locked("host"):
            path = self.root / "host-id"
            if path.exists():
                return path.read_text().strip()
            value = f"urn:uuid:{uuid.uuid4()}"
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as handle:
                handle.write(value)
            return value

    def status(self, account: str) -> dict[str, Any]:
        try:
            data = self.read(account)
        except ChatGPTAuthError:
            return {"account": account, "connected": False, "allowance_percent": None}
        windows = data.get("windows") or {}
        used = [w["used_percent"] for w in windows.values() if "used_percent" in w]
        return {
            "account": account,
            "connected": bool(
                data.get("access_token") and PLAN_SCOPE in data.get("scopes", [])
            ),
            "email": data.get("email", ""),
            "expires_at": data.get("expires_at"),
            "allowance_percent": max(used) if used else None,
            "windows": windows,
        }

    @implements("COM-1701", note="record each window's used share and reset time.")
    def record_windows(self, account: str, windows: dict[str, dict[str, Any]]) -> None:
        """"""
        with self.locked(account):
            data = self.read(account)
            data["windows"] = windows
            self.write(account, data)


from src.providers.subscriptions import normalize_window_share
from src.providers.subscriptions import should_park as should_park


def parse_codex_rate_limits(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Normalize a Codex rate_limits snapshot (primary/secondary) to used shares."""
    return {
        name: normalize_window_share(w)
        for name, w in snapshot.items()
        if isinstance(w, dict) and w.get("used_percent") is not None
    }


def _post_token(client: httpx.Client, form: dict[str, str]) -> dict[str, Any]:
    response = client.post(TOKEN_URL, data=form)
    if response.status_code != 200:
        raise ChatGPTAuthError(
            "ChatGPT authorization failed. Sign in again; no API-key fallback was used."
        )
    try:
        data = response.json()
        if not isinstance(data, dict) or not data.get("access_token"):
            raise ValueError
        return data
    except ValueError:
        raise ChatGPTAuthError("Invalid ChatGPT token response.") from None


def validate_identity(
    client: httpx.Client, token: str, client_id: str, nonce: str
) -> dict[str, Any]:
    import jwt

    try:
        discovery = client.get(f"{ISSUER}/.well-known/openid-configuration")
        discovery.raise_for_status()
        metadata = discovery.json()
        jwks_uri = metadata["jwks_uri"]
        parsed = urlparse(jwks_uri)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "auth.openai.com"
            or metadata["issuer"] != ISSUER
        ):
            raise ValueError
        response = client.get(jwks_uri)
        response.raise_for_status()
        header = jwt.get_unverified_header(token)
        keys = jwt.PyJWKSet.from_dict(response.json()).keys
        key = next(k for k in keys if k.key_id == header.get("kid"))
        claims = jwt.decode(
            token,
            key.key,
            algorithms=["RS256"],
            audience=client_id,
            issuer=ISSUER,
            options={"require": ["exp", "iat", "sub", "iss", "aud", "nonce"]},
        )
        if not secrets.compare_digest(str(claims["nonce"]), nonce):
            raise ValueError
        if not claims["sub"]:
            raise ValueError
        return claims
    except (ValueError, KeyError, StopIteration, jwt.PyJWTError, httpx.HTTPError):
        raise ChatGPTAuthError("ChatGPT identity verification failed.") from None


def _token_record(tokens: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    scopes = str(tokens.get("scope", " ".join(previous.get("scopes", [])))).split()
    if (
        PLAN_SCOPE not in scopes
        or str(tokens.get("token_type", "Bearer")).lower() != "bearer"
    ):
        raise ChatGPTAuthError(
            "ChatGPT plan usage was not authorized. Sign in and grant plan usage."
        )
    try:
        expires_at = time.time() + int(tokens["expires_in"])
    except (ValueError, KeyError, TypeError):
        raise ChatGPTAuthError("ChatGPT token expiry is missing or invalid.") from None
    return {
        **previous,
        **{
            k: tokens[k]
            for k in ("access_token", "refresh_token", "id_token")
            if k in tokens
        },
        "scopes": scopes,
        "expires_at": expires_at,
    }


class LocalChatGPTTokenSource:
    def __init__(
        self, account: str = "default", store: ChatGPTAccounts | None = None
    ) -> None:
        self.account = account
        self.store = store or ChatGPTAccounts()

    def refresh(self) -> None:
        """Refresh the access token now, after the API refused the current one."""
        self.access_token(force=True)

    def access_token(self, *, force: bool = False) -> str:
        with self.store.locked(self.account):
            data = self.store.read(self.account)
            if PLAN_SCOPE not in data.get("scopes", []):
                raise ChatGPTAuthError(
                    "This ChatGPT connection does not authorize plan usage."
                )
            if force or float(data.get("expires_at", 0)) <= time.time() + 60:
                if not data.get("refresh_token") or not data.get("client_id"):
                    raise ChatGPTAuthError("ChatGPT connection expired. Sign in again.")
                with httpx.Client(timeout=30) as client:
                    tokens = _post_token(
                        client,
                        {
                            "grant_type": "refresh_token",
                            "client_id": data["client_id"],
                            "refresh_token": data["refresh_token"],
                            "resource": RESOURCE,
                        },
                    )
                data = _token_record(tokens, data)
                self.store.write(self.account, data)
            if not data.get("access_token"):
                raise ChatGPTAuthError(
                    "ChatGPT connection is signed out. Sign in again."
                )
            return str(data["access_token"])


def login(
    account: str = "default",
    *,
    store: ChatGPTAccounts | None = None,
    present_url: Callable[[str], None],
    timeout: float = 180,
) -> dict[str, Any]:
    """One browser authorization; commit only after identity and consent validation."""
    store = store or ChatGPTAccounts()
    try:
        previous = store.read(account)
    except ChatGPTAuthError:
        previous = {}
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    result: dict[str, str] = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass  # callback codes and state must never enter HTTP logs

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            valid = (
                parsed.path == "/auth/callback"
                and len(query.get("state", [])) == 1
                and secrets.compare_digest(query["state"][0], state)
                and all(len(values) == 1 for values in query.values())
            )
            self.send_response(200 if valid else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            if valid:
                result.update({k: v[0] for k, v in query.items()})
            self.wfile.write(
                b"Return to Spec Editor." if valid else b"Invalid sign-in callback."
            )

    class LoopbackServer(HTTPServer):
        def get_request(self):
            connection, address = super().get_request()
            connection.settimeout(2)
            return connection, address

    with LoopbackServer(("127.0.0.1", 0), Callback) as server:
        server.timeout = 0.5
        redirect = f"http://127.0.0.1:{server.server_port}/auth/callback"
        client_id = previous.get("client_id", "dynamic_agent_client")
        params = {
            "client_id": client_id,
            "ext_agent_host_id": store.host_id(),
            "response_type": "code",
            "redirect_uri": redirect,
            "scope": SCOPES,
            "resource": RESOURCE,
            "state": state,
            "nonce": nonce,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        }
        if client_id == "dynamic_agent_client":
            params["agent_name_hint"] = "Spec Editor"
        # Omit id_token_hint: --no-browser prints this URL. An ID token
        # must not be copied to terminals or logs; the account selector is
        # the documented returning-sign-in flow without that optional hint.
        present_url(f"{ISSUER}/api/accounts/authorize?{urlencode(params)}")
        deadline = time.monotonic() + timeout
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if not result:
        raise ChatGPTAuthError("ChatGPT sign-in timed out.")
    if result.get("error"):
        raise ChatGPTAuthError(
            "ChatGPT sign-in was declined. Existing connection was retained."
        )
    issued = result.get(
        "client_id", "" if client_id == "dynamic_agent_client" else client_id
    )
    if not issued or issued == "dynamic_agent_client" or not result.get("code"):
        raise ChatGPTAuthError("ChatGPT registration was incomplete.")
    if client_id != "dynamic_agent_client" and issued != client_id:
        raise ChatGPTAuthError(
            "ChatGPT callback changed the selected account registration."
        )
    with httpx.Client(timeout=30) as client:
        tokens = _post_token(
            client,
            {
                "grant_type": "authorization_code",
                "client_id": issued,
                "code": result["code"],
                "code_verifier": verifier,
                "redirect_uri": redirect,
                "resource": RESOURCE,
            },
        )
        identity = validate_identity(
            client, str(tokens.get("id_token", "")), issued, nonce
        )
    if previous.get("subject") and previous["subject"] != identity["sub"]:
        raise ChatGPTAuthError(
            "Signed-in identity differs from the selected account. Use a new account label."
        )
    record = _token_record(
        tokens,
        {
            "client_id": issued,
            "subject": identity["sub"],
            "email": identity.get("email", ""),
            "issuer": ISSUER,
            "ext_agent_host_id": params["ext_agent_host_id"],
        },
    )
    with store.locked(account):
        store.write(account, record)
    return store.status(account)


def logout(account: str = "default", *, store: ChatGPTAccounts | None = None) -> None:
    store = store or ChatGPTAccounts()
    with store.locked(account):
        data = store.read(account)
        remote_confirmed = True
        try:
            if data.get("refresh_token"):
                with httpx.Client(timeout=30) as client:
                    metadata = client.get(f"{ISSUER}/.well-known/openid-configuration")
                    metadata.raise_for_status()
                    endpoint = metadata.json()["revocation_endpoint"]
                    parsed = urlparse(endpoint)
                    if parsed.scheme != "https" or parsed.netloc != "auth.openai.com":
                        raise ChatGPTAuthError("Invalid ChatGPT revocation endpoint.")
                    for attempt in range(2):
                        response = client.post(
                            endpoint,
                            data={
                                "token": data["refresh_token"],
                                "token_type_hint": "refresh_token",
                                "client_id": data["client_id"],
                            },
                        )
                        if response.status_code < 500:
                            break
                        if attempt == 0:
                            time.sleep(0.5)
                    remote_confirmed = response.status_code == 200
        except (httpx.HTTPError, ChatGPTAuthError, KeyError, ValueError):
            remote_confirmed = False
        # Local sign-out always stops future requests, even during an outage.
        store.write(
            account,
            {
                k: v
                for k, v in data.items()
                if k
                not in {
                    "access_token",
                    "refresh_token",
                    "id_token",
                    "expires_at",
                }
            },
        )
        if not remote_confirmed:
            raise ChatGPTAuthError(
                "Signed out locally. Remote revocation was not confirmed; disconnect Spec Editor in ChatGPT Settings."
            )
