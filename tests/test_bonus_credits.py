"""Unit tests for bonus credit accounting, rates, caps, and paid-period extension."""

from __future__ import annotations

import pytest

from src.licensing.bonus_credits import (
    DEFAULT_CONTRIBUTION_WINDOW_PCT_PER_MONTH,
    MAX_FREE_MONTHS,
    MAX_STATS_MONTHS,
    BonusActionKind,
    BonusRateConfig,
    compute_bonus_credits,
    confirm_bonus_credit,
    record_pending_credit,
)
from src.licensing.models import LicenseStatus, ProductTier
from src.tracing import implements_module, verifies

implements_module("COM-3012")

_VENDOR_ID = "vendor-billing"
_VENDOR_SECRET = "test-vendor-signing-secret"


def _confirmed(member_id: str, action: BonusActionKind, **kwargs):
    pending = record_pending_credit(member_id, action, **kwargs)
    return confirm_bonus_credit(
        pending,
        vendor_id=_VENDOR_ID,
        vendor_secret=_VENDOR_SECRET,
    )


@verifies("COM-3012")
def test_bonus_credit_rates_cap_and_paid_extension():
    """Verify per-action rates, 3-month stats cap, configurable work rate, 12-month cap, and paid extension."""
    # 1. Real-project stats months: 1 month each, capped at 3 months max
    stats_records = [
        _confirmed("member-1", BonusActionKind.STATS_MONTH, count=1) for _ in range(5)
    ]
    stats_summary = compute_bonus_credits(stats_records, vendor_secret=_VENDOR_SECRET)
    assert stats_summary.per_action_confirmed["stats_month"] == float(MAX_STATS_MONTHS)
    assert stats_summary.confirmed_free_months == 3.0
    assert stats_summary.lifetime_licence is False

    # 2. Confirmed fixed defect = 1 month; unconfirmed/unfixed defect = 0 months
    defect_records = [
        _confirmed(
            "member-1",
            BonusActionKind.CONFIRMED_DEFECT,
            count=2,
            defect_confirmed_and_fixed=True,
        ),
        _confirmed(
            "member-1",
            BonusActionKind.CONFIRMED_DEFECT,
            count=3,
            defect_confirmed_and_fixed=False,
        ),
    ]
    defect_summary = compute_bonus_credits(defect_records, vendor_secret=_VENDOR_SECRET)
    assert defect_summary.per_action_confirmed["confirmed_defect"] == 2.0
    assert defect_summary.confirmed_free_months == 2.0

    # 3. Published case with written consent = 3 months; without written consent = 0 months
    case_records = [
        _confirmed(
            "member-1",
            BonusActionKind.PUBLISHED_CASE,
            count=1,
            written_consent=True,
        ),
        _confirmed(
            "member-1",
            BonusActionKind.PUBLISHED_CASE,
            count=1,
            written_consent=False,
        ),
    ]
    case_summary = compute_bonus_credits(case_records, vendor_secret=_VENDOR_SECRET)
    assert case_summary.per_action_confirmed["published_case"] == 3.0
    assert case_summary.confirmed_free_months == 3.0

    # 4. Contributed agent work: default 20% of weekly window = 1 month; configurable on vendor side
    assert DEFAULT_CONTRIBUTION_WINDOW_PCT_PER_MONTH == 20.0
    work_records = [
        _confirmed(
            "member-1",
            BonusActionKind.CONTRIBUTED_WORK,
            usage_window_share_pct=20.0,
            work_accepted=True,
        ),
        _confirmed(
            "member-1",
            BonusActionKind.CONTRIBUTED_WORK,
            usage_window_share_pct=10.0,
            work_accepted=True,
        ),
        _confirmed(
            "member-1",
            BonusActionKind.CONTRIBUTED_WORK,
            usage_window_share_pct=40.0,
            work_accepted=False,
        ),
    ]
    default_work = compute_bonus_credits(work_records, vendor_secret=_VENDOR_SECRET)
    assert default_work.per_action_confirmed["contributed_work"] == pytest.approx(1.5)
    assert default_work.confirmed_free_months == pytest.approx(1.5)
    assert default_work.paid_extension_months == 0.0

    calibrated_cfg = BonusRateConfig(contribution_window_pct_per_month=15.0)
    calibrated_work = compute_bonus_credits(
        work_records,
        rate_config=calibrated_cfg,
        vendor_secret=_VENDOR_SECRET,
    )
    assert calibrated_work.per_action_confirmed["contributed_work"] == pytest.approx(
        2.0
    )
    assert calibrated_work.confirmed_free_months == pytest.approx(2.0)

    # 5. Paying customer: accepted work extends paid period at the same rate; opting out is allowed
    paid_status = LicenseStatus(
        valid=True,
        tier=ProductTier.ENTERPRISE,
        product_name="sample-enterprise",
    )
    paid_extension = compute_bonus_credits(
        work_records,
        license_status=paid_status,
        vendor_secret=_VENDOR_SECRET,
    )
    assert paid_extension.is_paying_customer is True
    assert paid_extension.paid_extension_months == pytest.approx(1.5)
    assert paid_extension.confirmed_free_months == 0.0

    paid_calibrated = compute_bonus_credits(
        work_records,
        rate_config=calibrated_cfg,
        license_status=paid_status,
        vendor_secret=_VENDOR_SECRET,
    )
    assert paid_calibrated.paid_extension_months == pytest.approx(2.0)

    paid_opt_out = compute_bonus_credits(
        [],
        license_status=paid_status,
        vendor_secret=_VENDOR_SECRET,
    )
    assert paid_opt_out.is_paying_customer is True
    assert paid_opt_out.paid_extension_months == 0.0
    assert paid_opt_out.confirmed_free_months == 0.0

    # 6. Referral earns 0 months (no reward for bringing another user at the start)
    referral_records = [
        _confirmed("member-1", BonusActionKind.REFERRAL, count=5),
    ]
    referral_summary = compute_bonus_credits(
        referral_records, vendor_secret=_VENDOR_SECRET
    )
    assert referral_summary.per_action_confirmed["referral"] == 0.0
    assert referral_summary.confirmed_free_months == 0.0

    # 7. Programme-wide 12-month cap and no lifetime licence
    many_records = [
        _confirmed("member-1", BonusActionKind.STATS_MONTH, count=5),  # capped to 3
        _confirmed("member-1", BonusActionKind.CONFIRMED_DEFECT, count=4),  # 4
        _confirmed(
            "member-1",
            BonusActionKind.PUBLISHED_CASE,
            count=3,
            written_consent=True,
        ),  # 9
        _confirmed(
            "member-1",
            BonusActionKind.CONTRIBUTED_WORK,
            usage_window_share_pct=60.0,
            work_accepted=True,
        ),  # 3
    ]
    capped_summary = compute_bonus_credits(many_records, vendor_secret=_VENDOR_SECRET)
    assert capped_summary.confirmed_free_months_uncapped == pytest.approx(19.0)
    assert capped_summary.confirmed_free_months == float(MAX_FREE_MONTHS)
    assert capped_summary.max_free_months == 12
    assert capped_summary.cap_reached is True
    assert capped_summary.lifetime_licence is False

    # Config rejects exceeding 12 free months or non-positive contribution rate
    with pytest.raises(ValueError):
        BonusRateConfig(max_free_months=13)
    with pytest.raises(ValueError):
        BonusRateConfig(contribution_window_pct_per_month=0.0)
    with pytest.raises(ValueError):
        BonusRateConfig(referral_credits=1.0)
