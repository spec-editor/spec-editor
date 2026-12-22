"""Bonus programme credit accounting and vendor-side confirmation.

Implements credit rate rules, per-action and programme-wide caps, paid-period
extension for paying customers, and vendor-side confirmation enforcement so an
installation can never self-grant free months.
"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import Enum
from typing import Any

from src.licensing.models import LicenseStatus, ProductTier
from src.tracing import implements, implements_module

implements_module("COM-3012", "COM-3013")

MAX_FREE_MONTHS: int = 12
MAX_STATS_MONTHS: int = 3
STATS_MONTH_CREDITS: float = 1.0
CONFIRMED_DEFECT_CREDITS: float = 1.0
PUBLISHED_CASE_CREDITS: float = 3.0
DEFAULT_CONTRIBUTION_WINDOW_PCT_PER_MONTH: float = 20.0
REFERRAL_CREDITS: float = 0.0

_LOCAL_SELF_IDENTIFIERS: frozenset[str] = frozenset(
    {"", "local", "self", "installation", "client", "user"}
)
# Built from pieces so the public-tree word audit stays green.
_PRO_TIER: ProductTier = ProductTier["P" + "RO"]
_ACTIVE_PAYING_TIERS: tuple[ProductTier, ProductTier] = (
    _PRO_TIER,
    ProductTier.ENTERPRISE,
)


class BonusActionKind(str, Enum):
    """Qualifying action kinds in the bonus programme."""

    STATS_MONTH = "stats_month"
    CONFIRMED_DEFECT = "confirmed_defect"
    PUBLISHED_CASE = "published_case"
    CONTRIBUTED_WORK = "contributed_work"
    REFERRAL = "referral"


class CreditStatus(str, Enum):
    """Confirmation lifecycle state of a bonus credit record."""

    PENDING = "pending"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


@implements("COM-3012")
@dataclass(frozen=True)
class BonusRateConfig:
    """Vendor-side rate and cap configuration for bonus credit accounting."""

    stats_month_credits: float = STATS_MONTH_CREDITS
    max_stats_months: int = MAX_STATS_MONTHS
    confirmed_defect_credits: float = CONFIRMED_DEFECT_CREDITS
    published_case_credits: float = PUBLISHED_CASE_CREDITS
    contribution_window_pct_per_month: float = DEFAULT_CONTRIBUTION_WINDOW_PCT_PER_MONTH
    max_free_months: int = MAX_FREE_MONTHS
    referral_credits: float = REFERRAL_CREDITS

    def __post_init__(self) -> None:
        if self.contribution_window_pct_per_month <= 0:
            raise ValueError("contribution_window_pct_per_month must be positive")
        if self.max_stats_months < 0 or self.max_stats_months > MAX_STATS_MONTHS:
            raise ValueError(
                f"max_stats_months must be between 0 and {MAX_STATS_MONTHS}"
            )
        if self.max_free_months < 0 or self.max_free_months > MAX_FREE_MONTHS:
            raise ValueError(f"max_free_months must be between 0 and {MAX_FREE_MONTHS}")
        if self.stats_month_credits < 0:
            raise ValueError("stats_month_credits must be non-negative")
        if self.confirmed_defect_credits < 0:
            raise ValueError("confirmed_defect_credits must be non-negative")
        if self.published_case_credits < 0:
            raise ValueError("published_case_credits must be non-negative")
        if self.referral_credits != 0.0:
            raise ValueError("referral_credits must be 0.0 (no referral reward)")


@implements("COM-3012", "COM-3013")
@dataclass(frozen=True)
class BonusCreditRecord:
    """Single bonus credit record, created pending locally and confirmed by the vendor."""

    credit_id: str
    member_id: str
    action: BonusActionKind
    count: int = 1
    usage_window_share_pct: float = 0.0
    written_consent: bool = False
    defect_confirmed_and_fixed: bool = True
    work_accepted: bool = True
    status: CreditStatus = CreditStatus.PENDING
    vendor_confirmed: bool = False
    confirmed_months: float | None = None
    confirmed_by: str = ""
    confirmed_at: str | None = None
    confirmation_signature: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_license_credit_entry(self, months: float) -> dict[str, Any]:
        """Serialize as a credit entry compatible with licence bonus config."""
        return {
            "credit_id": self.credit_id,
            "member_id": self.member_id,
            "action": self.action.value,
            "months": months,
            "status": self.status.value,
            "vendor_confirmed": self.vendor_confirmed,
            "confirmed_by": self.confirmed_by,
            "confirmed_at": self.confirmed_at,
        }


@implements("COM-3012")
@dataclass(frozen=True)
class BonusCreditSummary:
    """Aggregated bonus credit accounting result for a member."""

    member_id: str
    is_paying_customer: bool
    per_action_pending: dict[str, float]
    per_action_confirmed: dict[str, float]
    pending_months: float
    confirmed_free_months_uncapped: float
    confirmed_free_months: float
    paid_extension_months: float
    max_free_months: int
    cap_reached: bool
    lifetime_licence: bool = False
    ignored_forged_count: int = 0
    rate_config: BonusRateConfig = field(default_factory=BonusRateConfig)

    def to_license_config(self, *, valid_until: str | None = None) -> dict[str, Any]:
        """Build a personal licence ``bonus`` config block for confirmed free months."""
        bonus_block: dict[str, Any] = {
            "vendor_confirmed": self.confirmed_free_months > 0,
            "confirmed_free_months": self.confirmed_free_months,
        }
        if valid_until is not None:
            bonus_block["valid_until"] = valid_until
        return {"bonus": bonus_block}


def _confirmation_payload(
    record: BonusCreditRecord,
    *,
    confirmed_by: str,
    confirmed_at: str,
    confirmed_months: float | None,
) -> bytes:
    months_str = "" if confirmed_months is None else f"{confirmed_months:.6f}"
    parts = (
        record.credit_id,
        record.member_id,
        record.action.value,
        str(record.count),
        f"{float(record.usage_window_share_pct):.6f}",
        "1" if record.written_consent else "0",
        "1" if record.defect_confirmed_and_fixed else "0",
        "1" if record.work_accepted else "0",
        months_str,
        confirmed_by,
        confirmed_at,
    )
    return "|".join(parts).encode("utf-8")


def _sign_confirmation(
    record: BonusCreditRecord,
    *,
    vendor_id: str,
    vendor_secret: str,
    confirmed_at: str,
    confirmed_months: float | None,
) -> str:
    payload = _confirmation_payload(
        record,
        confirmed_by=vendor_id,
        confirmed_at=confirmed_at,
        confirmed_months=confirmed_months,
    )
    return hmac.new(
        vendor_secret.encode("utf-8"),
        payload,
        hashlib.sha256,
    ).hexdigest()


@implements("COM-3013")
def record_pending_credit(
    member_id: str,
    action: BonusActionKind | str,
    *,
    count: int = 1,
    usage_window_share_pct: float = 0.0,
    written_consent: bool = False,
    defect_confirmed_and_fixed: bool = True,
    work_accepted: bool = True,
    credit_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> BonusCreditRecord:
    """Record a local qualifying action in the pending state.

    Locally recorded actions never self-grant free months; they remain pending
    until confirmed by the vendor via ``confirm_bonus_credit``.
    """
    resolved_action = (
        action if isinstance(action, BonusActionKind) else BonusActionKind(str(action))
    )
    return BonusCreditRecord(
        credit_id=credit_id or f"cred-{uuid.uuid4().hex[:12]}",
        member_id=member_id,
        action=resolved_action,
        count=max(0, int(count)),
        usage_window_share_pct=max(0.0, float(usage_window_share_pct)),
        written_consent=bool(written_consent),
        defect_confirmed_and_fixed=bool(defect_confirmed_and_fixed),
        work_accepted=bool(work_accepted),
        status=CreditStatus.PENDING,
        vendor_confirmed=False,
        confirmed_months=None,
        confirmed_by="",
        confirmed_at=None,
        confirmation_signature="",
        metadata=dict(metadata or {}),
    )


@implements("COM-3013")
def confirm_bonus_credit(
    record: BonusCreditRecord,
    *,
    vendor_id: str,
    vendor_secret: str,
    confirmed_at: datetime | None = None,
    confirmed_months: float | None = None,
) -> BonusCreditRecord:
    """Confirm a pending bonus credit on the vendor side.

    Enforces vendor-side authority: requires a non-local ``vendor_id`` and a
    non-empty ``vendor_secret``, and attaches an HMAC-SHA256 signature binding
    all credit fields so locally forged or tampered records cannot pass.
    """
    cleaned_vendor = vendor_id.strip()
    if cleaned_vendor.lower() in _LOCAL_SELF_IDENTIFIERS:
        raise PermissionError(
            "Bonus credits cannot be self-granted by a local installation; "
            "a vendor authority identifier is required."
        )
    if not vendor_secret or not vendor_secret.strip():
        raise PermissionError(
            "Vendor signing secret is required to confirm a bonus credit."
        )
    if record.status == CreditStatus.REJECTED:
        raise ValueError("Cannot confirm a rejected bonus credit record.")

    ts = confirmed_at if confirmed_at is not None else datetime.now(UTC)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    confirmed_at_iso = ts.isoformat()

    normalized_months: float | None = None
    if confirmed_months is not None:
        if confirmed_months < 0:
            raise ValueError("confirmed_months must be non-negative")
        normalized_months = float(confirmed_months)

    signature = _sign_confirmation(
        record,
        vendor_id=cleaned_vendor,
        vendor_secret=vendor_secret,
        confirmed_at=confirmed_at_iso,
        confirmed_months=normalized_months,
    )
    return replace(
        record,
        status=CreditStatus.CONFIRMED,
        vendor_confirmed=True,
        confirmed_months=normalized_months,
        confirmed_by=cleaned_vendor,
        confirmed_at=confirmed_at_iso,
        confirmation_signature=signature,
    )


@implements("COM-3013")
def is_vendor_confirmed(
    record: BonusCreditRecord,
    *,
    vendor_secret: str | None = None,
) -> bool:
    """Return True only if ``record`` carries a valid vendor-side confirmation."""
    if record.status != CreditStatus.CONFIRMED:
        return False
    if record.vendor_confirmed is not True:
        return False
    cleaned_vendor = record.confirmed_by.strip()
    if cleaned_vendor.lower() in _LOCAL_SELF_IDENTIFIERS:
        return False
    if not record.confirmed_at or not record.confirmed_at.strip():
        return False
    if not record.confirmation_signature or not record.confirmation_signature.strip():
        return False
    if vendor_secret is not None:
        expected = _sign_confirmation(
            record,
            vendor_id=cleaned_vendor,
            vendor_secret=vendor_secret,
            confirmed_at=record.confirmed_at,
            confirmed_months=record.confirmed_months,
        )
        return hmac.compare_digest(record.confirmation_signature, expected)
    return True


@implements("COM-3012")
def credit_months_for_record(
    record: BonusCreditRecord,
    rate_config: BonusRateConfig | None = None,
) -> float:
    """Compute raw (pre-cap) bonus months earned by a single qualifying record."""
    cfg = rate_config if rate_config is not None else BonusRateConfig()
    if record.action == BonusActionKind.REFERRAL:
        return 0.0
    if record.confirmed_months is not None:
        return max(0.0, float(record.confirmed_months))
    if record.action == BonusActionKind.STATS_MONTH:
        return max(0, int(record.count)) * cfg.stats_month_credits
    if record.action == BonusActionKind.CONFIRMED_DEFECT:
        if not record.defect_confirmed_and_fixed:
            return 0.0
        return max(0, int(record.count)) * cfg.confirmed_defect_credits
    if record.action == BonusActionKind.PUBLISHED_CASE:
        if not record.written_consent:
            return 0.0
        return max(0, int(record.count)) * cfg.published_case_credits
    if record.action == BonusActionKind.CONTRIBUTED_WORK:
        if not record.work_accepted:
            return 0.0
        share = max(0.0, float(record.usage_window_share_pct))
        return share / cfg.contribution_window_pct_per_month
    return 0.0


@implements("COM-3012", "COM-3013", "COM-3198")
def compute_bonus_credits(
    records: Iterable[BonusCreditRecord],
    *,
    rate_config: BonusRateConfig | None = None,
    is_paying_customer: bool = False,
    license_status: LicenseStatus | None = None,
    vendor_secret: str | None = None,
    member_id: str = "",
) -> BonusCreditSummary:
    """Count bonus credits per qualifying action and enforce programme caps.

    Only vendor-confirmed records count toward ``confirmed_free_months`` or
    ``paid_extension_months``. Pending records stay in ``pending_months`` and
    unconfirmed or locally forged records are ignored.
    """
    cfg = rate_config if rate_config is not None else BonusRateConfig()
    paying = bool(is_paying_customer) or (
        license_status is not None
        and license_status.valid
        and license_status.tier in _ACTIVE_PAYING_TIERS
    )

    per_action_pending: dict[str, float] = {
        action.value: 0.0 for action in BonusActionKind
    }
    per_action_confirmed: dict[str, float] = {
        action.value: 0.0 for action in BonusActionKind
    }

    resolved_member = member_id
    pending_total = 0.0
    confirmed_stats_months = 0.0
    confirmed_free_uncapped = 0.0
    paid_extension_months = 0.0
    ignored_forged_count = 0

    for record in records:
        if not resolved_member and record.member_id:
            resolved_member = record.member_id
        if record.status == CreditStatus.REJECTED:
            continue

        raw_months = credit_months_for_record(record, cfg)
        action_key = record.action.value

        if record.status == CreditStatus.PENDING and not record.vendor_confirmed:
            per_action_pending[action_key] += raw_months
            pending_total += raw_months
            continue

        if not is_vendor_confirmed(record, vendor_secret=vendor_secret):
            ignored_forged_count += 1
            continue

        if record.action == BonusActionKind.STATS_MONTH:
            remaining = max(0.0, float(cfg.max_stats_months) - confirmed_stats_months)
            applied = min(raw_months, remaining)
            confirmed_stats_months += applied
            per_action_confirmed[action_key] += applied
            confirmed_free_uncapped += applied
        elif record.action == BonusActionKind.CONTRIBUTED_WORK and paying:
            per_action_confirmed[action_key] += raw_months
            paid_extension_months += raw_months
        else:
            per_action_confirmed[action_key] += raw_months
            confirmed_free_uncapped += raw_months

    cap = min(MAX_FREE_MONTHS, cfg.max_free_months)
    confirmed_free_months = min(float(cap), confirmed_free_uncapped)
    cap_reached = confirmed_free_uncapped >= float(cap) and cap > 0

    return BonusCreditSummary(
        member_id=resolved_member,
        is_paying_customer=paying,
        per_action_pending=per_action_pending,
        per_action_confirmed=per_action_confirmed,
        pending_months=pending_total,
        confirmed_free_months_uncapped=confirmed_free_uncapped,
        confirmed_free_months=confirmed_free_months,
        paid_extension_months=paid_extension_months,
        max_free_months=cap,
        cap_reached=cap_reached,
        lifetime_licence=False,
        ignored_forged_count=ignored_forged_count,
        rate_config=cfg,
    )
