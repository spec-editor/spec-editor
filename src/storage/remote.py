"""One writer for the model: other processes reach the server's storage over MCP.

SRC-BUG-1792 (owner decision 23.11.2026: all model access through one layer, over MCP). The control
server is the only process that holds the model storage. Every other process of
the project (the agent loop, the CLI while a server runs) gets a
:class:`RemoteStorage` from :func:`src.storage.filesystem.shared_storage`: the
same :class:`StorageAdapter` interface, each operation executed by the server's
own storage through the internal ``spec_editor_system`` command
``storage_call``. The semantics of a write (dedupe, intent, actor, run id) are
the server storage's own, unchanged.

The call is internal, not an agent tool: it carries a per-project token that
the owning server writes to ``runtime/storage-call.token`` (mode 0600) and
only the listed adapter operations are accepted.
"""

from __future__ import annotations

import contextlib
import hmac
import http.client
import json
import os
import secrets
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal

from src.config.project_runtime_paths import project_runtime_dir
from src.storage.adapter import StorageAdapter
from src.storage.models import Element, ElementSummary, WriteResult
from src.tracing import implements

TOKEN_FILE = Path("runtime") / "storage-call.token"

#: Adapter operations the server executes for a remote caller, with the kind of
#: value each returns: "element", "summaries", "summary_map", "write" or "plain".
OPERATIONS: dict[str, str] = {
    "read_element": "element",
    "write_element": "write",
    "delete_element": "plain",
    "allocate_id": "plain",
    "list_aspect": "summaries",
    "list_all": "summaries",
    "find_related": "summaries",
    "search": "summaries",
    "list_by_type": "summaries",
    "model_revision": "plain",
    "subtree_ids": "plain",
    "element_location": "plain",
    "get_summaries": "summary_map",
    "get_element_path": "plain",
    "get_element_paths": "plain",
    "count_all": "plain",
    "count_aspect": "plain",
    "exists": "plain",
    "current_revision": "plain",
    "duplicate_ids": "plain",
}


class RemoteStorageError(RuntimeError):
    """The server could not be reached or refused the call."""


# ── server side ──────────────────────────────────────────────────────────


def token_path(project_path: str | Path) -> Path:
    return project_runtime_dir(project_path) / "storage-call.token"


def ensure_token(project_path: str | Path) -> str:
    """The project's storage-call token; the owning server creates it once."""
    path = token_path(project_path)
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_hex(32)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(value, encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    return value


def _encode(kind: str, value: Any) -> Any:
    if kind == "element":
        return value.model_dump(mode="json")
    if kind == "write":
        return value.model_dump(mode="json")
    if kind == "summaries":
        return [s.model_dump(mode="json") for s in value]
    if kind == "summary_map":
        return {k: s.model_dump(mode="json") for k, s in value.items()}
    if isinstance(value, set):
        return sorted(value)
    return value


def _error_payload(exc: BaseException) -> dict[str, Any]:
    attrs: dict[str, Any] = {}
    for key, item in vars(exc).items():
        try:
            json.dumps(item)
        except (TypeError, ValueError):
            continue
        attrs[key] = item
    return {
        "type": type(exc).__name__,
        "module": type(exc).__module__,
        "message": str(exc),
        "attrs": attrs,
    }


@implements("COM-3017", "COM-3017.handle_storage_call")
def handle_storage_call(
    project_path: str | Path, arguments: dict[str, Any], storage: Any = None
) -> dict[str, Any]:
    """Execute one adapter operation on this server's storage for a remote caller."""
    from src.storage.filesystem import is_storage_owner, shared_storage

    if not is_storage_owner(project_path):
        return {
            "status": "error",
            "error": {
                "type": "RemoteStorageError",
                "module": __name__,
                "message": "this process does not own the model storage",
                "attrs": {},
            },
        }
    expected = ensure_token(project_path)
    if not hmac.compare_digest(str(arguments.get("token") or ""), expected):
        return {
            "status": "error",
            "error": {
                "type": "RemoteStorageError",
                "module": __name__,
                "message": "storage_call refused: bad token",
                "attrs": {},
            },
        }
    op = str(arguments.get("op") or "")
    kind = OPERATIONS.get(op)
    if kind is None:
        return {
            "status": "error",
            "error": {
                "type": "RemoteStorageError",
                "module": __name__,
                "message": f"storage_call refused: unknown operation {op!r}",
                "attrs": {},
            },
        }
    args = dict(arguments.get("args") or {})
    store = storage if storage is not None else shared_storage(project_path)
    try:
        if op == "write_element":
            element = Element.model_validate(args.pop("element"))
            value = store.write_element(element, **args)
        elif op == "get_summaries":
            value = store.get_summaries(args.get("element_ids") or [])
        else:
            value = getattr(store, op)(**args)
        return {"status": "ok", "value": _encode(kind, value)}
    except Exception as exc:  # the caller re-raises the same class
        return {"status": "error", "error": _error_payload(exc)}


# ── client side ──────────────────────────────────────────────────────────


def _reraise(error: dict[str, Any]) -> None:
    import builtins
    import importlib

    name, module = error.get("type", ""), error.get("module", "")
    cls: Any = None
    if module in ("builtins", ""):
        cls = getattr(builtins, name, None)
    elif module.startswith("src.") or module.startswith("spec_editor_"):
        with contextlib.suppress(Exception):
            cls = getattr(importlib.import_module(module), name, None)
    message = error.get("message", "")
    if not (isinstance(cls, type) and issubclass(cls, BaseException)):
        raise RemoteStorageError(f"{name}: {message}")
    exc = cls.__new__(cls)
    BaseException.__init__(exc, message)
    with contextlib.suppress(Exception):
        exc.__dict__.update(error.get("attrs") or {})
    raise exc


_POST_TLS = threading.local()


def _post(port: int, body: bytes, timeout: float) -> dict[str, Any]:
    pool: dict[int, http.client.HTTPConnection] | None = getattr(
        _POST_TLS, "conns", None
    )
    if pool is None:
        pool = {}
        _POST_TLS.conns = pool

    for attempt in range(2):
        conn = pool.get(port)
        reused = conn is not None
        if conn is None:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
            pool[port] = conn
        else:
            conn.timeout = timeout
            if conn.sock is not None:
                with contextlib.suppress(OSError):
                    conn.sock.settimeout(timeout)
        try:
            conn.request(
                "POST",
                "/mcp",
                body,
                {
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                    "Connection": "keep-alive",
                },
            )
            response = conn.getresponse()
            raw = response.read().decode("utf-8")
            will_close = response.will_close
            status = response.status
        except (http.client.HTTPException, OSError):
            pool.pop(port, None)
            with contextlib.suppress(Exception):
                conn.close()
            if reused and attempt == 0:
                continue
            raise
        if will_close:
            pool.pop(port, None)
            with contextlib.suppress(Exception):
                conn.close()
        if status != 200:
            raise RemoteStorageError(f"HTTP {status}")
        return reply_from_body(raw)
    raise RemoteStorageError("unreachable")


class _UnixHTTPConnection(http.client.HTTPConnection):
    """HTTP/1.1 connection over a local Unix domain socket."""

    def __init__(self, socket_path: str, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        import socket

        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


@implements("COM-3235", "COM-3236", silent=True)
def _post_unix(socket_path: str, body: bytes, timeout: float) -> dict[str, Any]:
    """Post an MCP JSON-RPC request to ``se-server`` over a Unix domain socket."""
    pool: dict[str, _UnixHTTPConnection] | None = getattr(
        _POST_TLS, "unix_conns", None
    )
    if pool is None:
        pool = {}
        _POST_TLS.unix_conns = pool

    for attempt in range(2):
        conn = pool.get(socket_path)
        reused = conn is not None
        if conn is None:
            conn = _UnixHTTPConnection(socket_path, timeout=timeout)
            pool[socket_path] = conn
        else:
            conn.timeout = timeout
            if conn.sock is not None:
                with contextlib.suppress(OSError):
                    conn.sock.settimeout(timeout)
        try:
            conn.request(
                "POST",
                "/mcp",
                body,
                {
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                    "Connection": "keep-alive",
                },
            )
            response = conn.getresponse()
            raw = response.read().decode("utf-8")
            will_close = response.will_close
            status = response.status
        except (http.client.HTTPException, OSError):
            pool.pop(socket_path, None)
            with contextlib.suppress(Exception):
                conn.close()
            if reused and attempt == 0:
                continue
            raise
        if will_close:
            pool.pop(socket_path, None)
            with contextlib.suppress(Exception):
                conn.close()
        if status != 200:
            raise RemoteStorageError(f"HTTP {status}")
        return reply_from_body(raw)
    raise RemoteStorageError("unreachable")


def reply_from_body(raw: str) -> dict[str, Any]:
    """The storage_call reply from an MCP HTTP body (JSON or the last SSE ``data:``)."""
    if "\ndata:" in "\n" + raw:
        raw = [
            line[5:].strip() for line in raw.splitlines() if line.startswith("data:")
        ][-1]
    message = json.loads(raw)
    result = message.get("result") or {}
    if "error" in message:
        raise RemoteStorageError(f"tool error: {str(message['error'])[:300]}")
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    try:
        reply = json.loads(result["content"][0]["text"])
    except (KeyError, IndexError, TypeError, ValueError):
        reply = None
    # A storage error comes back as {"status": "error", ...}, which the server marks
    # isError: hand it to the caller so it re-raises the storage's own exception.
    if isinstance(reply, dict) and "status" in reply:
        return reply
    raise RemoteStorageError(f"tool error: {str(result)[:300]}")


@implements("COM-3017")
class RemoteStorage(StorageAdapter):
    """:class:`StorageAdapter` whose every operation runs in the owning server.

    Reads are always fresh, so ``refresh_if_changed`` is a no-op. The element
    files stay on this host while the .md backend is the source of truth, so
    ``_aspects_path`` still points at them for the readers that SRC-BUG-1792
    lists in its shrinking baseline; no write ever happens here.
    """

    def __init__(self, project_path: str | Path, port: int, retry_s: float) -> None:
        self._project_path = Path(project_path)
        self._aspects_path = self._project_path / "aspects"
        self._native_model = None
        self._port = port
        self._retry_s = retry_s
        self._token = token_path(project_path).read_text(encoding="utf-8").strip()
        self._list_all_lock = threading.Lock()
        self._list_all_cache: tuple[str, list[ElementSummary]] | None = None

    @property
    def project_path(self) -> Path:
        return self._project_path

    def _call(self, op: str, **args: Any) -> Any:
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "spec_editor_system",
                    "arguments": {
                        "command": "storage_call",
                        "project_path": str(self._project_path),
                        "op": op,
                        "args": args,
                        "token": self._token,
                    },
                },
            },
            default=str,
        ).encode("utf-8")
        deadline = time.monotonic() + self._retry_s
        while True:
            try:
                reply = _post(self._port, body, timeout=max(30.0, self._retry_s))
                break
            except (OSError, http.client.HTTPException) as exc:
                # The server restarts during a promotion: wait for it, never write locally.
                if time.monotonic() >= deadline:
                    raise RemoteStorageError(
                        f"model server unreachable: {exc}"
                    ) from exc
                time.sleep(1.0)
                self._port = server_port(self._project_path) or self._port
        if reply.get("status") != "ok":
            _reraise(reply.get("error") or {})
        return reply.get("value")

    # StorageAdapter
    def read_element(self, element_id: str) -> Element:
        return Element.model_validate(self._call("read_element", element_id=element_id))

    def write_element(
        self,
        element: Element,
        dedupe_by_title: bool = True,
        id_prefix: str | None = None,
        intent: Literal["create", "update"] | None = None,
        actor: str | None = None,
        run_id: str | None = None,
        strict_refs: bool = False,
        refuse_shrink: bool = False,
        reason: str | None = None,
        caused_by: str | None = None,
        replace_provenance: bool = False,
    ) -> WriteResult:
        kwargs: dict[str, Any] = {
            "element": element.model_dump(mode="json"),
            "dedupe_by_title": dedupe_by_title,
            "id_prefix": id_prefix,
            "intent": intent,
            "actor": actor,
            "run_id": run_id,
        }
        if strict_refs:
            kwargs["strict_refs"] = strict_refs
        if refuse_shrink:
            kwargs["refuse_shrink"] = refuse_shrink
        if reason is not None:
            kwargs["reason"] = reason
        if caused_by is not None:
            kwargs["caused_by"] = caused_by
        if replace_provenance:
            kwargs["replace_provenance"] = replace_provenance
        value = self._call("write_element", **kwargs)
        with self._list_all_lock:
            self._list_all_cache = None
        return WriteResult.model_validate(value)

    def delete_element(self, element_id: str) -> None:
        self._call("delete_element", element_id=element_id)
        with self._list_all_lock:
            self._list_all_cache = None

    def allocate_id(self, prefix: str) -> str:
        return str(self._call("allocate_id", prefix=prefix))

    def list_aspect(
        self, aspect_name: str, offset: int = 0, limit: int = 0
    ) -> list[ElementSummary]:
        return [
            ElementSummary.model_validate(s)
            for s in self._call(
                "list_aspect", aspect_name=aspect_name, offset=offset, limit=limit
            )
        ]

    def list_all(self, offset: int = 0, limit: int = 0) -> list[ElementSummary]:
        if offset == 0 and limit == 0:
            rev = self.current_revision()
            with self._list_all_lock:
                if self._list_all_cache is not None and self._list_all_cache[0] == rev:
                    return list(self._list_all_cache[1])
            items = [
                ElementSummary.model_validate(s)
                for s in self._call("list_all", offset=0, limit=0)
            ]
            with self._list_all_lock:
                self._list_all_cache = (rev, items)
                return list(items)
        return [
            ElementSummary.model_validate(s)
            for s in self._call("list_all", offset=offset, limit=limit)
        ]

    def find_related(self, element_id: str) -> list[ElementSummary]:
        return [
            ElementSummary.model_validate(s)
            for s in self._call("find_related", element_id=element_id)
        ]

    def search(
        self, query: str, offset: int = 0, limit: int = 0
    ) -> list[ElementSummary]:
        return [
            ElementSummary.model_validate(s)
            for s in self._call("search", query=query, offset=offset, limit=limit)
        ]

    def get_element_path(self, element_id: str) -> str | None:
        return self._call("get_element_path", element_id=element_id)

    def get_element_paths(self) -> dict[str, str]:
        return dict(self._call("get_element_paths"))

    def count_all(self) -> int:
        return int(self._call("count_all"))

    def count_aspect(self, aspect_name: str) -> int:
        return int(self._call("count_aspect", aspect_name=aspect_name))

    def exists(self, element_id: str) -> bool:
        return bool(self._call("exists", element_id=element_id))

    def refresh_if_changed(self) -> bool:
        return False

    def refresh_in_background(self) -> None:
        """Nothing to start: the owning server holds and refreshes the index."""

    def held_revision(self) -> str:
        return self.current_revision()

    # Members of FilesystemStorage that callers outside the layer still use
    # (SRC-BUG-1792 E3 removes these calls; until then they run in the server).
    def current_revision(self) -> str:
        return str(self._call("current_revision"))

    @implements("COM-3018", "COM-3018.model_revision")
    def model_revision(self) -> str:
        return str(self._call("model_revision"))

    @implements("COM-3018", "COM-3018.list_by_type")
    def list_by_type(self, aspect_name: str, element_type: str) -> list[ElementSummary]:
        return [
            ElementSummary.model_validate(s)
            for s in self._call(
                "list_by_type", aspect_name=aspect_name, element_type=element_type
            )
        ]

    @implements("COM-3018", "COM-3018.subtree_ids")
    def subtree_ids(self, roots: str | Iterable[str]) -> set[str]:
        root_list = [roots] if isinstance(roots, str) else list(roots)
        if not root_list:
            return set()
        return set(self._call("subtree_ids", roots=root_list))

    @implements("COM-3018", "COM-3018.element_location")
    def element_location(self, element_id: str) -> str | None:
        try:
            return self._call("element_location", element_id=element_id)
        except RemoteStorageError as exc:
            if "unknown operation" not in str(exc):
                raise
            rel = self.get_element_path(element_id)
            return str(self._aspects_path / rel) if rel else None

    def get_summaries(self, element_ids: Any) -> dict[str, ElementSummary]:
        value = self._call("get_summaries", element_ids=list(element_ids))
        return {k: ElementSummary.model_validate(s) for k, s in value.items()}

    def duplicate_ids(self) -> set[str]:
        return set(self._call("duplicate_ids"))

    def reload_schema(self) -> None:
        """The server's storage owns the methodology schema."""


def server_port(project_path: str | Path) -> int | None:
    """The port of the server owning the project, when something listens on it.

    A listening socket is enough: a busy server may miss a liveness probe, and a
    caller must not fall back to its own storage while the owner runs.
    """
    import socket

    root = Path(project_path)
    candidates: list[int] = []
    if os.environ.get("SPEC_EDITOR_CONTROL_PORT"):
        candidates.append(int(os.environ["SPEC_EDITOR_CONTROL_PORT"]))
    live_record_port = _live_server_record_port(root)
    if live_record_port is not None:
        candidates.append(live_record_port)
    with contextlib.suppress(Exception):
        from src.config.project_registry import project_ports

        candidates.append(int(project_ports(root)["mcp"]))
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        record = json.loads((project_runtime_dir(root) / "mcp-http.json").read_text())
        candidates.append(int(record["port"]))
    for port in dict.fromkeys(candidates):
        with (
            contextlib.suppress(OSError),
            socket.create_connection(("127.0.0.1", port), timeout=1.0),
        ):
            return port
    return None


def _live_server_record_port(project_path: Path) -> int | None:
    """Return the recorded port when ``runtime/mcp-http.json`` names a live server PID."""
    try:
        record = json.loads(
            (project_runtime_dir(project_path) / "mcp-http.json").read_text(
                encoding="utf-8"
            )
        )
        pid = int(record["pid"])
        port = int(record["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if pid <= 0 or port <= 0:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        return port
    return port


@implements("COM-3017", "COM-3017.connect_remote")
def connect_remote(project_path: str | Path, retry_s: float) -> RemoteStorage | None:
    """A :class:`RemoteStorage` when a server owning this project runs, else None."""
    if not token_path(project_path).is_file():
        return None
    port = server_port(project_path)
    if port is None:
        port = _live_server_record_port(Path(project_path))
    if port is None:
        return None
    return RemoteStorage(project_path, port, retry_s)
