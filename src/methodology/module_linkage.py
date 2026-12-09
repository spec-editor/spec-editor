"""REQ-015: a link to the Modules aspect is required only where the
methodology prescribes one.

A requirement type the methodology has no way to plan or hand over without a
module is a requirement type the delivery side has to guess about
(SRC-BUG-042). But applying that blindly to every requirement-carrying aspect
made the gate unexecutable (SRC-BUG-175): the methodology does not declare a
module parent or a mandatory cross-aspect link for most of them, so no
document could ever satisfy it. The rule this module states is therefore
narrower, and reads the methodology instead of assuming every aspect needs it:

* only an element type whose methodology declares a Modules-aspect parent
  type (``module``/``component``) is governed by this gate
  (:func:`requires_module_link`);
* a document with one governed requirement that has no link to the Modules
  aspect is rejected **whole** — the caller runs this gate before its first
  write, so the project is left exactly as it was rather than half-applied;
* the error names the offending requirement and the two ways out: link it to a
  module or component that already exists, or add the module/component to the
  decomposition in the same document and link the requirement to that.

The second way out is why :func:`is_module_link` decides membership on the
target's *aspect* as well as its id shape: a module created by the very
document under validation has no id yet, only its ``requirement_changes``
entry, and pointing at it is a valid link.

Deterministic and pure: the verdict is a function of the document (plus the
links the edited requirements already carry), so the same document is always
rejected or accepted the same way, with the same message.

This module also owns the single definition of a *countable* link to the
Modules aspect (:func:`is_module_link`, :func:`module_links`) so that the
REQ-015 gate below and the ``estimate.modules`` check (ENT-006/FIE-024,
:mod:`src.methodology.estimate`) can never disagree on what counts (COM-512)
— both call the same functions instead of each deciding membership on its
own.


"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

from src.tracing import implements, implements_module

implements_module("REQ-015")


#: Shape of a Modules-aspect identifier (FIE-024). The single definition both
#: REQ-015 and the ``estimate.modules`` check judge a link's target against.
MODULE_ID_RE = re.compile(r"^(?:MOD|COM)-\S+$")

#: Name of the aspect ``estimate.modules`` and the REQ-015 gate point at.
MODULES_ASPECT = "modules"


class RequirementLinkage(NamedTuple):
    """One requirement of an AnalysisDoc and the Modules-aspect elements it
    links to, as the caller resolved them.

    ``label`` is how the requirement is named back to the analyst when the gate
    rejects it — an id for an edit, a title for a create; ``modules`` are the
    links found on the change and on the element it edits (see
    :func:`is_module_link`), empty when there are none.
    """

    label: str
    modules: tuple[str, ...]


@implements("REQ-015")
def requires_module_link(
    methodology: Any, aspect: str, element_type: str | None = None
) -> bool:
    """Whether the methodology prescribes a Modules-aspect link for
    ``element_type`` of ``aspect`` (or for any of its element types, when
    ``element_type`` is not given) — the only case REQ-015 governs.

    Reads the methodology itself rather than assuming every
    requirement-carrying aspect needs it. Two ways to be governed, both
    declared by the methodology and neither inferred:

    * a declared ``parent`` naming a type of the Modules aspect — only
      possible within the Modules aspect itself (``component`` -> ``module``),
      since a declared ``parent`` must name a type of the same aspect
      (:meth:`Methodology._validate_declared_parents`);
    * a relationship type of ``aspect`` whose target includes the Modules
      aspect and is marked ``required: true``.

    Nothing else is a prescription this rule reads as mandatory
    (SRC-BUG-175: applying it to every requirement-carrying aspect made the
    gate unexecutable, because the methodology declared neither for them).


    """
    from src.config.methodology import get_aspect

    aspect_def = get_aspect(methodology, aspect)
    if aspect_def is None:
        return False

    if aspect == MODULES_ASPECT:
        module_type_names = {et.name for et in aspect_def.element_types}
        element_types = (
            [et for et in aspect_def.element_types if et.name == element_type]
            if element_type
            else aspect_def.element_types
        )
        if any(
            et.has_declared_parent() and et.parent in module_type_names
            for et in element_types
        ):
            return True

    return any(
        rel.required and MODULES_ASPECT in rel.target_aspects
        for rel in aspect_def.relationship_types
    )


def is_module_link(target: str | None, aspect: str | None = None) -> bool:
    """Whether one ``parent``/relationship target of a change binds the
    requirement to the Modules aspect.

    Two ways to be one, because a document may point at a module that does not
    exist yet: ``aspect`` is the Modules aspect — which is how a module or
    component created by this same document counts, its id still unassigned —
    or the target is an id of that aspect's own shape
    (:data:`~src.methodology.estimate.MODULE_ID_RE`).
    """
    if aspect is not None and aspect == MODULES_ASPECT:
        return True
    return bool(target and MODULE_ID_RE.match(str(target).strip()))


def _link_target(entry: Any) -> str:
    """The target id of one relationship entry, however it is carried: a
    :class:`~src.models.element.RelationshipEntry`, the mapping it dumps to, or
    a bare id.
    """
    if isinstance(entry, Mapping):
        return str(entry.get("target") or "").strip()
    return str(getattr(entry, "target", entry) or "").strip()


@implements("FIE-024", "COM-512")
def module_links(
    relationships: Mapping[str, Any] | None,
    parent: str | None = None,
) -> tuple[str, ...]:
    """The requirement's actual links to the Modules aspect — exactly what
    ``estimate.modules`` has to list, and the same set the REQ-015 gate
    counts (COM-512): any declared relationship to a Modules-aspect element,
    independent of its role (including ``applies_to``), plus the element's
    ``parent`` when it is a module or component.

    A parent inside the requirement's own aspect (a section, a parent
    requirement) is not a link to the Modules aspect and is left out, which
    is why membership is decided on the id shape (:data:`MODULE_ID_RE`)
    rather than on the role alone.

    Pure: it reads the change being applied and nothing else, so the set it
    returns is the same every time for the same element.



    """
    found = [
        _link_target(entry)
        for entries in (relationships or {}).values()
        for entry in entries or ()
    ]
    if parent:
        found.append(str(parent).strip())
    return tuple(dict.fromkeys(i for i in found if is_module_link(i)))


@implements("REQ-015")
def module_linkage_errors(requirements: Iterable[RequirementLinkage]) -> list[str]:
    """One error per requirement with no Modules-aspect link — the whole
    document is rejected when the list is non-empty.


    """
    return [
        f"{req.label}: the requirement has no relation to an element of the "
        f"Modules aspect — either link it to an existing MOD-*/COM-*, or add "
        f"the module/component to the Modules decomposition in this same "
        f"AnalysisDoc and link the requirement to it"
        for req in requirements
        if not req.modules
    ]
