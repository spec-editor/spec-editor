"""Read-only requirements module library catalog search and project-fit scoring."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.agents.evidence.ignored_paths import is_ignored
from src.agents.org_governance_dsl import (
    OrgGovernanceConfig,
    load_org_governance,
    verify_guardrail_precedence,
)
from src.code_index import semantic_search
from src.config._data_path import data_path
from src.config.methodology import OSS_DEFAULT_METHODOLOGY, load_methodology
from src.config.requirements_module import (
    RequirementsModule,
    RequirementsModuleElement,
    RequirementsModuleReferenceCode,
    load_requirements_module,
    validate_requirements_module,
)
from src.config.spec_pack import (
    PACK_MANIFEST_FILENAME,
    SpecPackBundle,
    validate_spec_pack,
)
from src.delegation.skill_md import Skill, load_skill_catalog
from src.storage.filesystem import shared_storage
from src.tracing import implements, implements_module

if TYPE_CHECKING:
    from src.config.methodology import Methodology

implements_module("WID-168", "COM-3217")

_WORD_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "into",
        "is",
        "it",
        "module",
        "modules",
        "of",
        "on",
        "or",
        "requirement",
        "requirements",
        "system",
        "that",
        "the",
        "to",
        "with",
    }
)

_EXT_TO_LANGUAGE: dict[str, str] = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".rs": "rust",
    ".go": "go",
    ".java": "java",
}

_LANGUAGE_ALIASES: dict[str, str] = {
    "py": "python",
    "python3": "python",
    "ts": "typescript",
    "tsx": "typescript",
    "js": "javascript",
    "jsx": "javascript",
    "node": "javascript",
    "nodejs": "javascript",
    "rs": "rust",
    "golang": "go",
}

_MANIFEST_NAMES = (
    "module.yaml",
    "requirements_module.yaml",
    "module.yml",
    "module.json",
)


def _normalize_language(raw: str) -> str:
    cleaned = str(raw or "").strip().lower()
    if not cleaned:
        return ""
    return _LANGUAGE_ALIASES.get(cleaned, cleaned)


DEFAULT_SPEC_PACKS_DIR = data_path("spec_packs")
INITIAL_SPEC_PACK_IDS: tuple[str, ...] = ()


def _spec_pack_roots(packs_dir: str | Path | None = None) -> list[Path]:
    if packs_dir is not None:
        return [Path(packs_dir)]
    roots = [DEFAULT_SPEC_PACKS_DIR]
    if os.environ.get("SPEC_EDITOR_PROFILE", "").strip() == "oss":
        return roots
    env_plugins = os.environ.get("SPEC_EDITOR_PLUGINS_PATH")
    if env_plugins is not None:
        plugins_dirs = [Path(env_plugins)] if env_plugins else []
    else:
        repo_root = Path(__file__).resolve().parents[2]
        plugins_dirs = [repo_root / "plugins"]
    for plugins_dir in plugins_dirs:
        if plugins_dir.is_dir():
            for pdir in sorted(plugins_dir.iterdir()):
                candidate = pdir / "spec_packs"
                if candidate.is_dir():
                    roots.append(candidate)
    return roots


@implements("COM-3217", "MOD-005", read_only=True)
def load_initial_spec_packs(
    packs_dir: str | Path | None = None,
) -> list[SpecPackBundle]:
    """Load and validate installed Spec-Packs from ``pack.yaml`` manifests."""
    loaded: list[SpecPackBundle] = []
    seen_ids: set[str] = set()

    for root in _spec_pack_roots(packs_dir):
        if not root.is_dir():
            continue
        for pack_dir in sorted(root.iterdir()):
            if not pack_dir.is_dir() or not (pack_dir / "pack.yaml").is_file():
                continue
            pack_id = pack_dir.name
            if pack_id in seen_ids:
                continue
            seen_ids.add(pack_id)
            bundle = validate_spec_pack(pack_dir)
            if bundle.manifest.name != pack_id:
                raise ValueError(
                    f"Spec-Pack '{pack_id}' manifest name '{bundle.manifest.name}' does not match directory"
                )

            overlay_methodology = load_methodology(bundle.methodology_overlay_path)
            mod_validation = validate_requirements_module(
                bundle.catalog_module,
                overlay_methodology,
                package_dir=bundle.catalog_subgraph_path.parent,
            )
            if not mod_validation.valid:
                raise ValueError(
                    f"Spec-Pack '{pack_id}' catalog_subgraph is incompatible with its methodology_overlay: "
                    + "; ".join(mod_validation.errors)
                )

            skills: dict[str, Skill] = load_skill_catalog(
                [pack_dir / "skills"], [bundle.skill_id]
            )
            if bundle.skill_id not in skills:
                raise ValueError(
                    f"Spec-Pack '{pack_id}' is missing loadable SKILL.md for '{bundle.skill_id}'"
                )

            governance: OrgGovernanceConfig = load_org_governance(
                bundle.governance_gate_path.read_text(encoding="utf-8")
            )
            verify_guardrail_precedence(governance)

            loaded.append(
                bundle.model_copy(
                    update={
                        "skill": skills[bundle.skill_id],
                        "governance_config": governance,
                    }
                )
            )

    return loaded


@implements("WID-168", "COM-3217", read_only=True)
def default_requirements_modules() -> list[RequirementsModule]:
    """Return built-in reference entries for the requirements module library catalog."""
    base_modules = [
        RequirementsModule(
            id="owner-feedback-widget",
            name="Owner Feedback Drawer Widget",
            version="1.0.0",
            methodology=OSS_DEFAULT_METHODOLOGY,
            methodology_modification=1,
            description=(
                "In-app user feedback widget (@spec-editor/sdk-web) with screenshot "
                "capture, public Requests, Voting, Boosting, and cloud inbox sync."
            ),
            author="spec-editor",
            price_usd=15.0,
            rating=4.9,
            tags=["feedback", "widget", "ui", "screenshot", "qa"],
            elements=[
                RequirementsModuleElement(
                    id="WID-FB-001",
                    aspect="user_interface",
                    element_type="widget",
                    title="Floating Feedback Capture Drawer",
                    content=(
                        "Renders an expandable feedback drawer powered by "
                        "https://publish.spec-editor.com/sdk/spec-editor-sdk.js "
                        "(packages/sdk-web) supporting Feedback with screenshot, "
                        "Requests list, Voting, and Boosting."
                    ),
                    tags=["ui", "feedback"],
                ),
                RequirementsModuleElement(
                    id="COM-FB-001",
                    aspect="modules",
                    element_type="component",
                    title="Feedback Submission Collector",
                    content=(
                        "Validates and stores submitted UI feedback items with "
                        "page route, element selector, and browser metadata."
                    ),
                ),
                RequirementsModuleElement(
                    id="ENT-FB-001",
                    aspect="data_entities",
                    element_type="entity",
                    title="FeedbackSubmission",
                    content="Persisted user feedback record with screenshot digest and note.",
                ),
                RequirementsModuleElement(
                    id="REQ-FB-001",
                    aspect="non_functional",
                    element_type="requirement",
                    title="Non-blocking widget bundle load",
                    content="Feedback drawer initialization completes within 100 ms.",
                ),
            ],
            reference_code=[
                RequirementsModuleReferenceCode(
                    path="ui/FeedbackDrawer.tsx",
                    language="typescript",
                    description="React feedback capture drawer component.",
                    content=(
                        "export function renderFeedbackDrawer(targetSelector: string, note: string) {\n"
                        "  return { targetSelector, note, capturedAt: Date.now() };\n"
                        "}\n"
                    ),
                ),
                RequirementsModuleReferenceCode(
                    path="src/feedback_collector.py",
                    language="python",
                    description="Backend feedback ingestion handler.",
                    content=(
                        "def collect_user_feedback(route: str, selector: str, message: str) -> dict:\n"
                        "    return {'route': route, 'selector': selector, 'message': message.strip()}\n"
                    ),
                ),
            ],
        ),
        RequirementsModule(
            id="subscription-billing-invoicing",
            name="Subscription Billing and Invoicing",
            version="1.2.0",
            methodology=OSS_DEFAULT_METHODOLOGY,
            methodology_modification=1,
            description=(
                "Recurring subscription checkout, credit card payment charges, "
                "taxable invoice generation, and payment webhook reconciliation."
            ),
            author="fintech-labs",
            price_usd=35.0,
            rating=4.7,
            tags=["billing", "payments", "invoices", "subscriptions", "checkout"],
            elements=[
                RequirementsModuleElement(
                    id="COM-BIL-001",
                    aspect="modules",
                    element_type="component",
                    title="Recurring Charge Processor",
                    content=(
                        "Executes idempotent subscription charges, handles card "
                        "declines, and reconciles payment gateway webhooks."
                    ),
                ),
                RequirementsModuleElement(
                    id="ENT-BIL-001",
                    aspect="data_entities",
                    element_type="entity",
                    title="SubscriptionInvoice",
                    content="Line-item invoice record with subtotal, tax, and payment state.",
                ),
                RequirementsModuleElement(
                    id="REQ-BIL-001",
                    aspect="non_functional",
                    element_type="requirement",
                    title="Idempotent payment webhook handling",
                    content="Duplicate payment gateway webhooks never double-charge an invoice.",
                ),
            ],
            reference_code=[
                RequirementsModuleReferenceCode(
                    path="src/billing_service.py",
                    language="python",
                    description="Subscription charge and invoice calculator.",
                    content=(
                        "def charge_subscription_invoice(customer_id: str, amount_cents: int, currency: str) -> dict:\n"
                        "    return {'customer_id': customer_id, 'amount_cents': amount_cents, 'currency': currency}\n"
                    ),
                ),
            ],
        ),
        RequirementsModule(
            id="oauth-rbac-access",
            name="OAuth2 SSO and Role-Based Access Control",
            version="1.1.0",
            methodology=OSS_DEFAULT_METHODOLOGY,
            methodology_modification=1,
            description=(
                "Single sign-on authentication with OAuth2/OIDC providers, JWT bearer "
                "session verification, and fine-grained role permission checks."
            ),
            author="security-guild",
            price_usd=25.0,
            rating=4.8,
            tags=["authentication", "oauth2", "sso", "rbac", "jwt", "security"],
            elements=[
                RequirementsModuleElement(
                    id="COM-AUTH-001",
                    aspect="modules",
                    element_type="component",
                    title="JWT Bearer Session Verifier",
                    content="Validates signed OIDC tokens and resolves active role grants.",
                ),
                RequirementsModuleElement(
                    id="DSC-AUTH-001",
                    aspect="user_scenarios",
                    element_type="detailed_scenario",
                    title="Single sign-on login and permission check",
                    content="User authenticates via OAuth2 callback and receives scoped session.",
                ),
                RequirementsModuleElement(
                    id="REQ-AUTH-001",
                    aspect="non_functional",
                    element_type="requirement",
                    title="Strict token signature and expiry enforcement",
                    content="Expired or unsigned bearer tokens are rejected with HTTP 401.",
                ),
            ],
            reference_code=[
                RequirementsModuleReferenceCode(
                    path="src/rbac_guard.py",
                    language="python",
                    description="JWT verification and role permission check.",
                    content=(
                        "def verify_role_permission(claims: dict, required_scope: str) -> bool:\n"
                        "    scopes = set(claims.get('scopes') or ())\n"
                        "    return required_scope in scopes\n"
                    ),
                ),
            ],
        ),
        RequirementsModule(
            id="audit-trail-ledger",
            name="Immutable Compliance Audit Ledger",
            version="2.0.0",
            methodology=OSS_DEFAULT_METHODOLOGY,
            methodology_modification=2,
            description=(
                "Tamper-evident hash-chained audit event log for administrative "
                "actions, data exports, and regulatory compliance reviews."
            ),
            author="governance-team",
            price_usd=20.0,
            rating=4.5,
            tags=["audit", "compliance", "ledger", "governance", "logging"],
            elements=[
                RequirementsModuleElement(
                    id="COM-AUD-001",
                    aspect="modules",
                    element_type="component",
                    title="Hash-Chained Audit Recorder",
                    content="Appends signed audit entries linked to the prior entry digest.",
                ),
                RequirementsModuleElement(
                    id="ENT-AUD-001",
                    aspect="data_entities",
                    element_type="entity",
                    title="AuditLedgerEntry",
                    content="Immutable audit record with actor, action, resource, and chain hash.",
                ),
            ],
            reference_code=[
                RequirementsModuleReferenceCode(
                    path="src/audit_ledger.py",
                    language="python",
                    description="Hash-chained audit record writer.",
                    content=(
                        "def append_audit_record(actor: str, action: str, prev_hash: str) -> dict:\n"
                        "    return {'actor': actor, 'action': action, 'prev_hash': prev_hash}\n"
                    ),
                ),
            ],
        ),
    ]
    seen_ids = {m.id for m in base_modules}
    for pack in load_initial_spec_packs():
        mod = pack.catalog_module
        if mod.id not in seen_ids:
            base_modules.append(mod)
            seen_ids.add(mod.id)
    return base_modules


def _load_manifest_file(manifest_path: Path) -> RequirementsModule | None:
    """Load one YAML or JSON module manifest into a ``RequirementsModule``."""
    try:
        if manifest_path.suffix.lower() == ".json":
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return None
            if (
                "version" in raw
                and raw["version"] is not None
                and not isinstance(raw["version"], str)
            ):
                raw = {**raw, "version": str(raw["version"])}
            module = RequirementsModule.model_validate(raw)
            pkg_dir = manifest_path.parent
            for ref in module.reference_code:
                if ref.content is None:
                    ref_file = pkg_dir / ref.path
                    if not ref_file.is_file():
                        return None
                    ref.content = ref_file.read_text(encoding="utf-8")
            return module
        return load_requirements_module(manifest_path)
    except Exception:
        return None


@implements("WID-168", "COM-3217", read_only=True)
def discover_requirements_modules(directory: str | Path) -> list[RequirementsModule]:
    """Discover valid ``RequirementsModule`` and Spec-Pack packages inside ``directory``."""
    root = Path(directory)
    if not root.is_dir():
        return []
    resolved_root = root.resolve()
    candidates: list[Path] = []
    seen_files: set[Path] = set()
    spec_pack_dirs: list[Path] = []

    def _add_candidate(path: Path) -> None:
        try:
            real = path.resolve()
        except OSError:
            return
        if not real.is_relative_to(resolved_root) or not real.is_file():
            return
        if real not in seen_files:
            seen_files.add(real)
            candidates.append(real)

    if (resolved_root / PACK_MANIFEST_FILENAME).is_file():
        spec_pack_dirs.append(resolved_root)
    else:
        for name in _MANIFEST_NAMES:
            _add_candidate(resolved_root / name)

        for child in sorted(resolved_root.iterdir()):
            if child.is_file() and child.suffix.lower() in {".yaml", ".yml", ".json"}:
                _add_candidate(child)
            elif child.is_dir() and not child.name.startswith("."):
                if (child / PACK_MANIFEST_FILENAME).is_file():
                    spec_pack_dirs.append(child)
                    continue
                for name in _MANIFEST_NAMES:
                    _add_candidate(child / name)
                for sub in sorted(child.iterdir()):
                    if sub.is_dir() and not sub.name.startswith("."):
                        for name in _MANIFEST_NAMES:
                            _add_candidate(sub / name)

    discovered: list[RequirementsModule] = []
    seen_keys: set[tuple[str, str]] = set()

    for pack_dir in spec_pack_dirs:
        try:
            bundle = validate_spec_pack(pack_dir)
        except Exception:
            continue
        pack_mod = bundle.catalog_module
        key = (pack_mod.id, pack_mod.version)
        if key not in seen_keys:
            seen_keys.add(key)
            discovered.append(pack_mod)

    for manifest in candidates:
        mod = _load_manifest_file(manifest)
        if mod is None:
            continue
        key = (mod.id, mod.version)
        if key not in seen_keys:
            seen_keys.add(key)
            discovered.append(mod)
    return discovered


@implements("WID-168", "COM-3217", read_only=True)
def load_module_library_catalog(
    *,
    modules: Sequence[RequirementsModule | Mapping[str, Any]] | None = None,
    catalog_dir: str | Path | None = None,
    project_path: str | Path | None = None,
    include_builtin: bool | None = None,
) -> list[RequirementsModule]:
    """Assemble ``RequirementsModule`` entries from arguments, disk, and built-in catalog."""
    collected: list[RequirementsModule] = []
    seen_keys: set[tuple[str, str]] = set()

    def _append(item: RequirementsModule) -> None:
        key = (item.id, item.version)
        if key not in seen_keys:
            seen_keys.add(key)
            collected.append(item)

    if modules is not None:
        for raw in modules:
            mod = (
                raw
                if isinstance(raw, RequirementsModule)
                else RequirementsModule.model_validate(raw)
            )
            _append(mod)
        if include_builtin is True:
            for mod in default_requirements_modules():
                _append(mod)
        return collected

    if catalog_dir is not None:
        for mod in discover_requirements_modules(catalog_dir):
            _append(mod)
        if include_builtin is True:
            for mod in default_requirements_modules():
                _append(mod)
        return collected

    if project_path is not None:
        proj = Path(project_path)
        for rel in ("modules", ".spec-editor/module_library"):
            candidate_dir = proj / rel
            if candidate_dir.is_dir():
                for mod in discover_requirements_modules(candidate_dir):
                    _append(mod)

    if include_builtin is not False:
        for mod in default_requirements_modules():
            _append(mod)

    return collected


def _inspect_open_project(
    project_path: str | Path | None,
    storage: Any,
    target_methodology: Methodology | None,
) -> tuple[Methodology | None, set[str], set[str], set[str]]:
    """Collect read-only methodology, active aspects, code languages, and included modules."""
    root = Path(project_path).resolve() if project_path is not None else None
    methodology = target_methodology
    if methodology is None and root is not None:
        method_file = root / "methodology.yaml"
        if method_file.is_file():
            try:
                methodology = load_methodology(method_file)
            except Exception:
                methodology = None

    store = storage
    if store is None and root is not None and (root / "methodology.yaml").is_file():
        try:
            store = shared_storage(root)
        except Exception:
            store = None

    active_aspects: set[str] = set()
    included_modules: set[str] = set()
    if store is not None and hasattr(store, "list_all"):
        try:
            for summary in store.list_all():
                if str(getattr(summary, "status", "")) == "deprecated":
                    continue
                aspect = str(getattr(summary, "aspect", "") or "").strip()
                if aspect and aspect != "sources":
                    active_aspects.add(aspect)
                if aspect == "sources" and hasattr(store, "read_element"):
                    tags = getattr(summary, "tags", None) or []
                    if "requirements-module" in tags:
                        try:
                            full_el = store.read_element(summary.id)
                            attrs = getattr(full_el, "attributes", None) or {}
                            rm = attrs.get("requirements_module")
                            if isinstance(rm, dict) and rm.get("module_id"):
                                included_modules.add(str(rm["module_id"]))
                        except Exception:
                            pass
        except Exception:
            pass

    languages: set[str] = set()
    if root is not None and root.is_dir():
        try:
            from src.config.layered_settings import read_project_settings

            local_data = read_project_settings(root) or {}
            if isinstance(local_data, dict):
                code_cfg = local_data.get("code")
                if isinstance(code_cfg, dict):
                    for key in ("language", "stack"):
                        val = _normalize_language(str(code_cfg.get(key) or ""))
                        if val:
                            languages.add(val)
                    for key in ("languages", "file_types"):
                        items = code_cfg.get(key)
                        if isinstance(items, list):
                            for item in items:
                                s = str(item or "").strip().lower()
                                if s.startswith(".") and s in _EXT_TO_LANGUAGE:
                                    languages.add(_EXT_TO_LANGUAGE[s])
                                elif s:
                                    languages.add(_normalize_language(s))
        except Exception:
            pass

        scanned_files = 0
        for dirpath, dirnames, filenames in os.walk(root):
            rel_dir = Path(dirpath).relative_to(root)
            if len(rel_dir.parts) > 3:
                dirnames[:] = []
                continue
            dirnames[:] = sorted(
                d
                for d in dirnames
                if not d.startswith(".")
                and d not in {"aspects", "journal", "source", "logs"}
                and not is_ignored(rel_dir / d)
            )
            for fname in filenames:
                lang = _EXT_TO_LANGUAGE.get(Path(fname).suffix.lower())
                if lang:
                    languages.add(lang)
                scanned_files += 1
                if scanned_files >= 300:
                    break
            if scanned_files >= 300:
                break

    return methodology, active_aspects, languages, included_modules


def _evaluate_element_schema(
    module: RequirementsModule,
    target_methodology: Methodology,
) -> tuple[int, list[str]]:
    """Return ``(valid_element_count, schema_errors)`` against ``target_methodology``."""
    aspect_map = {aspect.name: aspect for aspect in target_methodology.aspects}
    rel_map: dict[str, list[str]] = {}
    for aspect in target_methodology.aspects:
        for rel in aspect.relationship_types:
            allowed = rel_map.setdefault(rel.name, [])
            for src_aspect in rel.source_aspects:
                if src_aspect not in allowed:
                    allowed.append(src_aspect)

    valid_elements = 0
    errors: list[str] = []
    for elem in module.elements:
        elem_ok = True
        aspect_def = aspect_map.get(elem.aspect)
        if aspect_def is None:
            elem_ok = False
            errors.append(
                f"Element '{elem.id}' references unknown aspect '{elem.aspect}'"
            )
        else:
            known_types = {et.name for et in aspect_def.element_types}
            if elem.element_type not in known_types:
                elem_ok = False
                errors.append(
                    f"Element '{elem.id}' references unknown element_type "
                    f"'{elem.element_type}' in aspect '{elem.aspect}'"
                )
            for rel_name in elem.relationships:
                if rel_name not in rel_map:
                    elem_ok = False
                    errors.append(
                        f"Element '{elem.id}' uses unknown relationship '{rel_name}'"
                    )
                elif rel_map[rel_name] and elem.aspect not in rel_map[rel_name]:
                    elem_ok = False
                    errors.append(
                        f"Element '{elem.id}' in aspect '{elem.aspect}' cannot "
                        f"originate relationship '{rel_name}'"
                    )
        if elem_ok:
            valid_elements += 1
    return valid_elements, errors


@implements("WID-168", read_only=True)
def score_module_project_fit(
    module: RequirementsModule,
    target_methodology: Methodology | None,
    *,
    project_aspects: Collection[str] | None = None,
    project_languages: Collection[str] | None = None,
    included_module_ids: Collection[str] | None = None,
) -> dict[str, Any]:
    """Compute deterministic project-fit score and compatibility details for ``module``."""
    included = module.id in set(included_module_ids or ())
    if target_methodology is None:
        return {
            "score": 0.5,
            "percent": 50,
            "level": "unknown",
            "label": "Unknown fit (50%)",
            "compatible": False,
            "included": included,
            "methodology_match": False,
            "modification_match": False,
            "schema_valid": False,
            "schema_coverage": 0.0,
            "aspect_overlap": 0.0,
            "stack_overlap": 0.0,
            "reasons": ["Target project methodology is not loaded"],
            "validation_errors": [],
        }

    validation = validate_requirements_module(module, target_methodology)
    validation_errors = [
        err
        for err in validation.errors
        if "has no inline content and no package directory was provided" not in err
    ]

    methodology_match = module.methodology == target_methodology.name
    modification_match = (
        module.methodology_modification == target_methodology.modification
    )
    valid_elem_count, element_errors = _evaluate_element_schema(
        module, target_methodology
    )
    total_elems = len(module.elements)
    schema_coverage = valid_elem_count / total_elems if total_elems else 0.0
    schema_valid = valid_elem_count == total_elems and not element_errors

    module_aspects = {el.aspect for el in module.elements}
    target_aspects = {aspect.name for aspect in target_methodology.aspects}
    active_proj_aspects = set(project_aspects or ())
    if active_proj_aspects:
        aspect_overlap = (
            len(module_aspects & active_proj_aspects) / len(module_aspects)
            if module_aspects
            else 1.0
        )
    else:
        aspect_overlap = (
            len(module_aspects & target_aspects) / len(module_aspects)
            if module_aspects
            else 1.0
        )

    module_langs = {
        _normalize_language(ref.language)
        for ref in module.reference_code
        if _normalize_language(ref.language)
    }
    proj_langs = {
        _normalize_language(lang)
        for lang in (project_languages or ())
        if _normalize_language(lang)
    }
    if module_langs and proj_langs:
        stack_overlap = len(module_langs & proj_langs) / len(module_langs)
    else:
        stack_overlap = 1.0

    alignment = 0.5 * aspect_overlap + 0.5 * stack_overlap
    compatible = methodology_match and modification_match and schema_valid

    reasons: list[str] = []
    if compatible:
        fit_score = 0.90 + 0.10 * alignment
        level = "high"
        reasons.append(
            f"Matches methodology '{target_methodology.name}' "
            f"(modification {target_methodology.modification})"
        )
    elif not methodology_match:
        if schema_coverage == 0.0:
            fit_score = 0.0
        else:
            fit_score = min(0.25, 0.20 * schema_coverage + 0.05 * alignment)
        level = "incompatible"
        reasons.append(
            f"Requires methodology '{module.methodology}' "
            f"(open project uses '{target_methodology.name}')"
        )
    else:
        mod_bonus = 0.15 if modification_match else 0.0
        fit_score = min(
            0.75, 0.40 + mod_bonus + 0.15 * schema_coverage + 0.05 * alignment
        )
        level = "partial"
        if not modification_match:
            reasons.append(
                f"Targets '{module.methodology}' modification "
                f"{module.methodology_modification} "
                f"(open project uses modification {target_methodology.modification})"
            )
        if not schema_valid:
            reasons.append(
                f"{valid_elem_count}/{total_elems} module elements match open project schema"
            )

    if module_langs and proj_langs:
        matched_langs = sorted(module_langs & proj_langs)
        if matched_langs:
            reasons.append(
                f"Reference code matches project stack ({', '.join(matched_langs)})"
            )
        else:
            reasons.append(
                f"Reference code uses {', '.join(sorted(module_langs))} "
                f"(project uses {', '.join(sorted(proj_langs))})"
            )
    if included:
        reasons.append("Already included in open project")

    rounded_score = round(max(0.0, min(1.0, fit_score)), 4)
    percent = int(round(rounded_score * 100))
    if level == "high":
        label = f"Compatible ({percent}%)"
    elif level == "partial":
        label = f"Partial fit ({percent}%)"
    else:
        label = f"Incompatible ({percent}%)"

    return {
        "score": rounded_score,
        "percent": percent,
        "level": level,
        "label": label,
        "compatible": compatible,
        "included": included,
        "methodology_match": methodology_match,
        "modification_match": modification_match,
        "schema_valid": schema_valid,
        "schema_coverage": round(schema_coverage, 4),
        "aspect_overlap": round(aspect_overlap, 4),
        "stack_overlap": round(stack_overlap, 4),
        "reasons": reasons,
        "validation_errors": validation_errors,
    }


def _module_semantic_chunks(module: RequirementsModule) -> list[str]:
    """Build text and reference-code chunks representing ``module`` for semantic search."""
    tag_text = ", ".join(module.tags)
    overview = " ".join(
        part
        for part in (
            module.name,
            module.description,
            f"Tags: {tag_text}" if tag_text else "",
        )
        if part
    )
    chunks: list[str] = [overview]

    for elem in module.elements:
        elem_tags = ", ".join(elem.tags)
        elem_text = " ".join(
            part
            for part in (
                elem.title,
                elem.content,
                f"{elem.aspect} {elem.element_type}",
                elem_tags,
            )
            if part
        )
        chunks.append(elem_text)

    for ref in module.reference_code:
        code_body = (ref.content or "").strip()
        extracted = (
            semantic_search.extract_code_chunks(ref.path, code_body)
            if code_body
            else []
        )
        if extracted:
            for item in extracted:
                prefix = f"{ref.path} {item['symbol']}: {ref.description}".strip(": ")
                chunks.append(f"{prefix}\n{item['text']}")
        else:
            ref_summary = " ".join(
                part
                for part in (ref.path, ref.language, ref.description, code_body)
                if part
            )
            if ref_summary:
                chunks.append(ref_summary)

    return chunks


def _tokenize_query(text: str) -> set[str]:
    tokens = {w for w in _WORD_RE.findall(text.lower()) if len(w) > 1}
    filtered = tokens - _STOPWORDS
    return filtered if filtered else tokens


def _lexical_similarity(module: RequirementsModule, query: str) -> float:
    """Compute normalized token and phrase overlap in ``[0.0, 1.0]``."""
    q_clean = query.strip().lower()
    if not q_clean:
        return 0.0
    q_tokens = _tokenize_query(q_clean)
    if not q_tokens:
        return 0.0

    haystack_parts = [
        module.id,
        module.name,
        module.description,
        module.author,
        *module.tags,
        *(f"{el.title} {el.content} {' '.join(el.tags)}" for el in module.elements),
        *(
            f"{ref.path} {ref.description} {ref.content or ''}"
            for ref in module.reference_code
        ),
    ]
    haystack = " ".join(haystack_parts).lower()
    doc_tokens = _tokenize_query(haystack)
    overlap = len(q_tokens & doc_tokens) / len(q_tokens)
    phrase_hit = 0.25 if len(q_clean) >= 3 and q_clean in haystack else 0.0
    return round(min(1.0, overlap * 0.85 + phrase_hit), 4)


@implements("WID-168", "COM-3217", read_only=True)
def search_module_library(
    project_path: str | Path | None = None,
    query: str = "",
    *,
    modules: Sequence[RequirementsModule | Mapping[str, Any]] | None = None,
    catalog_dir: str | Path | None = None,
    target_methodology: Methodology | None = None,
    storage: Any = None,
    top_k: int = 20,
    min_score: float = 0.15,
    compatible_only: bool = False,
    include_builtin: bool | None = None,
) -> dict[str, Any]:
    """Search ``RequirementsModule`` catalog entries with semantic ranking and project-fit scoring."""
    catalog_modules = load_module_library_catalog(
        modules=modules,
        catalog_dir=catalog_dir,
        project_path=project_path,
        include_builtin=include_builtin,
    )
    methodology, project_aspects, project_languages, included_modules = (
        _inspect_open_project(project_path, storage, target_methodology)
    )

    cleaned_query = str(query or "").strip()
    limit = min(max(1, int(top_k or 20)), 100)
    threshold = float(min_score)

    semantic_status = "idle"
    semantic_message = ""
    per_module_sem_scores: list[float] = [0.0] * len(catalog_modules)

    if cleaned_query and catalog_modules:
        flat_chunks: list[str] = []
        spans: list[tuple[int, int]] = []
        for mod in catalog_modules:
            mod_chunks = _module_semantic_chunks(mod)
            start = len(flat_chunks)
            flat_chunks.extend(mod_chunks)
            spans.append((start, len(flat_chunks)))

        sem_answer = semantic_search.rank_texts_semantically(flat_chunks, cleaned_query)
        semantic_status = str(sem_answer.get("status") or "error")
        semantic_message = str(
            sem_answer.get("message") or sem_answer.get("error") or ""
        )
        if semantic_status == "ok":
            raw_scores = sem_answer.get("scores") or []
            per_module_sem_scores = [
                max((float(raw_scores[idx]) for idx in range(start, end)), default=0.0)
                for start, end in spans
            ]

    entries: list[dict[str, Any]] = []
    for mod, sem_score in zip(catalog_modules, per_module_sem_scores, strict=True):
        fit = score_module_project_fit(
            mod,
            methodology,
            project_aspects=project_aspects,
            project_languages=project_languages,
            included_module_ids=included_modules,
        )
        if compatible_only and not fit["compatible"]:
            continue

        lex_score = _lexical_similarity(mod, cleaned_query) if cleaned_query else 0.0
        if not cleaned_query:
            search_score = 1.0
            relevance_score = fit["score"]
        else:
            if semantic_status == "ok":
                search_score = min(1.0, max(0.0, sem_score) + 0.10 * lex_score)
            else:
                search_score = lex_score
            if search_score < threshold:
                continue
            relevance_score = round(search_score * (0.80 + 0.20 * fit["score"]), 4)

        module_langs = sorted(
            {
                _normalize_language(ref.language)
                for ref in mod.reference_code
                if _normalize_language(ref.language)
            }
        )
        entries.append(
            {
                "id": mod.id,
                "name": mod.name,
                "version": mod.version,
                "description": mod.description,
                "methodology": mod.methodology,
                "methodology_modification": mod.methodology_modification,
                "author": mod.author,
                "price_usd": round(float(mod.price_usd), 2),
                "rating": round(float(mod.rating), 2),
                "tags": list(mod.tags),
                "element_count": len(mod.elements),
                "aspects": sorted({el.aspect for el in mod.elements}),
                "languages": module_langs,
                "semantic_score": round(float(sem_score), 4),
                "lexical_score": lex_score,
                "search_score": round(float(search_score), 4),
                "relevance_score": round(float(relevance_score), 4),
                "fit_score": fit["score"],
                "fit": fit,
            }
        )

    if cleaned_query:
        entries.sort(
            key=lambda item: (
                -item["relevance_score"],
                -item["fit_score"],
                -item["rating"],
                item["id"],
            )
        )
    else:
        entries.sort(
            key=lambda item: (
                -item["fit_score"],
                -item["rating"],
                item["id"],
            )
        )

    sliced = entries[:limit]
    response: dict[str, Any] = {
        "status": "ok",
        "query": cleaned_query,
        "semantic_status": semantic_status,
        "project": {
            "methodology": methodology.name if methodology is not None else None,
            "methodology_modification": (
                methodology.modification if methodology is not None else None
            ),
            "active_aspects": sorted(project_aspects),
            "languages": sorted(project_languages),
        },
        "total_catalog": len(catalog_modules),
        "count": len(sliced),
        "modules": sliced,
    }
    if semantic_message:
        response["semantic_message"] = semantic_message
    return response


@implements("WID-168", read_only=True)
def search_module_library_schema() -> dict[str, Any]:
    """Return MCP tool schema for ``search_module_library``."""
    return {
        "name": "search_module_library",
        "description": (
            "[Spec] Read-only requirements module library catalog search with "
            "semantic ranking and project-fit scoring over RequirementsModule "
            "entries. Returns each module's methodology, modification number, "
            "author, price, rating, semantic score, and fit with the open project."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": (
                        "Path to spec-editor project (directory with methodology.yaml)"
                    ),
                },
                "query": {
                    "type": "string",
                    "description": (
                        "Natural-language semantic search query (omit or empty to "
                        "list catalog modules ordered by project fit)."
                    ),
                },
                "catalog_dir": {
                    "type": "string",
                    "description": (
                        "Optional directory containing requirements module packages."
                    ),
                },
                "top_k": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Maximum number of catalog entries to return (default: 20).",
                },
                "compatible_only": {
                    "type": "boolean",
                    "description": (
                        "When true, return only modules compatible with the open "
                        "project's methodology and modification (default: false)."
                    ),
                },
            },
            "required": ["project_path"],
        },
    }


@implements("WID-168", read_only=True)
def search_module_library_tool(
    project_path: str,
    query: str = "",
    catalog_dir: str = "",
    top_k: int = 20,
    compatible_only: bool = False,
    *,
    storage: Any = None,
    methodology: Any = None,
    **_extra: Any,
) -> dict[str, Any]:
    """Read-only MCP tool handler for ``search_module_library``."""
    target = getattr(methodology, "methodology", methodology)
    resolved_catalog: Path | None = None
    if catalog_dir:
        cand = Path(catalog_dir)
        resolved_catalog = cand if cand.is_absolute() else (Path(project_path) / cand)
    return search_module_library(
        project_path,
        query=query,
        catalog_dir=resolved_catalog,
        target_methodology=target if hasattr(target, "aspects") else None,
        storage=storage,
        top_k=top_k,
        compatible_only=bool(compatible_only),
    )
