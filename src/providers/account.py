"""The account one ``claude-code`` call is launched as, and its environment.

The provider adapter (:class:`~src.providers.claude_code_provider.ClaudeCodeProvider`)
only needs to know *how* to launch the CLI as one account; *which* account a
call runs as is the provider-selection extension point's answer
(:mod:`src.providers.factory`). Without a plugin there is one account — the
login the CLI finds on its own — and nothing here rotates or ranks.

**The launch environment (COM-184, COM-1370).** :func:`build_child_env` is
the one place that builds it, for the chat provider and for the coder runner
alike. It is an explicit allow-list (:data:`CHILD_ENV_KEYS`, plus ``XDG_*``
on Linux), never a copy of the parent's environment: a variable the list does
not name — the ambient login and session state of :data:`INHERITED_LOGIN_ENV`
and any queue prefix included — does not reach the child. The list carries
the host OS's login variables (``USER``/``LOGNAME``, ``HOME``), so the CLI
still finds its own login, and the selected account's own variables are put
on top afterwards, so the launch carries the account's login by construction.





"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from src.tracing import implements, implements_module

implements_module(
    "COM-121",
    "COM-184",
    "COM-639",
    "COM-1370",
    "COM-2789",
    note="descendants keep inherited test-process identity.",
)


#: Environment variable that points the CLI at one account's own directory.
CONFIG_DIR_ENV = "CLAUDE_CONFIG_DIR"

#: Environment variable that authenticates the CLI without an interactive
#: login at all (``claude setup-token``) — an account may declare this
#: instead of, or alongside, a configuration directory (COM-183).
OAUTH_TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"

#: The inherited variables a CLI launch must never take from the parent, so
#: :data:`CHILD_ENV_KEYS` never names them: the ambient login
#: (``CLAUDE_CONFIG_DIR``/``CLAUDE_CODE_OAUTH_TOKEN``, which only the selected
#: account sets, with its own) and the state an enclosing ``claude`` session
#: exports about *itself* — its pid, its session id, its messaging socket and
#: token. None of them belongs to the account the task was routed to, and
#: letting one through is what lets a parent session's login answer for a
#: child launch (COM-184).
INHERITED_LOGIN_ENV: frozenset[str] = frozenset(
    {
        CONFIG_DIR_ENV,
        OAUTH_TOKEN_ENV,
        "CLAUDECODE",
        "CLAUDE_PID",
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_CODE_EXECPATH",
        "CLAUDE_CODE_SESSION_ID",
        "CLAUDE_CODE_CHILD_SESSION",
        "CLAUDE_CODE_SESSION_ATTENDED",
        "CLAUDE_CODE_MESSAGING_SOCKET",
        "CLAUDE_CODE_MESSAGING_TOKEN",
        "CLAUDE_CODE_SSE_PORT",
    }
)

__all__ = [
    "CONFIG_DIR_ENV",
    "INHERITED_LOGIN_ENV",
    "OAUTH_TOKEN_ENV",
    "AccountIsolation",
    "CHILD_ENV_KEYS",
    "build_child_env",
]


@dataclass(frozen=True, slots=True)
@implements("COM-121", "COM-183")
class AccountIsolation:
    """The environment one ``claude-code`` account is launched in (COM-121,
    COM-183).

    ``config_dir`` is ``None`` for a **token-only** account: it declares no
    configuration directory of its own and authenticates purely through
    ``token`` (``CLAUDE_CODE_OAUTH_TOKEN``, ``claude setup-token``) — the
    CLI needs no directory to run under a token.



    """

    account_id: str
    config_dir: Path | None = None
    home: Path | None = None
    token: str = ""

    def __post_init__(self) -> None:
        """Refuse an isolation that carries no login at all (COM-184).

        :attr:`env` of such an account would be empty, and overlaying an
        empty environment on a cleaned one launches the CLI as nobody —
        which is the ``Not logged in`` an account is supposed to prevent.
        """
        if self.config_dir is None and not self.token:
            raise ValueError(
                f"account {self.account_id!r} declares neither a configuration "
                f"directory nor a token: there is nothing to launch the CLI "
                f"with, and an account whose environment is empty would run "
                f"on the ambient login (COM-184)"
            )

    @property
    def env(self) -> dict[str, str]:
        """The variables the CLI launch is overlaid with.

        ``HOME`` is only set when the account declares one: pointing an
        account at another home is a bigger hammer than it usually needs,
        and ``CLAUDE_CONFIG_DIR`` alone already separates the logins.
        ``CLAUDE_CODE_OAUTH_TOKEN`` is set whenever the account declares a
        token, config directory or not (COM-183).
        """
        env: dict[str, str] = {}
        if self.config_dir is not None:
            env[CONFIG_DIR_ENV] = str(self.config_dir)
        if self.home is not None:
            env["HOME"] = str(self.home)
        if self.token:
            env[OAUTH_TOKEN_ENV] = self.token
        return env


#: The only variables a child launch takes from the parent (COM-1370). Each key
#: carries the reason it is there.
CHILD_ENV_KEYS: frozenset[str] = frozenset(
    {
        # executable lookup for the CLI and the tools it starts
        "PATH",
        # CLI's own config/credentials location (Linux login files live under it)
        "HOME",
        # macOS Keychain item of the CLI login is looked up by user name;
        # without USER every `claude -p` answers «Not logged in» (SRC-BUG-517)
        "USER",
        "LOGNAME",
        # locale of the child's output
        "LANG",
        # lets the child import the project's own packages
        "PYTHONPATH",
        # the project key: the queue prefix is derived from it, not passed on
        "SPEC_EDITOR_PROJECT",
        "SPEC_EDITOR_PROJECT_KEY",
        # the engine address the child's MCP calls go to
        "SPEC_EDITOR_ENGINE_URL",
        # config directories of the builds and of the engine state
        "SPEC_EDITOR_BUILDS",
        "SPEC_EDITOR_STATE_DIR",
        "SPEC_EDITOR_TEST_PROCESS",
        "PYTEST_CURRENT_TEST",
    }
)

#: Prefix of the XDG base-directory variables (``XDG_CONFIG_HOME``,
#: ``XDG_DATA_HOME`` ...): on Linux the CLI finds its login through them.
#: Taken from the parent on Linux only.
CHILD_ENV_XDG_PREFIX = "XDG_"


RUN_HOME_PREFIX = "spec-editor-home-"


@implements("COM-1450")
def make_run_home() -> Path:
    """A fresh per-run CLI home under the temp dir."""
    return Path(tempfile.mkdtemp(prefix=RUN_HOME_PREFIX))


@implements("COM-1450")
def remove_run_home(home: Path | None) -> None:
    """Remove a per-run CLI home; never raises."""
    if home is None:
        return
    try:
        shutil.rmtree(home, ignore_errors=True)
    except OSError:
        pass


@implements(
    "COM-1370",
    "COM-184",
    "COM-2032",
    note="a child of a coder workspace installs only into its own environment",
)
def build_child_env(
    account: AccountIsolation | None,
    *,
    base: dict[str, str] | None = None,
) -> dict[str, str]:
    """The explicit, minimal environment of one agent child process.

    Only the names in :data:`CHILD_ENV_KEYS` (plus the ``XDG_*`` variables on
    Linux) are taken from the parent; every other variable (including a queue
    prefix, which comes from the project key) never reaches the child. The
    selected account's own variables (``CLAUDE_CONFIG_DIR`` and/or
    ``CLAUDE_CODE_OAUTH_TOKEN``, ``HOME`` when declared) are put on top.
    ``account`` is ``None`` for a call with no selected account: then the child
    has no login of its own, but still the login variables of the host OS.



    """
    source = os.environ if base is None else base
    xdg = sys.platform.startswith("linux")
    env = {
        k: v
        for k, v in source.items()
        if k in CHILD_ENV_KEYS or (xdg and k.startswith(CHILD_ENV_XDG_PREFIX))
    }
    if account is not None:
        env.update(account.env)
    from src.providers.shared_env_guard import (
        route_to_workspace_env,
        workspace_environment,
    )

    return route_to_workspace_env(env, workspace_environment.get())
