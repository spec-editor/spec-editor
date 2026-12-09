"""The skills catalog as a service, and the security policy kept over it.

COM-081 has the Project Manager compose a role for a task out of catalog
skills, and the one thing it may never do is compose it out of a skill the
catalog does not hold or the project refuses. The pieces of that rule already
exist as data and a pure gate —
:class:`~src.delegation.role_spec.SkillCatalog`,
:class:`~src.delegation.role_spec.SkillCatalogEntry` and
:func:`~src.delegation.role_spec.check_skill` — and this module is what a
manager actually holds: the catalog read off the project, the marks a human
put on it, and the two questions a manager asks of it.

Four things, in the order a manager uses them.

The policy — :class:`SkillSecurityPolicy`
    The marks: which skills the scan called ``dangerous``, which sit in
    quarantine, which a human approved out of it, which were scanned clean,
    and what the project prohibits its roles from using at all. It is kept in
    ``skills.security.yaml`` beside the project's own skills
    (:func:`load_policy`, :func:`save_policy`), because a mark is a decision
    about a skill and outlives whichever manager is running. Marking is
    :meth:`~SkillSecurityPolicy.marked_dangerous` and its three neighbours,
    each returning a new policy — a mark is a change of the project's state,
    not of an object somebody happens to hold.

The catalog — :func:`load_catalog`
    The skills shipped with spec-editor (``data/skills/<skill-id>/SKILL.md``)
    and the ones the project added, with the policy laid over them. The shipped ones are
    :attr:`~src.delegation.role_spec.SkillScanVerdict.SAFE`; a skill only the
    project declares is
    :attr:`~src.delegation.role_spec.SkillScanVerdict.UNSCANNED` until a scan
    says otherwise, which is the conservative side of the gate — a file
    dropped into the project directory does not become a competence a role may
    be built from.

The search — :func:`search_skills`
    «Pick skills from the catalog» starts from the task as it was worded, so
    the search matches the task's own words against the catalog's names and
    descriptions and ranks what it finds. It is deterministic (the same
    wording always yields the same order, ties broken by skill name), because
    the role composed for a task is composed from what this returns.

The selection — :func:`select_skills`
    The search's result run through the gate, plus whatever skills the caller
    requires outright. A required skill that is absent from the catalog or
    blocked stops the selection: :attr:`SkillSelection.may_compose` is false
    and :attr:`SkillSelection.blocked` says why, which is COM-081's «the role is not
    created, and the task is escalated to the owner with the reason». A merely
    *suggested* skill — one the search proposed — is passed over instead, since
    nothing asked for it by name.

:class:`SkillCatalogService` ties the four together and carries the two rules
that are about rights rather than about skills:

* the project's prohibitions come down onto every role composed from this
  catalog (:meth:`SkillCatalogService.inherit`), and a skill whose every tool
  the project prohibits is refused by the gate itself;
* the SOUL is the human's — :meth:`SkillCatalogService.write_identity` writes
  :attr:`~src.delegation.role_spec.RoleSpec.identity` on behalf of a human and
  refuses an agent author with
  :class:`~src.delegation.role_spec.SoulWriteError`. No mark, no policy and no
  catalog entry changes that.

Composing the role itself is :func:`~src.delegation.role_composer.compose_role`'s
work and storing it is :mod:`src.delegation.role_store`'s; this module only
decides which skills may go into one.



"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, field_validator

from src.config._data_path import data_path
from src.delegation.role_spec import (
    Author,
    BlockedSkill,
    RoleSpec,
    SkillCatalog,
    SkillCatalogEntry,
    SkillScanVerdict,
    SoulWriteError,
    assert_soul_write_allowed,
    check_skill,
    normalise_skill,
    set_identity,
)
from src.delegation.role_store import write_atomic
from src.delegation.role_vector import SkillVector
from src.delegation.skill_md import load_skill_catalog, load_skill_md
from src.extensions.registry import get_extension
from src.tracing import implements, implements_module

implements_module("COM-081", "COM-080")


__all__ = [
    "DESCRIPTION_MATCH_WEIGHT",
    "MIN_TOKEN_LENGTH",
    "NAME_MATCH_WEIGHT",
    "POLICY_FILE_NAME",
    "SCORE_PRECISION",
    "SKILL_LOADED_KIND",
    "SKILL_PROMPTS_EMPTY_KIND",
    "SkillCatalogService",
    "SkillMatch",
    "SkillSecurityPolicy",
    "SkillSelection",
    "load_catalog",
    "load_policy",
    "load_skill_prompts",
    "save_policy",
    "search_skills",
    "select_skills",
]

logger = logging.getLogger(__name__)

#: Journal event kind for one skill's prompt successfully loaded by
#: :func:`load_skill_prompts`.
SKILL_LOADED_KIND = "delegation/skill-catalog-loaded"

#: Journal event kind for a :func:`load_skill_prompts` call that came back
#: with no prompt at all.
SKILL_PROMPTS_EMPTY_KIND = "delegation/skill-catalog-empty"

#: Where a project keeps the marks put on its skills.
POLICY_FILE_NAME = "skills.security.yaml"

#: A task word that matched the skill's own name is worth twice one that only
#: matched its description: the name is what the skill is, the description is
#: what it says about itself.
NAME_MATCH_WEIGHT = 1.0
DESCRIPTION_MATCH_WEIGHT = 0.5

#: Digits a match score is rounded to. Part of determinism, not presentation:
#: the same wording must always produce the same order.
SCORE_PRECISION = 6

#: Shorter words are dropped from both sides of the match — «the», «to, "to",
#: "of" are in every task statement and say nothing about the skills it needs.
MIN_TOKEN_LENGTH = 3

_WORDS = re.compile(r"[^0-9a-z\u0430-\u044f\u0451]+", re.IGNORECASE)


def _tokens(text: str) -> tuple[str, ...]:
    """The text as the words both sides of the search are matched in.

    Lower case, non-word characters dropped, short words dropped, duplicates
    collapsed — a word repeated in the task statement does not make the skill
    it matched a better match.
    """
    seen: dict[str, None] = {}
    for word in _WORDS.split(text.lower()):
        if len(word) >= MIN_TOKEN_LENGTH:
            seen.setdefault(word, None)
    return tuple(seen)


def _distinct_skills(values: Iterable[str]) -> tuple[str, ...]:
    """Canonical skill names, blanks dropped, first of each duplicate kept."""
    seen: dict[str, None] = {}
    for value in values:
        canonical = normalise_skill(value)
        if canonical:
            seen.setdefault(canonical, None)
    return tuple(seen)


def _distinct_tools(values: Iterable[str]) -> tuple[str, ...]:
    """Tool names as written, stripped, blanks dropped, duplicates collapsed.

    Tools are not canonicalised the way skills are: ``Bash`` is the name of a
    tool and ``bash`` is a different string, so a prohibition has to be written
    the way the tool is.
    """
    seen: dict[str, None] = {}
    for value in values:
        stripped = value.strip()
        if stripped:
            seen.setdefault(stripped, None)
    return tuple(seen)


def _added(values: Sequence[str], name: str) -> tuple[str, ...]:
    """``values`` with ``name`` appended, unless it is already there."""
    return tuple(values) if name in values else (*values, name)


def _removed(values: Sequence[str], name: str) -> tuple[str, ...]:
    """``values`` without ``name``."""
    return tuple(value for value in values if value != name)


# ── the marks a human put on the catalog ───────────────────────────────


@implements("COM-081")
class SkillSecurityPolicy(BaseModel):
    """What the project says about its skills, and what it forbids outright.

    Four lists of skill names and one of tool names. The skill lists are read
    in the order the gate reads them, which is why a name in both
    :attr:`safe` and :attr:`dangerous` is dangerous: the ``dangerous`` verdict
    is final and nothing in this policy is allowed to argue with it.
    :attr:`approved` lifts :attr:`quarantined` and only that — an approved
    dangerous skill stays refused, as
    :func:`~src.delegation.role_spec.check_skill` reads the verdict before the
    approval flag.

    :attr:`prohibitions` is the project's own: the tools no composed role may
    hold, whatever skill would have granted them. They come down onto every
    role (:meth:`SkillCatalogService.inherit`) and they also close the gate on
    a skill whose every tool is prohibited, since attaching it would give the
    role a competence it could not use.

    Frozen: a mark is a new policy (:meth:`marked_dangerous`,
    :meth:`marked_quarantined`, :meth:`marked_approved`, :meth:`marked_safe`),
    which is what lets the caller save it and journal it as a decision.


    """

    model_config = ConfigDict(frozen=True)

    #: Scanned and found clean — a project skill named here is attachable.
    safe: tuple[str, ...] = ()
    #: Refused for good; no approval and no later mark short of a re-scan lifts it.
    dangerous: tuple[str, ...] = ()
    #: Held back until a human decides.
    quarantined: tuple[str, ...] = ()
    #: A human's decision to let a quarantined skill through.
    approved: tuple[str, ...] = ()
    #: Tools no composed role of this project may hold.
    prohibitions: tuple[str, ...] = ()

    @field_validator("safe", "dangerous", "quarantined", "approved")
    @classmethod
    def _skills(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _distinct_skills(value)

    @field_validator("prohibitions")
    @classmethod
    def _tools(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _distinct_tools(value)

    @implements("COM-081")
    def verdict_for(
        self,
        name: str,
        default: SkillScanVerdict = SkillScanVerdict.UNSCANNED,
    ) -> SkillScanVerdict:
        """What the policy says the scan said about ``name``.

        ``default`` is what the source of the skill already said — shipped
        skills arrive :attr:`~src.delegation.role_spec.SkillScanVerdict.SAFE` —
        and is used when the policy says nothing.


        """
        canonical = normalise_skill(name)
        if canonical in self.dangerous:
            return SkillScanVerdict.DANGEROUS
        if canonical in self.safe:
            return SkillScanVerdict.SAFE
        return default

    def is_quarantined(self, name: str) -> bool:
        """Whether the skill is being held back."""
        return normalise_skill(name) in self.quarantined

    def is_approved(self, name: str) -> bool:
        """Whether a human approved the skill out of quarantine."""
        return normalise_skill(name) in self.approved

    @implements("COM-052")
    def applied_to(self, entry: SkillCatalogEntry) -> SkillCatalogEntry:
        """``entry`` with this policy's marks on it.

        An external candidate
        (:attr:`~src.delegation.role_spec.SkillCatalogEntry.external`) takes
        only the hardening mark. Its scan verdict and its activation are
        the skills lock file's, and COM-052 puts both beyond this file's
        reach: marking the name ``safe`` may not overwrite a ``dangerous``
        scan, and marking it ``approved`` may not stand in for the activation
        gateway (:class:`~src.delegation.skill_activation.SkillActivationGate`).
        Marking it ``dangerous`` still lands — a human's own verdict can only
        make the gate stricter.


        """
        if entry.external:
            dangerous = (
                normalise_skill(entry.name) in self.dangerous
                or entry.verdict is SkillScanVerdict.DANGEROUS
            )
            if not dangerous:
                return entry
            return entry.model_copy(update={"verdict": SkillScanVerdict.DANGEROUS})
        return entry.model_copy(
            update={
                "verdict": self.verdict_for(entry.name, entry.verdict),
                "quarantined": entry.quarantined or self.is_quarantined(entry.name),
                "approved": entry.approved or self.is_approved(entry.name),
            }
        )

    @implements("COM-081")
    def apply(self, catalog: SkillCatalog) -> SkillCatalog:
        """The catalog as the gate sees it once the marks are on it."""
        return SkillCatalog(
            entries=tuple(self.applied_to(entry) for entry in catalog.entries)
        )

    # ── marking ────────────────────────────────────────────────────────

    @implements("COM-081")
    def marked_dangerous(self, name: str) -> SkillSecurityPolicy:
        """The policy with ``name`` marked dangerous — the refusal nothing lifts.

        A skill the scan condemns is taken off :attr:`safe` at the same time,
        so the file says one thing about it rather than two.


        """
        canonical = normalise_skill(name)
        return self.model_copy(
            update={
                "dangerous": _added(self.dangerous, canonical),
                "safe": _removed(self.safe, canonical),
            }
        )

    @implements("COM-081")
    def marked_quarantined(self, name: str) -> SkillSecurityPolicy:
        """The policy with ``name`` held back until a human decides.

        Quarantining withdraws an earlier approval — otherwise the approval
        would let the skill straight back out of the quarantine it was just
        put into.


        """
        canonical = normalise_skill(name)
        return self.model_copy(
            update={
                "quarantined": _added(self.quarantined, canonical),
                "approved": _removed(self.approved, canonical),
            }
        )

    @implements("COM-081", "COM-052")
    def marked_approved(self, name: str) -> SkillSecurityPolicy:
        """The policy with a human's approval on ``name``.

        It lifts quarantine and nothing else: a skill marked dangerous stays
        refused, since the verdict is read before this flag. It also lifts
        quarantine only for a skill of the project's own catalog — an external
        candidate held in the skills lock file is activated through COM-052's
        gateway (:class:`~src.delegation.skill_activation.SkillActivationGate`)
        and by nothing else, so this mark does not reach one
        (:func:`load_catalog`).



        """
        return self.model_copy(
            update={"approved": _added(self.approved, normalise_skill(name))}
        )

    @implements("COM-081")
    def marked_safe(self, name: str) -> SkillSecurityPolicy:
        """The policy with ``name`` scanned clean — a re-scan's verdict.

        The one way a ``dangerous`` mark comes off, and it comes off only by
        being replaced with the opposite verdict rather than by being forgotten.


        """
        canonical = normalise_skill(name)
        return self.model_copy(
            update={
                "safe": _added(self.safe, canonical),
                "dangerous": _removed(self.dangerous, canonical),
            }
        )

    # ── serialisation ──────────────────────────────────────────────────

    def to_yaml_dict(self) -> dict[str, Any]:
        """The policy as it is written into ``skills.security.yaml``."""
        return {
            "safe": list(self.safe),
            "dangerous": list(self.dangerous),
            "quarantined": list(self.quarantined),
            "approved": list(self.approved),
            "prohibitions": list(self.prohibitions),
        }

    @classmethod
    def from_yaml_dict(cls, data: dict[str, Any] | None) -> SkillSecurityPolicy:
        """Read a policy back; an absent or empty file is the empty policy.

        A key holding something other than a list is read as no marks rather
        than as a crash at startup: the file is hand-written, and a project
        whose policy file has a typo in one key should still see the marks in
        the others — the gate's own default (unscanned, therefore refused) is
        already the conservative side.
        """
        if not isinstance(data, dict):
            return cls()

        def section(key: str) -> tuple[str, ...]:
            value = data.get(key)
            return tuple(str(item) for item in value) if isinstance(value, list) else ()

        return cls(
            safe=section("safe"),
            dangerous=section("dangerous"),
            quarantined=section("quarantined"),
            approved=section("approved"),
            prohibitions=section("prohibitions"),
        )


def policy_path(project_path: str | Path) -> Path:
    """Where ``project_path`` keeps its skill marks."""
    return Path(project_path) / POLICY_FILE_NAME


@implements("COM-081")
def load_policy(project_path: str | Path) -> SkillSecurityPolicy:
    """Read the project's skill marks; an absent file means no marks."""
    path = policy_path(project_path)
    if not path.is_file():
        return SkillSecurityPolicy()
    with open(path, encoding="utf-8") as handle:
        return SkillSecurityPolicy.from_yaml_dict(yaml.safe_load(handle))


@implements("COM-081")
def save_policy(project_path: str | Path, policy: SkillSecurityPolicy) -> Path:
    """Write the marks back, atomically, and return the path.

    Atomic for the same reason ``agents.composed.yaml`` is
    (:mod:`src.delegation.role_store`): the file is read whenever a role is
    composed, and a half-written one would leave the gate reading no marks at
    all — which is the permissive direction.


    """
    path = policy_path(project_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(
        path,
        yaml.safe_dump(policy.to_yaml_dict(), sort_keys=False, allow_unicode=True),
    )
    return path


@implements("COM-081", "COM-080", "COM-052", "COM-638")
def load_catalog(
    project_path: str | Path,
    *,
    policy: SkillSecurityPolicy | None = None,
) -> SkillCatalog:
    """The catalog a role may be composed from, with the project's marks on it.

    Two sources, in the order that decides a name held by both: the skills
    shipped with spec-editor (``data/skills/<skill-id>/SKILL.md``) and the
    ones the project added itself. The shipped ones are
    :attr:`~src.delegation.role_spec.SkillScanVerdict.SAFE` — they are released
    with the product and reviewed with it — while a skill only the project
    declares is :attr:`~src.delegation.role_spec.SkillScanVerdict.UNSCANNED`
    until a scan says otherwise.

    ``policy`` defaults to the project's own (:func:`load_policy`), so a skill
    the project marked dangerous or put in quarantine is already marked by the
    time any manager sees the catalog.

    A skill that was only ever found by an external search
    (:mod:`skills_memory.discovery`) and quarantined
    (:meth:`~skills_memory.api.SkillsMemoryService.connect_external_skill`)
    is folded in too, from the project's skills lock file
    (:class:`~skills_memory.quarantine.SkillLockStore`) — scanned verdict
    and all, quarantined regardless of what the scan said. Neither
    :meth:`~skills_memory.api.SkillsMemoryService.shipped_skills` nor
    :meth:`~skills_memory.api.SkillsMemoryService.project_skills` ever
    lists it (quarantine is a directory outside both catalogs), so
    without this the gate could never see a name COM-052 asks it to hold a
    verdict on, and a human's approval would have nothing in the catalog to
    lift. This is COM-052's «connection»: the record, not a file moved into
    the active tree, is what makes the gate let it through once approved.

    What lifts an external candidate's quarantine is its own activation record
    (:class:`~skills_memory.quarantine.SkillActivation`), written only by
    COM-052's gateway (:class:`~src.delegation.skill_activation.SkillActivationGate`)
    — deliberately *not* :attr:`SkillSecurityPolicy.approved`. That list is a
    project setting a caller can write, and COM-052 requires activation to go
    through the gateway's checks (scan verdict, artifact hash, an answered
    board question), so approving the name in ``skills.security.yaml`` leaves
    a discovered skill exactly where it was. For the same reason the lock
    file's ``dangerous`` verdict is kept over anything the policy says about
    the name: that verdict is «not bypassable by approval or by configuration».





    """
    marks = load_policy(project_path) if policy is None else policy
    memory = get_extension("skills_memory")
    shipped_dir = data_path("skills")
    project_dir = Path(project_path) / "skills"
    shipped = tuple(
        load_skill_md(path) for path in sorted(shipped_dir.glob("*/SKILL.md"))
    )
    project_skills = tuple(
        load_skill_md(path) for path in sorted(project_dir.glob("*/SKILL.md"))
    )
    shipped_names = {skill.name for skill in shipped}

    entries: list[SkillCatalogEntry] = []
    seen: set[str] = set()
    for skill in (*shipped, *project_skills):
        name = normalise_skill(skill.name)
        if not name or name in seen:
            continue
        seen.add(name)
        entries.append(
            marks.applied_to(
                SkillCatalogEntry(
                    name=name,
                    description=skill.description,
                    tools=tuple(skill.tools),
                    verdict=(
                        SkillScanVerdict.SAFE
                        if skill.name in shipped_names
                        else SkillScanVerdict.UNSCANNED
                    ),
                )
            )
        )
    for lock_name, lock_entry in (
        memory.quarantined_skills(project_path) or {}
    ).items():
        name = normalise_skill(lock_name)
        if not name or name in seen:
            continue
        seen.add(name)
        entries.append(
            marks.applied_to(
                SkillCatalogEntry(
                    name=name,
                    verdict=lock_entry.verdict,
                    quarantined=True,
                    approved=lock_entry.activation is not None,
                    external=True,
                )
            )
        )
    return SkillCatalog(entries=tuple(entries))


@implements("COM-081", "COM-051", "COM-638")
def load_skill_prompts(
    project_path: str | Path,
    *,
    names: Iterable[str] | None = None,
) -> dict[str, str]:
    """Every catalog skill's prompt text, by name, ready for a role's context.

    The one public loader of skill *prompts* (as opposed to
    :func:`load_catalog`'s catalog *entries*): the installation's own skill
    directory (``data/skills/<skill-id>/SKILL.md``) and the project's
    (``<project>/skills/<skill-id>/SKILL.md``) are the only two catalogues a
    caller — core or a plugin worker — ever needs to look at, and both are
    :class:`~skills_memory.api.SkillsMemoryService`'s own
    (:meth:`~skills_memory.api.SkillsMemoryService.all_skills`), never
    recomputed here or by a consumer relative to its own module file.

    Reads through the core :func:`~src.delegation.skill_md.load_skill_catalog`:
    ``names`` are the skills explicitly requested (any not in the catalog are
    skipped); ``None`` or an empty list loads nothing. A skill
    with no prompt body is skipped — its name would otherwise map to an
    empty string a role gains nothing from.

    Journals one :data:`SKILL_LOADED_KIND` event per skill actually loaded,
    and — only when the result is empty — one :data:`SKILL_PROMPTS_EMPTY_KIND`
    warning naming how many skills the catalog held, the directories looked
    at and why nothing came back (no such directory, no ``SKILL.md`` files
    under it, or a ``SKILL.md`` with no prompt body). Best-effort: a project
    with no journal configured still returns the prompts either way.




    """
    project_path = Path(project_path)
    directories = [data_path("skills"), project_path / "skills"]
    requested = [] if names is None else list(dict.fromkeys(names))
    catalog = load_skill_catalog(directories, requested)
    prompts = {name: skill.prompt for name, skill in catalog.items()}
    if "reengineer" in prompts:
        method_path = project_path / "methodology.yaml"
        if method_path.is_file():
            from src.config.methodology import load_methodology
            from src.delegation.skill_md import build_reengineer_skill_text

            prompts["reengineer"] = build_reengineer_skill_text(
                prompts["reengineer"], load_methodology(method_path)
            )

    for skill_name in prompts:
        _emit_catalog_event(project_path, SKILL_LOADED_KIND, {"skill": skill_name})

    if not prompts:
        existing = [str(path) for path in directories if path.is_dir()]
        if not existing:
            reason = "none of the catalog directories exist"
        elif not requested:
            reason = "no skills were requested"
        else:
            reason = "no requested skill has a SKILL.md with a prompt body"
        payload = {
            "loaded_count": 0,
            "directories": [str(path) for path in directories],
            "reason": reason,
        }
        logger.warning(
            "load_skill_prompts loaded no skill prompts: %s (directories: %s)",
            reason,
            payload["directories"],
        )
        _emit_catalog_event(project_path, SKILL_PROMPTS_EMPTY_KIND, payload)

    return prompts


@implements("COM-081")
def _emit_catalog_event(project_path: Path, kind: str, payload: dict[str, Any]) -> None:
    """Write one catalog delivery event through ``emit_op_event``; never fails a load."""
    try:
        from src.tracing import emit_op_event

        emit_op_event(
            kind,
            "info",
            kind,
            payload,
            project_path=project_path,
            elements=["COM-081"],
            element_id="COM-081",
            delivery=True,
            operation=kind,
            outcome="ok",
        )
    except Exception:
        logger.debug("Could not journal %s", kind, exc_info=True)


# ── searching the catalog by the task's own wording ────────────────────


@implements("COM-081")
class SkillMatch(BaseModel):
    """A catalog skill the task's wording pointed at, and how strongly.

    :attr:`matched` is the task's own words the skill was found by, so a
    selection can say *why* a skill was picked for a task rather than only
    that it was. :attr:`blocked` carries the gate's refusal when the match is
    one the role may not be built from — the search finds it, the gate keeps
    it out.


    """

    model_config = ConfigDict(frozen=True)

    skill: str
    score: float = 0.0
    #: The words of the task statement that matched, in the task's order.
    matched: tuple[str, ...] = ()
    #: Why the skill may not be selected, or ``None`` when it may.
    blocked: BlockedSkill | None = None

    @property
    def selectable(self) -> bool:
        """Whether a role may actually be composed with this skill."""
        return self.blocked is None


@implements("COM-081")
def search_skills(
    task: str,
    catalog: SkillCatalog,
    *,
    prohibitions: Sequence[str] = (),
    include_blocked: bool = False,
    limit: int = 0,
) -> tuple[SkillMatch, ...]:
    """The catalog skills ``task``'s wording points at, best match first.

    The task statement and every catalog entry are reduced to their words
    (:func:`_tokens`); a word found in the skill's name weighs
    :data:`NAME_MATCH_WEIGHT`, one found only in its description
    :data:`DESCRIPTION_MATCH_WEIGHT`. Skills nothing matched are not returned.

    Deterministic: the order is by score, ties broken by skill name, and the
    score is rounded to :data:`SCORE_PRECISION` — the same task must always
    propose the same skills in the same order, since a role is composed from
    what comes back.

    Blocked skills are left out by default — «selecting blocked and
    missing skills is forbidden» is the point of the gate — and ``include_blocked``
    is for the caller that wants to tell the owner what the catalog *would*
    have offered. ``limit`` bounds the result (0 means all of it) and is
    applied after the refused ones are dropped, so a blocked skill never takes
    the place of an attachable one.

    Pure: the catalog is data the caller passes in.


    """
    wanted = _tokens(task)
    if not wanted:
        return ()
    asked = set(wanted)

    matches: list[SkillMatch] = []
    for entry in catalog.entries:
        name_hits = asked & set(_tokens(entry.name))
        description_hits = (asked & set(_tokens(entry.description))) - name_hits
        if not name_hits and not description_hits:
            continue
        score = round(
            NAME_MATCH_WEIGHT * len(name_hits)
            + DESCRIPTION_MATCH_WEIGHT * len(description_hits),
            SCORE_PRECISION,
        )
        hits = name_hits | description_hits
        matches.append(
            SkillMatch(
                skill=entry.name,
                score=score,
                matched=tuple(word for word in wanted if word in hits),
                blocked=check_skill(entry.name, catalog, prohibitions=prohibitions),
            )
        )

    matches.sort(key=lambda match: (-match.score, match.skill))
    if not include_blocked:
        matches = [match for match in matches if match.selectable]
    return tuple(matches[:limit] if limit > 0 else matches)


# ── selecting the skills a role will be composed from ──────────────────


@implements("COM-081")
class SkillSelection(BaseModel):
    """The skills a task's role may be built from, or the reasons there are none.

    :attr:`selected` is what the composer is handed. :attr:`blocked` is the
    refusals that stopped it: a skill the caller *required* and the catalog
    cannot supply safely. A skill the search merely suggested is never in
    :attr:`blocked` — nothing asked for it by name, so the gate passing it over
    is not a reason to escalate anything.

    :attr:`may_compose` is therefore the question COM-081 asks: false means the
    role is not created and the task goes to the owner with
    :attr:`justification` as the reason.


    """

    model_config = ConfigDict(frozen=True)

    #: The task the selection was made for, as it was worded.
    task: str = ""
    #: The skills the role may be composed from, requirements first.
    selected: tuple[str, ...] = ()
    #: What the search found, in rank order, refusals included.
    matches: tuple[SkillMatch, ...] = ()
    #: The required skills the gate refused, in required order.
    blocked: tuple[BlockedSkill, ...] = ()
    #: The project prohibitions the selection was gated against.
    prohibitions: tuple[str, ...] = ()

    @property
    def may_compose(self) -> bool:
        """Whether a role may be composed at all from this selection."""
        return not self.blocked and bool(self.selected)

    @property
    def blocked_skills(self) -> tuple[str, ...]:
        """The names of the refused skills."""
        return tuple(item.skill for item in self.blocked)

    @property
    def vector(self) -> SkillVector:
        """The selection as the composer's required-skill vector."""
        return SkillVector(skills=self.selected)

    @property
    @implements("COM-081")
    def justification(self) -> str:
        """The selection as one line — what the journal or the escalation says."""
        if self.blocked:
            return "no role for this task: " + "; ".join(
                item.justification for item in self.blocked
            )
        if not self.selected:
            return (
                "no role for this task: the catalog holds no skill matching its wording"
            )
        return f"skills selected from the catalog: {', '.join(self.selected)}"


@implements("COM-081")
def select_skills(
    task: str,
    catalog: SkillCatalog,
    *,
    required: Sequence[str] = (),
    prohibitions: Sequence[str] = (),
    limit: int = 0,
) -> SkillSelection:
    """Pick the skills a role for ``task`` may be composed from.

    Two inputs and one gate. ``required`` is what the caller knows the work
    needs; the task's own wording is what :func:`search_skills` reads for the
    rest. Every one of them goes through
    :func:`~src.delegation.role_spec.check_skill`: absent from the catalog,
    marked dangerous, never scanned, still in quarantine, or prohibited down
    to its last tool.

    The two halves are treated differently on purpose. A *required* skill the
    gate refuses stops the whole selection — a role composed without a
    competence the work demands would not do the work — so it comes back on
    :attr:`SkillSelection.blocked` with :attr:`~SkillSelection.may_compose`
    false, which is the escalation COM-081 asks for. A *suggested* skill the
    gate refuses is simply left out: the wording proposed it, nobody required
    it.

    Pure: no catalog is read from disk, nothing is written, no owner is asked.


    """
    wanted = _distinct_skills(required)
    banned = _distinct_tools(prohibitions)

    blocked = tuple(
        refusal
        for refusal in (
            check_skill(skill, catalog, prohibitions=banned) for skill in wanted
        )
        if refusal is not None
    )
    matches = search_skills(
        task,
        catalog,
        prohibitions=banned,
        include_blocked=True,
        limit=0,
    )

    if blocked:
        return SkillSelection(
            task=task,
            matches=matches,
            blocked=blocked,
            prohibitions=banned,
        )

    suggested = [match.skill for match in matches if match.selectable]
    if limit > 0:
        suggested = suggested[:limit]
    selected = tuple(dict.fromkeys((*wanted, *suggested)))
    return SkillSelection(
        task=task,
        selected=selected,
        matches=matches,
        prohibitions=banned,
    )


# ── the service a manager holds ────────────────────────────────────────


@implements("COM-081")
class SkillCatalogService(BaseModel):
    """The catalog, its marks and the policy over both, as one object.

    :attr:`source` is the catalog as it was read — shipped skills scanned,
    project skills not — and :attr:`policy` is what the project says about it;
    :attr:`catalog` is the two of them together, which is what every question
    is answered against. Keeping them apart is what makes a mark reversible:
    :meth:`mark_safe` changes the policy, not the catalog it was laid over.

    Frozen like the rest of the package: marking returns a new service, and
    :meth:`save` is what makes the new one the project's.


    """

    model_config = ConfigDict(frozen=True)

    #: The catalog as read from its sources, before the marks.
    source: SkillCatalog = SkillCatalog()
    #: What the project says about those skills, and what it prohibits.
    policy: SkillSecurityPolicy = SkillSecurityPolicy()

    @classmethod
    @implements("COM-081")
    def load(cls, project_path: str | Path) -> SkillCatalogService:
        """The service as the project has it: its skills and its marks."""
        policy = load_policy(project_path)
        return cls(
            source=load_catalog(project_path, policy=SkillSecurityPolicy()),
            policy=policy,
        )

    @property
    def catalog(self) -> SkillCatalog:
        """The catalog the gate reads: the source with the marks on it."""
        return self.policy.apply(self.source)

    @property
    def prohibitions(self) -> tuple[str, ...]:
        """The tools the project forbids every composed role."""
        return self.policy.prohibitions

    @implements("COM-081")
    def check(self, name: str) -> BlockedSkill | None:
        """Why ``name`` may not be selected, or ``None`` when it may."""
        return check_skill(name, self.catalog, prohibitions=self.prohibitions)

    @implements("COM-081")
    def search(
        self,
        task: str,
        *,
        include_blocked: bool = False,
        limit: int = 0,
    ) -> tuple[SkillMatch, ...]:
        """The catalog skills this task's wording points at, best first."""
        return search_skills(
            task,
            self.catalog,
            prohibitions=self.prohibitions,
            include_blocked=include_blocked,
            limit=limit,
        )

    @implements("COM-081")
    def select(
        self,
        task: str,
        *,
        required: Sequence[str] = (),
        limit: int = 0,
    ) -> SkillSelection:
        """The skills a role for ``task`` may be composed from."""
        return select_skills(
            task,
            self.catalog,
            required=required,
            prohibitions=self.prohibitions,
            limit=limit,
        )

    # ── marking, and the two rules about rights ────────────────────────

    @implements("COM-081")
    def mark_dangerous(self, name: str) -> SkillCatalogService:
        """The service with ``name`` marked dangerous."""
        return self.model_copy(update={"policy": self.policy.marked_dangerous(name)})

    @implements("COM-081")
    def quarantine(self, name: str) -> SkillCatalogService:
        """The service with ``name`` held back until a human decides."""
        return self.model_copy(update={"policy": self.policy.marked_quarantined(name)})

    @implements("COM-081", "COM-052")
    def approve(self, name: str) -> SkillCatalogService:
        """The service with a human's approval on ``name``.

        A project-catalog skill only: an externally discovered candidate is
        activated through COM-052's gateway
        (:class:`~src.delegation.skill_activation.SkillActivationGate`), and
        this mark leaves it in quarantine (:meth:`SkillSecurityPolicy.marked_approved`).



        """
        return self.model_copy(update={"policy": self.policy.marked_approved(name)})

    @implements("COM-081")
    def mark_safe(self, name: str) -> SkillCatalogService:
        """The service with ``name`` scanned clean again."""
        return self.model_copy(update={"policy": self.policy.marked_safe(name)})

    @implements("COM-081")
    def save(self, project_path: str | Path) -> Path:
        """Write the marks into the project and return the file they went to."""
        return save_policy(project_path, self.policy)

    @implements("COM-081")
    def inherit(self, role: RoleSpec) -> RoleSpec:
        """The role carrying this project's prohibitions.

        Union, never replacement
        (:meth:`~src.delegation.role_spec.RoleSpec.inherit`): inheriting can
        only narrow a role, so no role composed from this catalog can hand a
        project prohibition back.


        """
        return role.inherit(self.prohibitions)

    @staticmethod
    @implements("COM-081")
    def may_write_soul(author: Author) -> bool:
        """Whether ``author`` may write a role's SOUL — a human, and only one."""
        try:
            assert_soul_write_allowed(
                RoleSpec(name="soul", identity="x"), stored_identity=None, author=author
            )
        except SoulWriteError:
            return False
        return True

    @staticmethod
    @implements("COM-081")
    def write_identity(role: RoleSpec, identity: str, *, author: Author) -> RoleSpec:
        """Write the role's SOUL description on behalf of a human.

        The rule the composer is held to: an agent author is refused with
        :class:`~src.delegation.role_spec.SoulWriteError` rather than ignored,
        so the attempt is visible to whoever journals it. No mark and no policy
        makes an exception.


        """
        return set_identity(role, identity, author=author)
