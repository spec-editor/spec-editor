"""Executable wheel contract for the read-only receiver port (@implements COM-1713).

The receiving gate and component-install preflight run these fixtures. All
fixture files live in a disposable project, outside the receiving Source tree.
No native writer is started and no database is opened.
"""

import hashlib
import importlib
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

_FIELDS = {
    "mode",
    "since",
    "reason",
    "pid",
    "retry_attempts",
    "last_retry",
    "last_notice",
    "notice_error",
}


def _tested_runtime_dir(receiver_status, explicit_port):
    package = __package__ or "spec_editor_core_bridge"
    if explicit_port:
        module_name = getattr(receiver_status, "__module__", None) or ""
        owner = module_name.rpartition(".")[0]
        if owner and (
            owner == "spec_editor_core_bridge" or f"{owner}.receiver" in sys.modules
        ):
            package = owner
    try:
        paths = importlib.import_module(f"{package}.paths")
    except ImportError:
        return None
    helper = getattr(paths, "runtime_dir", None)
    return helper if callable(helper) else None


def check_receiver_status(receiver_status=None):
    """Return a critical contract mismatch, or None for the three pinned states."""
    expected = {
        "not-migrated": dict(
            fields=["mode", "reason", "since"], mode="inactive", since=None
        ),
        "receiver": dict(
            fields=sorted(_FIELDS), mode="receiver", since="contract-since"
        ),
        "direct-fifo": dict(
            fields=sorted(_FIELDS), mode="direct-fifo", since="contract-since"
        ),
    }
    observed = {}
    state = "not-migrated"
    explicit_port = receiver_status is not None
    try:
        if receiver_status is None:
            if __package__:
                from .receiver import receiver_status
            else:
                from spec_editor_core_bridge.receiver import receiver_status

        with TemporaryDirectory(prefix="receiver-contract-") as directory:
            project = Path(directory)
            helper = _tested_runtime_dir(receiver_status, explicit_port)
            base = helper(project) if helper is not None else project / "runtime"
            store = base / "tracestorage"
            for state in expected:
                if state != "not-migrated":
                    store.mkdir(parents=True, exist_ok=True)
                    (store / "events.sqlite").touch()
                    path = store / "receiver.json"
                    path.write_text(
                        json.dumps(
                            dict(
                                version=1,
                                project=str(project.resolve()),
                                mode=state,
                                state="ready",
                                since="contract-since",
                                admission="fifo",
                                address="127.0.0.1:4000",
                                token="a" * 64,
                            )
                        )
                    )
                    path.chmod(0o600)
                status = receiver_status(str(project))
                observed[state] = dict(
                    fields=sorted(status), mode=status["mode"], since=status["since"]
                )
                if state == "not-migrated" and store.exists():
                    observed[state]["created_store"] = True
    except Exception as error:
        observed[state] = dict(error=type(error).__name__)
    if observed == expected:
        return None
    changed = [name for name in expected if observed.get(name) != expected[name]]

    def digest(value):
        return hashlib.sha256(
            json.dumps(value, sort_keys=True, default=str).encode()
        ).hexdigest()

    return dict(
        function="spec_editor_core_bridge.receiver.receiver_status",
        expected_hash=digest(expected),
        actual_hash=digest(observed),
        critical=True,
        component="tracestorage",
        reason="receiver_status contract changed: " + ", ".join(changed),
    )


if __name__ == "__main__":
    # Launched with python -I by drift_check: resolve the installed wheel,
    # even though the receiving gate itself loads the checkout's declarations.
    from spec_editor_core_bridge.receiver import receiver_status

    mismatch = check_receiver_status(receiver_status)
    print(json.dumps(mismatch))
    raise SystemExit(bool(mismatch))
