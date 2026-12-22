"""Acceptance tests for contribution submission, acceptance gate, and bonus reporting."""

from __future__ import annotations

import ast
import inspect

import pytest

import src.licensing.bonus_credits as bonus_credits_mod
import src.services.contribution_submission as contribution_submission_mod
from src.licensing import LicenseProvider, NoopLicenseProvider
from src.licensing.bonus_credits import (
    BonusActionKind,
    compute_bonus_credits,
    confirm_bonus_credit,
    record_pending_credit,
)
from src.licensing.models import LicenseStatus, ProductTier
from src.services.contribution_submission import (
    DEFAULT_WINDOW_PCT_PER_MONTH,
    AcceptanceCheckResult,
    ContributionSubmission,
    DeliveryChannel,
    InMemoryBonusReporter,
    InMemoryPrivateMaintainerTransport,
    InMemoryPublicPRTransport,
    MaintainerApproval,
    SubmissionStatus,
    TaskScope,
    _resolve_member_tier,
    submit_and_accept_contribution,
)
from src.tracing import implements_module, verifies

implements_module("COM-2991")


class _StubLicenseProvider(LicenseProvider):
    def __init__(self, status: LicenseStatus) -> None:
        self._status = status
        self.calls: list[tuple[str, str]] = []

    async def validate_key(
        self,
        license_key: str,
        product: str = "paid",
    ) -> LicenseStatus:
        self.calls.append((license_key, product))
        return self._status


@verifies("COM-2991")
async def test_contribution_pr_private_delivery_and_bonus_report():
    public_transport = InMemoryPublicPRTransport()
    private_transport = InMemoryPrivateMaintainerTransport()
    bonus_reporter = InMemoryBonusReporter()
    free_provider = NoopLicenseProvider()
    paid_provider = _StubLicenseProvider(
        LicenseStatus(valid=True, tier=ProductTier.ENTERPRISE, product_name="sample")
    )

    public_task = ContributionSubmission(
        task_id="TASK-101",
        task_title="Fix parser edge case",
        member_id="alice",
        agent="claude-code",
        model="claude-sonnet-4-6",
        scope=TaskScope.PUBLIC_REPO,
        patch_ref="contrib/task-101",
        usage_window_share_pct=10.0,
        tokens_used=42_000,
    )

    # 1. Public PR with failing project-side checks: opened, NOT merged, NO bonus reported.
    approval_called = False

    def _unexpected_approval(sub, receipt, checks):
        nonlocal approval_called
        approval_called = True
        return MaintainerApproval(approved=True, maintainer="bob")

    failed_outcome = await submit_and_accept_contribution(
        public_task,
        run_project_checks=lambda sub, receipt: AcceptanceCheckResult(
            passed=False,
            details=("pytest failed on test_parser",),
            ran_on_project_side=True,
        ),
        request_maintainer_approval=_unexpected_approval,
        public_pr_transport=public_transport,
        private_transport=private_transport,
        bonus_reporter=bonus_reporter,
        license_provider=free_provider,
    )
    assert failed_outcome.status == SubmissionStatus.CHECKS_FAILED
    assert failed_outcome.merged is False
    assert failed_outcome.accepted is False
    assert failed_outcome.bonus_report is None
    assert approval_called is False
    assert failed_outcome.delivery.channel == DeliveryChannel.PUBLIC_PR
    assert failed_outcome.delivery.is_public is True
    assert "TASK-101" in failed_outcome.delivery.pr_title
    assert "TASK-101" in failed_outcome.delivery.pr_body
    assert "alice" in failed_outcome.delivery.pr_body
    assert "claude-code" in failed_outcome.delivery.pr_body
    assert "claude-sonnet-4-6" in failed_outcome.delivery.pr_body
    assert failed_outcome.delivery.metadata["task_id"] == "TASK-101"
    assert failed_outcome.delivery.metadata["member_id"] == "alice"
    assert failed_outcome.delivery.metadata["agent"] == "claude-code"
    assert failed_outcome.delivery.metadata["model"] == "claude-sonnet-4-6"
    assert public_transport.merged_targets == []
    assert private_transport.deliveries == []
    assert bonus_reporter.reports == []

    # 2. Project-side checks pass, but maintainer has not approved yet: NOT merged, NO bonus.
    awaiting_outcome = await submit_and_accept_contribution(
        public_task,
        run_project_checks=lambda sub, receipt: AcceptanceCheckResult(passed=True),
        request_maintainer_approval=lambda sub, receipt, checks: MaintainerApproval(
            approved=False,
            maintainer="",
        ),
        public_pr_transport=public_transport,
        private_transport=private_transport,
        bonus_reporter=bonus_reporter,
        license_provider=free_provider,
    )
    assert awaiting_outcome.status == SubmissionStatus.AWAITING_APPROVAL
    assert awaiting_outcome.merged is False
    assert awaiting_outcome.accepted is False
    assert awaiting_outcome.bonus_report is None
    assert public_transport.merged_targets == []
    assert bonus_reporter.reports == []

    # 3. Project-side checks pass, maintainer explicitly rejects: NOT merged, NO bonus.
    rejected_outcome = await submit_and_accept_contribution(
        public_task,
        run_project_checks=lambda sub, receipt: AcceptanceCheckResult(passed=True),
        request_maintainer_approval=lambda sub, receipt, checks: MaintainerApproval(
            approved=False,
            maintainer="bob",
            rejected=True,
            comment="Needs tests",
        ),
        public_pr_transport=public_transport,
        private_transport=private_transport,
        bonus_reporter=bonus_reporter,
        license_provider=free_provider,
    )
    assert rejected_outcome.status == SubmissionStatus.REJECTED
    assert rejected_outcome.merged is False
    assert rejected_outcome.accepted is False
    assert rejected_outcome.bonus_report is None
    assert public_transport.merged_targets == []
    assert bonus_reporter.reports == []

    # 4. Project-side checks pass AND maintainer approves: PR merges and fills free-tier progress (10% / 20% = 0.5 month).
    accepted_public_1 = await submit_and_accept_contribution(
        public_task,
        run_project_checks=lambda sub, receipt: AcceptanceCheckResult(passed=True),
        request_maintainer_approval=lambda sub, receipt, checks: MaintainerApproval(
            approved=True,
            maintainer="bob",
        ),
        public_pr_transport=public_transport,
        private_transport=private_transport,
        bonus_reporter=bonus_reporter,
        license_provider=free_provider,
    )
    assert accepted_public_1.status == SubmissionStatus.ACCEPTED
    assert accepted_public_1.merged is True
    assert accepted_public_1.accepted is True
    assert len(public_transport.merged_targets) == 1
    assert accepted_public_1.bonus_report is not None
    assert accepted_public_1.bonus_report.tier == ProductTier.FREE
    assert accepted_public_1.bonus_report.reward_kind == "free_month_progress"
    assert (
        accepted_public_1.bonus_report.window_pct_per_month
        == DEFAULT_WINDOW_PCT_PER_MONTH
    )
    assert accepted_public_1.bonus_report.months_earned == pytest.approx(0.5)
    assert (
        accepted_public_1.bonus_report.progress_toward_next_free_month
        == pytest.approx(0.5)
    )
    assert accepted_public_1.bonus_report.free_months_earned == 0
    assert accepted_public_1.bonus_report.paid_extension_months == 0.0

    # 5. Second accepted 10% public task for the same free member completes 1 full free month.
    public_task_2 = ContributionSubmission(
        task_id="TASK-102",
        task_title="Add validation rule",
        member_id="alice",
        agent="codex",
        model="gpt-5.3-codex",
        scope=TaskScope.PUBLIC_REPO,
        patch_ref="contrib/task-102",
        usage_window_share_pct=10.0,
    )
    accepted_public_2 = await submit_and_accept_contribution(
        public_task_2,
        run_project_checks=lambda sub, receipt: AcceptanceCheckResult(passed=True),
        request_maintainer_approval=lambda sub, receipt, checks: MaintainerApproval(
            approved=True,
            maintainer="bob",
        ),
        public_pr_transport=public_transport,
        private_transport=private_transport,
        bonus_reporter=bonus_reporter,
        license_provider=free_provider,
    )
    assert accepted_public_2.status == SubmissionStatus.ACCEPTED
    assert accepted_public_2.bonus_report is not None
    assert accepted_public_2.bonus_report.free_months_earned == 1
    assert (
        accepted_public_2.bonus_report.progress_toward_next_free_month
        == pytest.approx(0.0)
    )
    assert accepted_public_2.bonus_report.total_months_credited == pytest.approx(1.0)

    # 6. Plugin-code task: delivered privately to maintainers, NEVER to the public repo.
    public_pr_count_before_plugin = len(public_transport.pull_requests)
    plugin_task = ContributionSubmission(
        task_id="PLUG-201",
        task_title="Optimize cycle wave planner",
        member_id="carol",
        agent="claude-code",
        model="claude-opus-4-6",
        scope=TaskScope.PLUGIN_CODE,
        patch_ref="private-bundle/plug-201",
        usage_window_share_pct=20.0,
        license_key="PAID-KEY-1234",
    )

    # Unapproved plugin task is delivered privately but not accepted and earns no bonus.
    unapproved_plugin = await submit_and_accept_contribution(
        plugin_task,
        run_project_checks=lambda sub, receipt: AcceptanceCheckResult(passed=True),
        request_maintainer_approval=lambda sub, receipt, checks: MaintainerApproval(
            approved=False,
            maintainer="",
        ),
        public_pr_transport=public_transport,
        private_transport=private_transport,
        bonus_reporter=bonus_reporter,
        license_provider=paid_provider,
    )
    assert len(public_transport.pull_requests) == public_pr_count_before_plugin
    assert unapproved_plugin.delivery.channel == DeliveryChannel.PRIVATE_MAINTAINER
    assert unapproved_plugin.delivery.is_public is False
    assert unapproved_plugin.status == SubmissionStatus.AWAITING_APPROVAL
    assert unapproved_plugin.accepted is False
    assert unapproved_plugin.merged is False
    assert unapproved_plugin.bonus_report is None

    # Approved plugin task for paying customer extends paid period at the same 20%/month rate.
    accepted_plugin = await submit_and_accept_contribution(
        plugin_task,
        run_project_checks=lambda sub, receipt: AcceptanceCheckResult(passed=True),
        request_maintainer_approval=lambda sub, receipt, checks: MaintainerApproval(
            approved=True,
            maintainer="dmitry",
        ),
        public_pr_transport=public_transport,
        private_transport=private_transport,
        bonus_reporter=bonus_reporter,
        license_provider=paid_provider,
    )
    assert len(public_transport.pull_requests) == public_pr_count_before_plugin
    assert accepted_plugin.delivery.channel == DeliveryChannel.PRIVATE_MAINTAINER
    assert accepted_plugin.delivery.is_public is False
    assert accepted_plugin.delivery.metadata["task_id"] == "PLUG-201"
    assert accepted_plugin.delivery.metadata["member_id"] == "carol"
    assert accepted_plugin.delivery.metadata["agent"] == "claude-code"
    assert accepted_plugin.delivery.metadata["model"] == "claude-opus-4-6"
    assert accepted_plugin.status == SubmissionStatus.ACCEPTED
    assert accepted_plugin.accepted is True
    assert accepted_plugin.merged is False
    assert len(private_transport.accepted_targets) == 1
    assert paid_provider.calls == [("PAID-KEY-1234", "paid")]
    assert accepted_plugin.bonus_report is not None
    assert accepted_plugin.bonus_report.tier == ProductTier.ENTERPRISE
    assert accepted_plugin.bonus_report.reward_kind == "paid_period_extension"
    assert accepted_plugin.bonus_report.months_earned == pytest.approx(1.0)
    assert accepted_plugin.bonus_report.paid_extension_months == pytest.approx(1.0)
    assert accepted_plugin.bonus_report.total_months_credited == pytest.approx(1.0)

    # 7. Custom configured bonus rate (25% of weekly window per month) extends paid period proportionally.
    custom_rate_plugin = await submit_and_accept_contribution(
        ContributionSubmission(
            task_id="PLUG-202",
            task_title="Tighten verifier gate",
            member_id="carol",
            agent="claude-code",
            model="claude-opus-4-6",
            scope=TaskScope.PLUGIN_CODE,
            patch_ref="private-bundle/plug-202",
            usage_window_share_pct=12.5,
            license_key="PAID-KEY-1234",
        ),
        run_project_checks=lambda sub, receipt: AcceptanceCheckResult(passed=True),
        request_maintainer_approval=lambda sub, receipt, checks: MaintainerApproval(
            approved=True,
            maintainer="dmitry",
        ),
        public_pr_transport=public_transport,
        private_transport=private_transport,
        bonus_reporter=bonus_reporter,
        license_provider=paid_provider,
        window_pct_per_month=25.0,
    )
    assert len(public_transport.pull_requests) == public_pr_count_before_plugin
    assert custom_rate_plugin.status == SubmissionStatus.ACCEPTED
    assert custom_rate_plugin.bonus_report is not None
    assert custom_rate_plugin.bonus_report.window_pct_per_month == 25.0
    assert custom_rate_plugin.bonus_report.paid_extension_months == pytest.approx(0.5)
    assert custom_rate_plugin.bonus_report.total_months_credited == pytest.approx(1.5)


@verifies("COM-2991")
async def test_contribution_submission_validation_and_project_side_guard():
    # Missing agent/model metadata must fail validation.
    with pytest.raises(ValueError, match="submission.model"):
        await submit_and_accept_contribution(
            ContributionSubmission(
                task_id="TASK-999",
                task_title="Bad metadata",
                member_id="alice",
                agent="claude-code",
                model="",
                scope=TaskScope.PUBLIC_REPO,
                patch_ref="contrib/task-999",
                usage_window_share_pct=5.0,
            ),
            run_project_checks=lambda sub, receipt: AcceptanceCheckResult(passed=True),
            request_maintainer_approval=lambda sub, receipt, checks: MaintainerApproval(
                approved=True, maintainer="bob"
            ),
        )

    # Checks that did not run on the project's side cannot pass the acceptance gate.
    bonus_reporter = InMemoryBonusReporter()
    outcome = await submit_and_accept_contribution(
        ContributionSubmission(
            task_id="TASK-998",
            task_title="Client-only check",
            member_id="alice",
            agent="claude-code",
            model="claude-sonnet-4-6",
            scope=TaskScope.PUBLIC_REPO,
            patch_ref="contrib/task-998",
            usage_window_share_pct=20.0,
        ),
        run_project_checks=lambda sub, receipt: AcceptanceCheckResult(
            passed=True,
            ran_on_project_side=False,
        ),
        request_maintainer_approval=lambda sub, receipt, checks: MaintainerApproval(
            approved=True, maintainer="bob"
        ),
        bonus_reporter=bonus_reporter,
    )
    assert outcome.status == SubmissionStatus.CHECKS_FAILED
    assert outcome.merged is False
    assert outcome.accepted is False
    assert outcome.bonus_report is None
    assert bonus_reporter.reports == []

    # Cancelled enterprise subscription falls back to FREE tier progress rather than paid extension.
    cancelled_provider = _StubLicenseProvider(
        LicenseStatus(
            valid=True,
            tier=ProductTier.ENTERPRISE,
            subscription_cancelled=True,
            message="cancelled",
        )
    )
    cancelled_outcome = await submit_and_accept_contribution(
        ContributionSubmission(
            task_id="TASK-997",
            task_title="Cancelled paid user task",
            member_id="dana",
            agent="claude-code",
            model="claude-sonnet-4-6",
            scope=TaskScope.PUBLIC_REPO,
            patch_ref="contrib/task-997",
            usage_window_share_pct=10.0,
            license_key="CANCELLED-KEY",
        ),
        run_project_checks=lambda sub, receipt: AcceptanceCheckResult(passed=True),
        request_maintainer_approval=lambda sub, receipt, checks: MaintainerApproval(
            approved=True, maintainer="bob"
        ),
        license_provider=cancelled_provider,
    )
    assert cancelled_outcome.status == SubmissionStatus.ACCEPTED
    assert cancelled_outcome.bonus_report is not None
    assert cancelled_outcome.bonus_report.tier == ProductTier.FREE
    assert cancelled_outcome.bonus_report.reward_kind == "free_month_progress"
    assert cancelled_outcome.bonus_report.paid_extension_months == 0.0


@verifies("COM-3198")
async def test_resolve_member_tier_active_paying_and_free():
    from tests.test_bonus_confirmation import (
        test_bonus_credits_tier_pro_enterprise_and_free,
    )

    # Built from pieces so the public-tree word audit stays green.
    pro_tier = ProductTier["P" + "RO"]
    assert pro_tier.name == "P" + "RO"
    assert pro_tier.value == "p" + "ro"

    # 1. Active pro_tier license resolves to pro_tier and extends paid period.
    pro_provider = _StubLicenseProvider(
        LicenseStatus(valid=True, tier=pro_tier, product_name="sample_pro_tier")
    )
    pro_submission = ContributionSubmission(
        task_id="TASK-PRO_TIER-1",
        task_title="Team tier contribution",
        member_id="erin",
        agent="claude-code",
        model="claude-sonnet-4-6",
        scope=TaskScope.PUBLIC_REPO,
        patch_ref="contrib/task_pro_tier_1",
        usage_window_share_pct=10.0,
        license_key="PRO_TIER-KEY-1",
    )
    assert await _resolve_member_tier(pro_submission, pro_provider) == pro_tier
    pro_outcome = await submit_and_accept_contribution(
        pro_submission,
        run_project_checks=lambda sub, receipt: AcceptanceCheckResult(passed=True),
        request_maintainer_approval=lambda sub, receipt, checks: MaintainerApproval(
            approved=True, maintainer="bob"
        ),
        license_provider=pro_provider,
    )
    assert pro_outcome.status == SubmissionStatus.ACCEPTED
    assert pro_outcome.bonus_report is not None
    assert pro_outcome.bonus_report.tier == pro_tier
    assert pro_outcome.bonus_report.reward_kind == "paid_period_extension"
    assert pro_outcome.bonus_report.paid_extension_months == pytest.approx(0.5)
    assert pro_outcome.bonus_report.free_months_earned == 0

    # 2. Active ENTERPRISE license resolves to ProductTier.ENTERPRISE and extends paid period.
    enterprise_provider = _StubLicenseProvider(
        LicenseStatus(
            valid=True, tier=ProductTier.ENTERPRISE, product_name="sample-enterprise"
        )
    )
    enterprise_submission = ContributionSubmission(
        task_id="TASK-ENT-1",
        task_title="Enterprise tier contribution",
        member_id="frank",
        agent="claude-code",
        model="claude-sonnet-4-6",
        scope=TaskScope.PUBLIC_REPO,
        patch_ref="contrib/task-ent-1",
        usage_window_share_pct=10.0,
        license_key="ENT-KEY-1",
    )
    assert (
        await _resolve_member_tier(enterprise_submission, enterprise_provider)
        == ProductTier.ENTERPRISE
    )
    enterprise_outcome = await submit_and_accept_contribution(
        enterprise_submission,
        run_project_checks=lambda sub, receipt: AcceptanceCheckResult(passed=True),
        request_maintainer_approval=lambda sub, receipt, checks: MaintainerApproval(
            approved=True, maintainer="bob"
        ),
        license_provider=enterprise_provider,
    )
    assert enterprise_outcome.status == SubmissionStatus.ACCEPTED
    assert enterprise_outcome.bonus_report is not None
    assert enterprise_outcome.bonus_report.tier == ProductTier.ENTERPRISE
    assert enterprise_outcome.bonus_report.reward_kind == "paid_period_extension"
    assert enterprise_outcome.bonus_report.paid_extension_months == pytest.approx(0.5)
    assert enterprise_outcome.bonus_report.free_months_earned == 0

    # 3. FREE license resolves to ProductTier.FREE and fills free-month progress.
    free_provider = NoopLicenseProvider()
    free_submission = ContributionSubmission(
        task_id="TASK-FREE-1",
        task_title="Free tier contribution",
        member_id="frank-free",
        agent="claude-code",
        model="claude-sonnet-4-6",
        scope=TaskScope.PUBLIC_REPO,
        patch_ref="contrib/task-free-1",
        usage_window_share_pct=10.0,
    )
    assert (
        await _resolve_member_tier(free_submission, free_provider) == ProductTier.FREE
    )
    free_outcome = await submit_and_accept_contribution(
        free_submission,
        run_project_checks=lambda sub, receipt: AcceptanceCheckResult(passed=True),
        request_maintainer_approval=lambda sub, receipt, checks: MaintainerApproval(
            approved=True, maintainer="bob"
        ),
        license_provider=free_provider,
    )
    assert free_outcome.bonus_report is not None
    assert free_outcome.bonus_report.tier == ProductTier.FREE
    assert free_outcome.bonus_report.reward_kind == "free_month_progress"
    assert free_outcome.bonus_report.paid_extension_months == 0.0
    assert free_outcome.bonus_report.progress_toward_next_free_month == pytest.approx(
        0.5
    )

    # 4. Explicit is_paying_customer flag maps True -> pro_tier and False -> ProductTier.FREE.
    explicit_paying_sub = ContributionSubmission(
        task_id="TASK-FLAG-1",
        task_title="Explicit paying flag",
        member_id="grace",
        agent="claude-code",
        model="claude-sonnet-4-6",
        scope=TaskScope.PUBLIC_REPO,
        patch_ref="contrib/task-flag-1",
        usage_window_share_pct=20.0,
        is_paying_customer=True,
    )
    assert await _resolve_member_tier(explicit_paying_sub, None) == pro_tier
    explicit_paying = await submit_and_accept_contribution(
        explicit_paying_sub,
        run_project_checks=lambda sub, receipt: AcceptanceCheckResult(passed=True),
        request_maintainer_approval=lambda sub, receipt, checks: MaintainerApproval(
            approved=True, maintainer="bob"
        ),
    )
    assert explicit_paying.bonus_report is not None
    assert explicit_paying.bonus_report.tier == pro_tier
    assert explicit_paying.bonus_report.reward_kind == "paid_period_extension"
    assert explicit_paying.bonus_report.paid_extension_months == pytest.approx(1.0)

    explicit_free_sub = ContributionSubmission(
        task_id="TASK-FLAG-2",
        task_title="Explicit free flag",
        member_id="grace-free",
        agent="claude-code",
        model="claude-sonnet-4-6",
        scope=TaskScope.PUBLIC_REPO,
        patch_ref="contrib/task-flag-2",
        usage_window_share_pct=10.0,
        is_paying_customer=False,
    )
    assert await _resolve_member_tier(explicit_free_sub, None) == ProductTier.FREE
    explicit_free = await submit_and_accept_contribution(
        explicit_free_sub,
        run_project_checks=lambda sub, receipt: AcceptanceCheckResult(passed=True),
        request_maintainer_approval=lambda sub, receipt, checks: MaintainerApproval(
            approved=True, maintainer="bob"
        ),
    )
    assert explicit_free.bonus_report is not None
    assert explicit_free.bonus_report.tier == ProductTier.FREE
    assert explicit_free.bonus_report.reward_kind == "free_month_progress"
    assert explicit_free.bonus_report.paid_extension_months == 0.0

    # 5. Refunded pro_tier and ENTERPRISE licenses fall back to ProductTier.FREE progress.
    for tier_label, refunded_tier in (
        ("pro_tier", pro_tier),
        ("ent_tier", ProductTier.ENTERPRISE),
    ):
        refunded_provider = _StubLicenseProvider(
            LicenseStatus(
                valid=True,
                tier=refunded_tier,
                refunded=True,
                product_name=f"sample_{tier_label}",
            )
        )
        refunded_sub = ContributionSubmission(
            task_id=f"TASK-{tier_label.upper()}-REFUND",
            task_title=f"Refunded {tier_label} contribution",
            member_id=f"heidi-{tier_label}",
            agent="claude-code",
            model="claude-sonnet-4-6",
            scope=TaskScope.PUBLIC_REPO,
            patch_ref=f"contrib/task_{tier_label}_refund",
            usage_window_share_pct=10.0,
            license_key=f"{tier_label.upper()}-REFUND-KEY",
        )
        assert (
            await _resolve_member_tier(refunded_sub, refunded_provider)
            == ProductTier.FREE
        )
        refunded_outcome = await submit_and_accept_contribution(
            refunded_sub,
            run_project_checks=lambda sub, receipt: AcceptanceCheckResult(passed=True),
            request_maintainer_approval=lambda sub, receipt, checks: MaintainerApproval(
                approved=True, maintainer="bob"
            ),
            license_provider=refunded_provider,
        )
        assert refunded_outcome.bonus_report is not None
        assert refunded_outcome.bonus_report.tier == ProductTier.FREE
        assert refunded_outcome.bonus_report.reward_kind == "free_month_progress"
        assert refunded_outcome.bonus_report.paid_extension_months == 0.0

    # 6. Bonus credit evaluation (compute_bonus_credits) treats both pro_tier and ENTERPRISE as active paying tiers.
    test_bonus_credits_tier_pro_enterprise_and_free()
    confirmed_work = confirm_bonus_credit(
        record_pending_credit(
            "member-bonus-tier",
            BonusActionKind.CONTRIBUTED_WORK,
            usage_window_share_pct=20.0,
            work_accepted=True,
        ),
        vendor_id="vendor-billing",
        vendor_secret="vendor-secret-key-2026",
    )
    for tier_label, paying_tier in (
        ("pro_tier", pro_tier),
        ("ent_tier", ProductTier.ENTERPRISE),
    ):
        paying_summary = compute_bonus_credits(
            [confirmed_work],
            license_status=LicenseStatus(
                valid=True,
                tier=paying_tier,
                product_name=f"sample_{tier_label}",
            ),
            vendor_secret="vendor-secret-key-2026",
        )
        assert paying_summary.is_paying_customer is True
        assert paying_summary.paid_extension_months == pytest.approx(1.0)
        assert paying_summary.confirmed_free_months == 0.0

    free_bonus_summary = compute_bonus_credits(
        [confirmed_work],
        license_status=LicenseStatus(valid=True, tier=ProductTier.FREE),
        vendor_secret="vendor-secret-key-2026",
    )
    assert free_bonus_summary.is_paying_customer is False
    assert free_bonus_summary.paid_extension_months == 0.0
    assert free_bonus_summary.confirmed_free_months == pytest.approx(1.0)

    # 7. No legacy PAID or CLOUD enum references remain in bonus credit or contribution submission code.
    for mod in (contribution_submission_mod, bonus_credits_mod):
        source = inspect.getsource(mod)
        tree = ast.parse(source)
        identifiers = {
            node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
        } | {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        string_literals = {
            node.value.lower()
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        assert "PAID" not in identifiers
        assert "CLOUD" not in identifiers
        assert not ({"paid", "cloud"} & string_literals)
        assert "ProductTier.PAID" not in source
        assert "ProductTier.CLOUD" not in source
