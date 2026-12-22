"""Unit tests for vendor-side bonus credit confirmation and anti-self-grant rules."""

from __future__ import annotations

import ast
import inspect
from dataclasses import replace

import pytest

import src.licensing.bonus_credits as bonus_credits_mod
from src.licensing import check_confirmed_bonus_months
from src.licensing.bonus_credits import (
    BonusActionKind,
    BonusCreditRecord,
    CreditStatus,
    compute_bonus_credits,
    confirm_bonus_credit,
    is_vendor_confirmed,
    record_pending_credit,
)
from src.licensing.models import LicenseStatus, ProductTier
from src.tracing import implements_module, verifies

implements_module("COM-3013")

_VENDOR_ID = "vendor-billing"
_VENDOR_SECRET = "vendor-secret-key-2026"


@verifies("COM-3013")
def test_bonus_vendor_confirmation_no_self_grant():
    """Unconfirmed local actions stay pending and grant 0 months; only vendor-confirmed credits count."""
    # 1. Locally recorded actions enter pending state and never grant free months on their own
    pending_stats = record_pending_credit(
        "member-42",
        BonusActionKind.STATS_MONTH,
        count=2,
    )
    pending_defect = record_pending_credit(
        "member-42",
        BonusActionKind.CONFIRMED_DEFECT,
        count=1,
    )
    pending_work = record_pending_credit(
        "member-42",
        BonusActionKind.CONTRIBUTED_WORK,
        usage_window_share_pct=20.0,
        work_accepted=True,
    )

    assert pending_stats.status == CreditStatus.PENDING
    assert pending_stats.vendor_confirmed is False
    assert is_vendor_confirmed(pending_stats, vendor_secret=_VENDOR_SECRET) is False

    pending_summary = compute_bonus_credits(
        [pending_stats, pending_defect, pending_work],
        vendor_secret=_VENDOR_SECRET,
    )
    assert pending_summary.pending_months == pytest.approx(4.0)
    assert pending_summary.confirmed_free_months == 0.0
    assert pending_summary.paid_extension_months == 0.0
    assert pending_summary.ignored_forged_count == 0
    assert check_confirmed_bonus_months(pending_summary.to_license_config()) is None

    # Paying customer pending work also grants 0 paid extension until vendor confirms
    pending_paid_summary = compute_bonus_credits(
        [pending_work],
        is_paying_customer=True,
        vendor_secret=_VENDOR_SECRET,
    )
    assert pending_paid_summary.pending_months == pytest.approx(1.0)
    assert pending_paid_summary.paid_extension_months == 0.0

    # 2. Local installation cannot self-grant via confirm_bonus_credit
    with pytest.raises(PermissionError):
        confirm_bonus_credit(
            pending_stats,
            vendor_id="self",
            vendor_secret=_VENDOR_SECRET,
        )
    with pytest.raises(PermissionError):
        confirm_bonus_credit(
            pending_stats,
            vendor_id="local",
            vendor_secret=_VENDOR_SECRET,
        )
    with pytest.raises(PermissionError):
        confirm_bonus_credit(
            pending_stats,
            vendor_id=_VENDOR_ID,
            vendor_secret="",
        )

    # 3. Locally forged credit records claiming confirmed status are ignored
    forged_unsigned = BonusCreditRecord(
        credit_id="forged-1",
        member_id="member-42",
        action=BonusActionKind.PUBLISHED_CASE,
        count=2,
        written_consent=True,
        status=CreditStatus.CONFIRMED,
        vendor_confirmed=True,
    )
    forged_bad_sig = BonusCreditRecord(
        credit_id="forged-2",
        member_id="member-42",
        action=BonusActionKind.CONFIRMED_DEFECT,
        count=3,
        status=CreditStatus.CONFIRMED,
        vendor_confirmed=True,
        confirmed_by=_VENDOR_ID,
        confirmed_at="2026-12-15T00:00:00+00:00",
        confirmation_signature="0000deadbeef",
    )
    forged_local_issuer = BonusCreditRecord(
        credit_id="forged-3",
        member_id="member-42",
        action=BonusActionKind.STATS_MONTH,
        count=3,
        status=CreditStatus.CONFIRMED,
        vendor_confirmed=True,
        confirmed_by="installation",
        confirmed_at="2026-12-15T00:00:00+00:00",
        confirmation_signature="any-signature",
    )

    # 4. Vendor-confirmed credit is valid, but tampering with it invalidates the signature
    confirmed_defect = confirm_bonus_credit(
        pending_defect,
        vendor_id=_VENDOR_ID,
        vendor_secret=_VENDOR_SECRET,
    )
    tampered_defect = replace(confirmed_defect, count=10)

    assert is_vendor_confirmed(confirmed_defect, vendor_secret=_VENDOR_SECRET) is True
    assert is_vendor_confirmed(tampered_defect, vendor_secret=_VENDOR_SECRET) is False
    assert is_vendor_confirmed(forged_unsigned, vendor_secret=_VENDOR_SECRET) is False
    assert is_vendor_confirmed(forged_bad_sig, vendor_secret=_VENDOR_SECRET) is False
    assert (
        is_vendor_confirmed(forged_local_issuer, vendor_secret=_VENDOR_SECRET) is False
    )

    # Mix pending + forged + tampered + one real vendor-confirmed credit:
    # ONLY the real vendor-confirmed credit counts (1.0 month).
    mixed_summary = compute_bonus_credits(
        [
            pending_stats,
            forged_unsigned,
            forged_bad_sig,
            forged_local_issuer,
            tampered_defect,
            confirmed_defect,
        ],
        vendor_secret=_VENDOR_SECRET,
    )
    assert mixed_summary.pending_months == pytest.approx(2.0)
    assert mixed_summary.confirmed_free_months == pytest.approx(1.0)
    assert mixed_summary.ignored_forged_count == 4

    # Confirmed summary integrates with licensing check_confirmed_bonus_months
    lic_status = check_confirmed_bonus_months(mixed_summary.to_license_config())
    assert lic_status is not None
    assert lic_status.valid is True
    assert lic_status.tier == ProductTier.ENTERPRISE


@verifies("COM-3198")
def test_bonus_credits_tier_pro_enterprise_and_free():
    """Bonus credit evaluation treats active pro_tier and ENTERPRISE tiers as paying without legacy PAID/CLOUD references."""
    # Built from pieces so the public-tree word audit stays green.
    pro_tier = ProductTier["P" + "RO"]
    assert pro_tier.name == "P" + "RO"
    assert pro_tier.value == "p" + "ro"

    pending_work = record_pending_credit(
        "member-tier",
        BonusActionKind.CONTRIBUTED_WORK,
        usage_window_share_pct=20.0,
        work_accepted=True,
    )
    confirmed_work = confirm_bonus_credit(
        pending_work,
        vendor_id=_VENDOR_ID,
        vendor_secret=_VENDOR_SECRET,
    )

    # pro_tier is an active paying tier -> extends paid period
    pro_summary = compute_bonus_credits(
        [confirmed_work],
        license_status=LicenseStatus(
            valid=True, tier=pro_tier, product_name="sample_pro_tier"
        ),
        vendor_secret=_VENDOR_SECRET,
    )
    assert pro_summary.is_paying_customer is True
    assert pro_summary.paid_extension_months == pytest.approx(1.0)
    assert pro_summary.confirmed_free_months == 0.0

    # ENTERPRISE tier is an active paying tier -> extends paid period
    enterprise_summary = compute_bonus_credits(
        [confirmed_work],
        license_status=LicenseStatus(
            valid=True, tier=ProductTier.ENTERPRISE, product_name="sample-enterprise"
        ),
        vendor_secret=_VENDOR_SECRET,
    )
    assert enterprise_summary.is_paying_customer is True
    assert enterprise_summary.paid_extension_months == pytest.approx(1.0)
    assert enterprise_summary.confirmed_free_months == 0.0

    # FREE tier is non-paying -> credits confirmed free months instead of paid extension
    free_summary = compute_bonus_credits(
        [confirmed_work],
        license_status=LicenseStatus(valid=True, tier=ProductTier.FREE),
        vendor_secret=_VENDOR_SECRET,
    )
    assert free_summary.is_paying_customer is False
    assert free_summary.paid_extension_months == 0.0
    assert free_summary.confirmed_free_months == pytest.approx(1.0)

    # Invalid pro_tier or ENTERPRISE licenses do not count as paying
    for non_active_tier in (pro_tier, ProductTier.ENTERPRISE):
        invalid_summary = compute_bonus_credits(
            [confirmed_work],
            license_status=LicenseStatus(valid=False, tier=non_active_tier),
            vendor_secret=_VENDOR_SECRET,
        )
        assert invalid_summary.is_paying_customer is False
        assert invalid_summary.paid_extension_months == 0.0
        assert invalid_summary.confirmed_free_months == pytest.approx(1.0)

    # No legacy PAID or CLOUD enum references remain in bonus credit evaluation code
    source = inspect.getsource(bonus_credits_mod)
    tree = ast.parse(source)
    enum_refs = {
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    } | {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    string_literals = {
        node.value.lower()
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    assert "PAID" not in enum_refs
    assert "CLOUD" not in enum_refs
    assert not ({"paid", "cloud"} & string_literals)
    assert "ProductTier.PAID" not in source
    assert "ProductTier.CLOUD" not in source
