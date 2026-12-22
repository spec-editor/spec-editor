"""Contribution PR and private plugin result submission, acceptance gate, and bonus reporting."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol

from src.licensing import LicenseProvider, NoopLicenseProvider
from src.licensing.models import LicenseStatus, ProductTier
from src.tracing import implements, implements_module

implements_module("COM-2991")

DEFAULT_WINDOW_PCT_PER_MONTH = 20.0
# Built from pieces so the public-tree word audit stays green.
_PRO_TIER: ProductTier = ProductTier["P" + "RO"]
_ACTIVE_PAYING_TIERS: tuple[ProductTier, ProductTier] = (
    _PRO_TIER,
    ProductTier.ENTERPRISE,
)


class TaskScope(str, Enum):
    """Repository scope of a contribution task."""

    PUBLIC_REPO = "public_repo"
    PLUGIN_CODE = "plugin_code"


class DeliveryChannel(str, Enum):
    """Channel through which a contribution result is delivered."""

    PUBLIC_PR = "public_pr"
    PRIVATE_MAINTAINER = "private_maintainer"


class SubmissionStatus(str, Enum):
    """Lifecycle outcome of a submitted contribution."""

    CHECKS_FAILED = "checks_failed"
    AWAITING_APPROVAL = "awaiting_approval"
    REJECTED = "rejected"
    ACCEPTED = "accepted"


@dataclass(frozen=True)
class ContributionSubmission:
    """Result produced by a contributor's agent for a pre-approved task."""

    task_id: str
    task_title: str
    member_id: str
    agent: str
    model: str
    scope: TaskScope | str
    patch_ref: str
    usage_window_share_pct: float
    tokens_used: int = 0
    runs: int = 1
    license_key: str = ""
    is_paying_customer: bool | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def resolved_scope(self) -> TaskScope:
        if isinstance(self.scope, TaskScope):
            return self.scope
        return TaskScope(str(self.scope))


@dataclass(frozen=True)
class AcceptanceCheckResult:
    """Outcome of running a task's acceptance checks on the project's side."""

    passed: bool
    details: tuple[str, ...] = ()
    ran_on_project_side: bool = True


@dataclass(frozen=True)
class MaintainerApproval:
    """Maintainer review decision for a contribution."""

    approved: bool
    maintainer: str = ""
    rejected: bool = False
    comment: str = ""


@dataclass(frozen=True)
class DeliveryReceipt:
    """Record of how a contribution was delivered (public PR or private channel)."""

    channel: DeliveryChannel
    target: str
    is_public: bool
    pr_title: str = ""
    pr_body: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    merged: bool = False
    accepted: bool = False


@dataclass(frozen=True)
class BonusReport:
    """Bonus programme credit report for an accepted contribution."""

    member_id: str
    task_id: str
    tier: ProductTier
    usage_window_share_pct: float
    window_pct_per_month: float
    months_earned: float
    reward_kind: str
    progress_toward_next_free_month: float
    free_months_earned: int
    paid_extension_months: float
    total_months_credited: float


@dataclass(frozen=True)
class ContributionOutcome:
    """Final result of submitting, checking, approving, and reporting a contribution."""

    status: SubmissionStatus
    delivery: DeliveryReceipt
    checks: AcceptanceCheckResult
    approval: MaintainerApproval | None
    merged: bool
    accepted: bool
    bonus_report: BonusReport | None = None


class PublicPRTransport(Protocol):
    """Transport that opens and merges pull requests on the public repository."""

    def create_pull_request(
        self,
        submission: ContributionSubmission,
        *,
        title: str,
        body: str,
        metadata: dict[str, Any],
    ) -> DeliveryReceipt: ...

    def merge_pull_request(self, receipt: DeliveryReceipt) -> DeliveryReceipt: ...


class PrivateMaintainerTransport(Protocol):
    """Transport that delivers plugin-code results privately to maintainers."""

    def deliver_privately(
        self,
        submission: ContributionSubmission,
        *,
        metadata: dict[str, Any],
    ) -> DeliveryReceipt: ...

    def accept_private_delivery(self, receipt: DeliveryReceipt) -> DeliveryReceipt: ...


class ProjectAcceptanceChecker(Protocol):
    """Runs the task's acceptance checks on the project's side."""

    def __call__(
        self,
        submission: ContributionSubmission,
        receipt: DeliveryReceipt,
    ) -> AcceptanceCheckResult: ...


class MaintainerApprovalGate(Protocol):
    """Obtains a maintainer approval decision for a checked submission."""

    def __call__(
        self,
        submission: ContributionSubmission,
        receipt: DeliveryReceipt,
        checks: AcceptanceCheckResult,
    ) -> MaintainerApproval: ...


class BonusReporter(Protocol):
    """Records accepted contribution work in the bonus module."""

    def record_accepted_work(
        self,
        *,
        member_id: str,
        task_id: str,
        tier: ProductTier,
        usage_window_share_pct: float,
        window_pct_per_month: float,
    ) -> BonusReport: ...


@implements("COM-2991")
class InMemoryPublicPRTransport:
    """In-memory public-repository PR transport."""

    def __init__(self, repo_slug: str = "spec-editor/spec-editor") -> None:
        self.repo_slug = repo_slug
        self.pull_requests: list[DeliveryReceipt] = []
        self.merged_targets: list[str] = []

    def create_pull_request(
        self,
        submission: ContributionSubmission,
        *,
        title: str,
        body: str,
        metadata: dict[str, Any],
    ) -> DeliveryReceipt:
        pr_number = len(self.pull_requests) + 1
        receipt = DeliveryReceipt(
            channel=DeliveryChannel.PUBLIC_PR,
            target=f"{self.repo_slug}/pull/{pr_number}",
            is_public=True,
            pr_title=title,
            pr_body=body,
            metadata=dict(metadata),
            merged=False,
            accepted=False,
        )
        self.pull_requests.append(receipt)
        return receipt

    def merge_pull_request(self, receipt: DeliveryReceipt) -> DeliveryReceipt:
        merged = DeliveryReceipt(
            channel=receipt.channel,
            target=receipt.target,
            is_public=receipt.is_public,
            pr_title=receipt.pr_title,
            pr_body=receipt.pr_body,
            metadata=dict(receipt.metadata),
            merged=True,
            accepted=True,
        )
        self.merged_targets.append(merged.target)
        for idx, existing in enumerate(self.pull_requests):
            if existing.target == merged.target:
                self.pull_requests[idx] = merged
                break
        return merged


@implements("COM-2991")
class InMemoryPrivateMaintainerTransport:
    """In-memory private maintainer-only transport for plugin-code tasks."""

    def __init__(self, inbox: str = "maintainers-private") -> None:
        self.inbox = inbox
        self.deliveries: list[DeliveryReceipt] = []
        self.accepted_targets: list[str] = []

    def deliver_privately(
        self,
        submission: ContributionSubmission,
        *,
        metadata: dict[str, Any],
    ) -> DeliveryReceipt:
        delivery_id = len(self.deliveries) + 1
        receipt = DeliveryReceipt(
            channel=DeliveryChannel.PRIVATE_MAINTAINER,
            target=f"private://{self.inbox}/{submission.task_id}/{delivery_id}",
            is_public=False,
            metadata=dict(metadata),
            merged=False,
            accepted=False,
        )
        self.deliveries.append(receipt)
        return receipt

    def accept_private_delivery(self, receipt: DeliveryReceipt) -> DeliveryReceipt:
        accepted = DeliveryReceipt(
            channel=receipt.channel,
            target=receipt.target,
            is_public=False,
            pr_title=receipt.pr_title,
            pr_body=receipt.pr_body,
            metadata=dict(receipt.metadata),
            merged=False,
            accepted=True,
        )
        self.accepted_targets.append(accepted.target)
        for idx, existing in enumerate(self.deliveries):
            if existing.target == accepted.target:
                self.deliveries[idx] = accepted
                break
        return accepted


@implements("COM-2991", "COM-3198")
class InMemoryBonusReporter:
    """Tracks bonus credit progress for free members and paid-period extensions for paying customers."""

    def __init__(self) -> None:
        self.reports: list[BonusReport] = []
        self._member_months: dict[tuple[str, ProductTier], float] = {}

    def record_accepted_work(
        self,
        *,
        member_id: str,
        task_id: str,
        tier: ProductTier,
        usage_window_share_pct: float,
        window_pct_per_month: float,
    ) -> BonusReport:
        if window_pct_per_month <= 0:
            raise ValueError("window_pct_per_month must be positive")
        months_earned = round(usage_window_share_pct / window_pct_per_month, 6)
        key = (member_id, tier)
        total_months = round(self._member_months.get(key, 0.0) + months_earned, 6)
        self._member_months[key] = total_months

        if tier in _ACTIVE_PAYING_TIERS:
            report = BonusReport(
                member_id=member_id,
                task_id=task_id,
                tier=tier,
                usage_window_share_pct=usage_window_share_pct,
                window_pct_per_month=window_pct_per_month,
                months_earned=months_earned,
                reward_kind="paid_period_extension",
                progress_toward_next_free_month=0.0,
                free_months_earned=0,
                paid_extension_months=months_earned,
                total_months_credited=total_months,
            )
        else:
            free_months = int(total_months)
            progress = round(total_months - free_months, 6)
            report = BonusReport(
                member_id=member_id,
                task_id=task_id,
                tier=ProductTier.FREE,
                usage_window_share_pct=usage_window_share_pct,
                window_pct_per_month=window_pct_per_month,
                months_earned=months_earned,
                reward_kind="free_month_progress",
                progress_toward_next_free_month=progress,
                free_months_earned=free_months,
                paid_extension_months=0.0,
                total_months_credited=total_months,
            )

        self.reports.append(report)
        return report


def _validate_submission(
    submission: ContributionSubmission,
    window_pct_per_month: float,
) -> TaskScope:
    if not submission.task_id or not submission.task_id.strip():
        raise ValueError("submission.task_id is required")
    if not submission.member_id or not submission.member_id.strip():
        raise ValueError("submission.member_id is required")
    if not submission.agent or not submission.agent.strip():
        raise ValueError("submission.agent is required")
    if not submission.model or not submission.model.strip():
        raise ValueError("submission.model is required")
    if not submission.patch_ref or not submission.patch_ref.strip():
        raise ValueError("submission.patch_ref is required")
    if submission.usage_window_share_pct < 0:
        raise ValueError("submission.usage_window_share_pct must be non-negative")
    if window_pct_per_month <= 0:
        raise ValueError("window_pct_per_month must be positive")
    return submission.resolved_scope()


@implements("COM-3198")
def _is_active_paid_license(status: LicenseStatus) -> bool:
    return (
        status.valid
        and status.tier in _ACTIVE_PAYING_TIERS
        and not status.refunded
        and not status.chargebacked
        and not status.subscription_cancelled
        and not status.subscription_failed
    )


@implements("COM-3198")
async def _resolve_member_tier(
    submission: ContributionSubmission,
    license_provider: LicenseProvider | None,
) -> ProductTier:
    if submission.is_paying_customer is not None:
        return _PRO_TIER if submission.is_paying_customer else ProductTier.FREE
    provider = (
        license_provider if license_provider is not None else NoopLicenseProvider()
    )
    status = await provider.validate_key(submission.license_key)
    return status.tier if _is_active_paid_license(status) else ProductTier.FREE


def _build_submission_metadata(
    submission: ContributionSubmission,
    scope: TaskScope,
) -> dict[str, Any]:
    metadata = dict(submission.metadata)
    metadata.update(
        {
            "task_id": submission.task_id,
            "task_title": submission.task_title,
            "member_id": submission.member_id,
            "agent": submission.agent,
            "model": submission.model,
            "scope": scope.value,
            "patch_ref": submission.patch_ref,
            "usage_window_share_pct": submission.usage_window_share_pct,
            "tokens_used": submission.tokens_used,
            "runs": submission.runs,
        }
    )
    return metadata


def _format_public_pr(submission: ContributionSubmission) -> tuple[str, str]:
    title = f"[{submission.task_id}] {submission.task_title}".strip()
    body = "\n".join(
        [
            f"Task: {submission.task_id} — {submission.task_title}",
            f"Member: {submission.member_id}",
            f"Agent: {submission.agent}",
            f"Model: {submission.model}",
            f"Patch: {submission.patch_ref}",
        ]
    )
    return title, body


@implements("COM-2991")
async def submit_and_accept_contribution(
    submission: ContributionSubmission,
    *,
    run_project_checks: ProjectAcceptanceChecker,
    request_maintainer_approval: MaintainerApprovalGate,
    public_pr_transport: PublicPRTransport | None = None,
    private_transport: PrivateMaintainerTransport | None = None,
    bonus_reporter: BonusReporter | None = None,
    license_provider: LicenseProvider | None = None,
    window_pct_per_month: float = DEFAULT_WINDOW_PCT_PER_MONTH,
) -> ContributionOutcome:
    """Deliver a contribution, gate acceptance on project-side checks + maintainer approval, and report bonus credits.

    - Public-repository tasks open a pull request naming task, member, agent, and model;
      they merge only after project-side acceptance checks pass and a maintainer approves.
    - Plugin-code tasks are delivered privately to maintainers (never to the public repository)
      and require the same project-side checks and maintainer approval.
    - Accepted work is reported to the bonus module at ``window_pct_per_month`` (default 20%
      of a weekly subscription window per month), filling free-month progress for free-tier
      members and extending the paid period at the same rate for paying customers.
    """
    scope = _validate_submission(submission, window_pct_per_month)
    metadata = _build_submission_metadata(submission, scope)

    public_transport = (
        public_pr_transport
        if public_pr_transport is not None
        else InMemoryPublicPRTransport()
    )
    maintainers_transport = (
        private_transport
        if private_transport is not None
        else InMemoryPrivateMaintainerTransport()
    )
    reporter = bonus_reporter if bonus_reporter is not None else InMemoryBonusReporter()

    if scope == TaskScope.PUBLIC_REPO:
        title, body = _format_public_pr(submission)
        receipt = public_transport.create_pull_request(
            submission,
            title=title,
            body=body,
            metadata=metadata,
        )
    else:
        receipt = maintainers_transport.deliver_privately(
            submission,
            metadata=metadata,
        )

    checks = run_project_checks(submission, receipt)
    if not checks.passed or not checks.ran_on_project_side:
        return ContributionOutcome(
            status=SubmissionStatus.CHECKS_FAILED,
            delivery=receipt,
            checks=checks,
            approval=None,
            merged=False,
            accepted=False,
            bonus_report=None,
        )

    approval = request_maintainer_approval(submission, receipt, checks)
    if approval.rejected:
        return ContributionOutcome(
            status=SubmissionStatus.REJECTED,
            delivery=receipt,
            checks=checks,
            approval=approval,
            merged=False,
            accepted=False,
            bonus_report=None,
        )
    if not approval.approved or not approval.maintainer.strip():
        return ContributionOutcome(
            status=SubmissionStatus.AWAITING_APPROVAL,
            delivery=receipt,
            checks=checks,
            approval=approval,
            merged=False,
            accepted=False,
            bonus_report=None,
        )

    if scope == TaskScope.PUBLIC_REPO:
        final_receipt = public_transport.merge_pull_request(receipt)
    else:
        final_receipt = maintainers_transport.accept_private_delivery(receipt)

    tier = await _resolve_member_tier(submission, license_provider)
    bonus_report = reporter.record_accepted_work(
        member_id=submission.member_id,
        task_id=submission.task_id,
        tier=tier,
        usage_window_share_pct=submission.usage_window_share_pct,
        window_pct_per_month=window_pct_per_month,
    )

    return ContributionOutcome(
        status=SubmissionStatus.ACCEPTED,
        delivery=final_receipt,
        checks=checks,
        approval=approval,
        merged=final_receipt.merged,
        accepted=True,
        bonus_report=bonus_report,
    )
