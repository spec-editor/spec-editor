"""The memory of error signatures: one failure, one record, one known action.

Failures repeat. 26–27.09 the same five of them came back three to five times
each — an account limit, a deploy loop, a restart storm, a blocked element, an
invalid registry — and every time a human or the operator analysed them from
scratch. COM-333 is the memory that makes the second occurrence cheap: the
analysis of a failure ends with a record here, and the record says what was
done about it and whether that worked.

**The signature is the triple, normalised.** A signature is computed from the
normalised error text, the role and the phase — and from nothing else
(:func:`compute_signature`). :func:`normalize_error_text` is what makes two
occurrences of one failure equal: task and plan ids, paths, timestamps and
numbers are the parts that differ between two runs of the same breakage, so
they are cut out before the hash. Same breakage, same signature; a different
role or a different phase is a different signature, because the action that
repairs it is different too.

**The record is the analysis.** :class:`ErrorSignatureRecord` carries the
signature, its three components, the action taken, the outcome of that action
(:class:`SignatureOutcome` — repaired / not repaired), the first and the last
time the signature was seen and how many times it has been seen. A failure
analysed without an action and an outcome written here is the defect COM-333
names.

**Upsert, never a second row.** The signature is the key:
:meth:`ErrorSignatureMemory.record_occurrence` merges into the existing record
— ``first_seen`` stays where it was, ``last_seen`` moves, ``occurrences``
grows. Two occurrences of one failure are one record with a count of two.

**A known action is a confirmed one.** :attr:`ErrorSignatureRecord.known_action`
is the action the next occurrence may be repaired with by code alone, and it
answers with an action only while that action's last observed outcome is
:attr:`SignatureOutcome.RESOLVED` *and* no application of it is still awaiting
its outcome (:attr:`ErrorSignatureRecord.action_pending`). That is what lets
COM-334 re-apply a stored action without a model and without a human, and what
takes the action away again the moment it fails to repair the failure twice.

The store is a JSON file beside the rest of the state, in the shape of
:mod:`data.role_pause` and :mod:`src.task_data.task_record`: one object keyed by
signature, rewritten in key order, and nothing here raises over a missing or
corrupt file — a memory that cannot be read is an empty memory, not a stopped
pipeline.

"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from src.tracing import implements, implements_module
from src.utils.timeutil import _iso

implements_module('COM-333')


#: Where the memory lives by default, relative to the project root — beside
#: the other state files (see :data:`data.role_pause.PAUSE_STATE_FILE`). The
#: location is configuration: ``delivery.environment_incident``'s
#: ``signature_memory_file`` of ``local.yaml`` overrides it, and this constant
#: is that key's default (see :func:`signature_memory_file`).
ERROR_SIGNATURE_STATE_FILE = Path(".spec-editor") / "error_signatures.json"

#: What every signature starts with, so a signature is recognisable in a
#: journal payload or an escalation text without being looked up.
SIGNATURE_PREFIX = "sig-"

#: How many hex characters of the digest a signature carries.
SIGNATURE_DIGEST_LENGTH = 16

#: What a missing component is stored as: a signature is always a triple, and
#: an absent role or phase is a value of its own rather than a hole.
UNKNOWN_COMPONENT = "unknown"

#: How much of the normalised text a record keeps. Long enough to tell two
#: failures apart, short enough that the state file stays readable.
MAX_NORMALIZED_LENGTH = 2000

#: The placeholders the normalisation leaves in place of what varies between
#: two occurrences of one failure.
ID_PLACEHOLDER = "<id>"
PATH_PLACEHOLDER = "<path>"
TIME_PLACEHOLDER = "<time>"
NUMBER_PLACEHOLDER = "<n>"

__all__ = [
    "ERROR_SIGNATURE_STATE_FILE",
    "MAX_NORMALIZED_LENGTH",
    "SIGNATURE_PREFIX",
    "UNKNOWN_COMPONENT",
    "ErrorSignatureMemory",
    "ErrorSignatureRecord",
    "SignatureComponents",
    "SignatureOutcome",
    "compute_signature",
    "normalize_error_text",
    "signature_components",
    "signature_memory_file",
]


@implements('COM-333')
def signature_memory_file(project_path: str | Path | None = None) -> Path:
    """The memory's location for this project, relative to its root.

    Read from the one section that configures the signature memory and the
    environment incident together —
    ``delivery.environment_incident.signature_memory_file`` of ``local.yaml``,
    through :func:`data.role_pause.load_environment_incident_config`, so the
    file the qualification counts out of and the file a journal payload names
    are never two different files. An absent or invalid section leaves
    :data:`ERROR_SIGNATURE_STATE_FILE`.

    """
    from src.extensions.symbols import PluginUnavailableError, plugin_symbol

    try:
        load_cfg = plugin_symbol(
            "pipeline_data.role_pause", "load_environment_incident_config"
        )
        return Path(load_cfg(project_path).signature_memory_file)
    except PluginUnavailableError:
        if project_path is not None:
            try:
                from src.config.layered_settings import read_project_settings

                data = read_project_settings(project_path)
                val = (
                    data.get("delivery", {})
                    .get("environment_incident", {})
                    .get("signature_memory_file")
                )
                if isinstance(val, str) and val.strip():
                    return Path(val.strip())
            except Exception:
                pass
        return Path(ERROR_SIGNATURE_STATE_FILE)


# ── Normalisation ──

#: An ISO timestamp, a bare date and a bare clock time — in that order, so the
#: longest form is consumed whole rather than left as a date plus a time.
_TIME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\d{4}-\d{2}-\d{2}[t ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:z|[+-]\d{2}:?\d{2})?"
    ),
    re.compile(r"\d{4}-\d{2}-\d{2}"),
    re.compile(r"\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?"),
)

#: A uuid, and any long run of hex — a run id, a commit, a digest.
_HEX_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"),
    re.compile(r"\b[0-9a-f]{8,}\b"),
)

#: Every id this system spells as *letters-digits*: ``t-12``, ``plan-0007``,
#: ``com-333``, ``src-bug-129``, ``q-0220``. The id of the task or the plan a
#: failure happened on is exactly what two occurrences of one failure differ
#: in, so it never reaches the hash.
_ID_PATTERN = re.compile(r"\b[a-z][a-z]*(?:-[a-z]+)*-\d+\b")

#: A filesystem path, posix or windows, absolute or relative: at least one
#: separator between two name-shaped parts.
_PATH_PATTERN = re.compile(
    r"(?:[a-z]:)?(?:[/\\][\w.~-]+|[\w.~-]+(?:[/\\][\w.~-]+)+)[/\\]?"
)

#: Anything numeric that survived the patterns above — a port, a count, a
#: line number, a byte size.
_NUMBER_PATTERN = re.compile(r"\d+(?:[.,]\d+)?")

#: Runs of whitespace, collapsed so a wrapped message and a one-line one are
#: the same message.
_WHITESPACE_PATTERN = re.compile(r"\s+")


@implements('COM-333')
def normalize_error_text(text: str) -> str:
    """``text`` with everything that varies between two occurrences removed.

    Lowercased, then — in this order — timestamps, uuids and long hex runs,
    task/plan/element ids, paths and plain numbers are replaced by their
    placeholder, and whitespace is collapsed. The order matters: a path is
    read after the ids inside it are already placeholders, and bare numbers
    last, so a date is never mistaken for three of them.

    Deterministic and total: the same text always gives the same result, and
    an empty or whitespace-only text gives ``""``.

    """
    normalized = text.lower()
    for pattern in _TIME_PATTERNS:
        normalized = pattern.sub(TIME_PLACEHOLDER, normalized)
    for pattern in _HEX_PATTERNS:
        normalized = pattern.sub(ID_PLACEHOLDER, normalized)
    normalized = _ID_PATTERN.sub(ID_PLACEHOLDER, normalized)
    normalized = _PATH_PATTERN.sub(PATH_PLACEHOLDER, normalized)
    normalized = _NUMBER_PATTERN.sub(NUMBER_PLACEHOLDER, normalized)
    normalized = _WHITESPACE_PATTERN.sub(" ", normalized).strip()
    return normalized[:MAX_NORMALIZED_LENGTH]


def _component(value: str) -> str:
    """One of the two short components, as it is stored and hashed."""
    cleaned = _WHITESPACE_PATTERN.sub(" ", value.lower()).strip()
    return cleaned or UNKNOWN_COMPONENT


@implements('COM-333')
class SignatureComponents(BaseModel):
    """The three things a signature is computed from, and nothing else.

    Carried as one value so the signature and the components a journal event
    or an escalation text has to name cannot drift apart.

    """

    model_config = ConfigDict(frozen=True)

    #: The error text, already normalised by :func:`normalize_error_text`.
    error_text: str = ""
    role: str = UNKNOWN_COMPONENT
    phase: str = UNKNOWN_COMPONENT

    @property
    def signature(self) -> str:
        """The signature of this triple — the store's key."""
        digest = hashlib.sha256(
            "\x1f".join((self.error_text, self.role, self.phase)).encode("utf-8")
        ).hexdigest()
        return f"{SIGNATURE_PREFIX}{digest[:SIGNATURE_DIGEST_LENGTH]}"

    def as_payload(self) -> dict[str, str]:
        """The triple as a journal payload or an escalation names it."""
        return {
            "error_text": self.error_text,
            "role": self.role,
            "phase": self.phase,
        }


@implements('COM-333')
def signature_components(error_text: str, role: str, phase: str) -> SignatureComponents:
    """The normalised triple of one failure.

    """
    return SignatureComponents(
        error_text=normalize_error_text(error_text),
        role=_component(role),
        phase=_component(phase),
    )


@implements('COM-333')
def compute_signature(error_text: str, role: str, phase: str) -> str:
    """The signature of one failure — deterministic on the triple alone.

    Two failures that differ only in the ids, paths, times and numbers of
    their text, with the same role and the same phase, have one signature.

    """
    return signature_components(error_text, role, phase).signature


# ── The record ──


class SignatureOutcome(StrEnum):
    """What came of the action taken for a signature (COM-333)."""

    #: Repaired — the action repaired the failure.
    RESOLVED = "resolved"
    #: Not repaired — the action was taken and the failure stood.
    NOT_RESOLVED = "not_resolved"


@implements('COM-333')
class ErrorSignatureRecord(BaseModel):
    """One signature's memory: the triple, the action, the outcome, the count.

    """

    model_config = ConfigDict(frozen=True)

    signature: str
    #: The three components, stored beside the signature they were hashed
    #: into: a record whose components are unknown could not be explained to
    #: a human, and COM-335's escalation has to name them.
    error_text: str = ""
    role: str = UNKNOWN_COMPONENT
    phase: str = UNKNOWN_COMPONENT
    #: The action taken the last time this failure was analysed.
    action: str = ""
    #: The last *observed* outcome of that action.
    outcome: SignatureOutcome = SignatureOutcome.NOT_RESOLVED
    #: An application of ``action`` whose outcome is not observed yet. While
    #: it stands the action is not offered again — the failure coming back is
    #: what closes it, and it closes it as ``not_resolved``.
    action_pending: bool = False
    first_seen: str
    last_seen: str
    occurrences: int = Field(default=1, ge=1)

    @property
    def components(self) -> SignatureComponents:
        """The triple this signature was computed from."""
        return SignatureComponents(
            error_text=self.error_text, role=self.role, phase=self.phase
        )

    @property
    @implements('COM-333')
    def known_action(self) -> str | None:
        """The action code may re-apply for this signature, or ``None``.

        An action is known only while it is recorded, its last observed
        outcome is :attr:`SignatureOutcome.RESOLVED` and no application of it
        is still awaiting an outcome — the three conditions COM-334 re-applies
        under and COM-335 refuses to escalate under.

        """
        if not self.action or self.action_pending:
            return None
        if self.outcome is not SignatureOutcome.RESOLVED:
            return None
        return self.action


# ── The store ──


@implements('COM-333')
class ErrorSignatureMemory:
    """The signature records of one project, in one JSON file.

    ``project_path`` is the project root; the file is the configured
    :func:`signature_memory_file` under it. Reading never raises — a
    missing or corrupt file is an empty memory. Writing is an upsert on the
    signature, so the same failure seen twice is one record.

    """

    def __init__(self, project_path: str | Path) -> None:
        self._path = Path(project_path) / signature_memory_file(project_path)
        self._records: dict[str, ErrorSignatureRecord] = _load(self._path)

    @property
    def path(self) -> Path:
        """The state file — what a journal event links a record by."""
        return self._path

    # ── reading ──

    def __len__(self) -> int:
        return len(self._records)

    def records(self) -> list[ErrorSignatureRecord]:
        """Every record, in signature order."""
        return [self._records[key] for key in sorted(self._records)]

    def get(self, signature: str) -> ErrorSignatureRecord | None:
        """The record of ``signature``, or ``None`` when it is new."""
        return self._records.get(signature)

    def find(
        self, error_text: str, role: str, phase: str
    ) -> ErrorSignatureRecord | None:
        """The record of the failure this triple describes, or ``None``."""
        return self.get(compute_signature(error_text, role, phase))

    # ── writing ──

    @implements('COM-333')
    def record_occurrence(
        self,
        components: SignatureComponents,
        *,
        action: str | None = None,
        outcome: SignatureOutcome | None = None,
        action_pending: bool | None = None,
        now: datetime | None = None,
        count: bool = True,
    ) -> ErrorSignatureRecord:
        """Write one appearance of one signature — upsert, never a second row.

        A signature seen for the first time gets a record with
        ``first_seen == last_seen`` and a count of one. A signature already
        stored keeps its ``first_seen`` and gets a later ``last_seen`` and a
        count one higher. ``action``, ``outcome`` and ``action_pending`` left
        at ``None`` leave the stored value alone, so an appearance can be
        recorded without claiming anything about the action.

        ``count=False`` records the analysis of an appearance already counted
        (an outcome learned later) rather than a new appearance.

        """
        moment = _iso(now)
        existing = self._records.get(components.signature)
        if existing is None:
            record = ErrorSignatureRecord(
                signature=components.signature,
                error_text=components.error_text,
                role=components.role,
                phase=components.phase,
                action=action or "",
                outcome=outcome or SignatureOutcome.NOT_RESOLVED,
                action_pending=bool(action_pending),
                first_seen=moment,
                last_seen=moment,
                occurrences=1,
            )
        else:
            record = existing.model_copy(
                update={
                    "last_seen": moment if count else existing.last_seen,
                    "occurrences": existing.occurrences + (1 if count else 0),
                    "action": existing.action if action is None else action,
                    "outcome": existing.outcome if outcome is None else outcome,
                    "action_pending": (
                        existing.action_pending
                        if action_pending is None
                        else action_pending
                    ),
                }
            )
        return self._store(record)

    @implements('COM-333')
    def record_outcome(
        self,
        signature: str,
        outcome: SignatureOutcome,
        *,
        action: str | None = None,
        now: datetime | None = None,
    ) -> ErrorSignatureRecord | None:
        """What came of the action taken for ``signature``.

        Closes any pending application: after this call the record states one
        observed outcome, so :attr:`ErrorSignatureRecord.known_action` either
        offers the action to the next occurrence
        (:attr:`SignatureOutcome.RESOLVED`) or stops offering it at all.
        ``None`` when the signature is not in the memory — there is nothing to
        record an outcome against.

        The appearance is not counted again and ``last_seen`` is not moved: an
        outcome is learned about an appearance already recorded.

        """
        existing = self._records.get(signature)
        if existing is None:
            return None
        record = existing.model_copy(
            update={
                "outcome": outcome,
                "action": existing.action if action is None else action,
                "action_pending": False,
                "last_seen": existing.last_seen if now is None else _iso(now),
            }
        )
        return self._store(record)

    # ── persistence ──

    def _store(self, record: ErrorSignatureRecord) -> ErrorSignatureRecord:
        self._records[record.signature] = record
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(
            json.dumps(
                {
                    key: self._records[key].model_dump(mode="json")
                    for key in sorted(self._records)
                },
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        return record


def _load(path: Path) -> dict[str, ErrorSignatureRecord]:
    """Every stored record, by signature — ``{}`` for anything unreadable."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    records: dict[str, ErrorSignatureRecord] = {}
    for signature, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        try:
            record = ErrorSignatureRecord.model_validate(
                {"signature": str(signature), **entry}
            )
        except ValueError:
            continue
        records[record.signature] = record
    return records
