#!/usr/bin/env python3
"""Commit gate for the public spec-editor repository.

@implements COM-389

Only the owner commits to the public repository, and only when
``scripts/check_public_tree.py`` finds no placement or wording violation.
No pipeline role (manager, coder, tester, devops) commits or pushes here:
a pipeline process identifies itself by setting ``SPEC_EDITOR_PIPELINE_ROLE``
in its environment, and any value other than ``owner`` is refused. Every
refusal is written to the project journal (kind ``commit/blocked``) with
its reason before the hook exits non-zero, so ``git commit`` never
completes.

Wire it in by copying ``.pre-commit-hook.sample`` to ``.git/hooks/pre-commit``.
"""

from __future__ import annotations

import importlib.util
import io
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path

SELF_DIR = Path(__file__).resolve().parent
ROOT = SELF_DIR.parent
OWNER_ROLE = "owner"
ROLE_ENV_VAR = "SPEC_EDITOR_PIPELINE_ROLE"


def _actor_role() -> str:
    """The role attempting the commit; pipeline processes set ``ROLE_ENV_VAR``.

    An unset (or blank) value means an interactive commit by the owner.
    """
    return os.environ.get(ROLE_ENV_VAR, "").strip() or OWNER_ROLE


def _load_check_public_tree():
    spec = importlib.util.spec_from_file_location(
        "check_public_tree", SELF_DIR / "check_public_tree.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_audit() -> tuple[bool, str]:
    """Run the public-tree audit against ``ROOT``; return (passed, output)."""
    module = _load_check_public_tree()
    module.ROOT = ROOT
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        exit_code = module.main()
    return exit_code == 0, buffer.getvalue().strip()


def _log_blocked(reason: str, detail: str) -> None:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from src.journal.writer import JournalWriter

    JournalWriter(ROOT).append(
        "commit/blocked",
        {"reason": reason, "detail": detail, "actor_role": _actor_role()},
    )


def main() -> int:
    role = _actor_role()
    if role != OWNER_ROLE:
        detail = (
            f"commit attempted by pipeline role {role!r}; only the owner may commit"
        )
        _log_blocked("non_owner_role", detail)
        print(f"Commit blocked: {detail}", file=sys.stderr)
        return 1

    passed, audit_output = _run_audit()
    if not passed:
        _log_blocked("audit_failed", audit_output)
        print("Commit blocked: public-tree audit failed.\n", file=sys.stderr)
        print(audit_output, file=sys.stderr)
        return 1

    print("Commit gate: OK (owner, clean public-tree audit).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
