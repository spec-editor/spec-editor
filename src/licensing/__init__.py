"""License Provider — pluggable license key validation.

Mirrors the SecretProvider and AuthProvider patterns. Supports multiple
backends for license validation:

Backends:
    - ``noop`` — always returns valid FREE tier (default, for OSS)
    - ``gumroad`` — validates against GumRoad's /v2/licenses/verify API
    - ``file`` — offline validation via signed .license file

Configured via ``local.yaml`` → ``license:`` section.

Usage::

    from src.licensing import create_license_provider

    provider = create_license_provider(project_path, settings)
    status = await provider.validate_key("XXXX-XXXX-XXXX-XXXX", product="paid")
    if not status.valid:
        raise SystemExit("paid license required")
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from src.licensing.models import LicenseInfo, LicenseStatus, ProductTier
from src.tracing import implements


class LicenseProvider(ABC):
    """Abstract license validation backend.

    Implementations answer: "Is this license key valid, and what tier
    does it grant access to?"
    """

    @abstractmethod
    async def validate_key(
        self,
        license_key: str,
        product: str = "paid",
    ) -> LicenseStatus:
        """Validate a license key for a specific product.

        Args:
            license_key: The license key string (e.g., GumRoad XXXX-XXXX-XXXX-XXXX)
            product: Which product to check (``paid`` or ``cloud``)

        Returns:
            LicenseStatus with validity and tier information.
        """
        ...

    async def get_license_info(self, license_key: str) -> LicenseInfo:
        """Get full license info including cloud token balance.

        Default implementation returns just the status. Override for
        backends that track cloud token balances.
        """
        status = await self.validate_key(license_key)
        return LicenseInfo(status=status)

    async def get_cloud_balance(self, license_key: str) -> int:
        """Get remaining cloud token balance.

        Returns -1 if cloud tokens are not applicable for this backend.
        """
        return -1

    async def close(self) -> None:
        """Clean up resources (connections, caches)."""
        pass


# ── Backend implementations ────────────────────────────────────────


class NoopLicenseProvider(LicenseProvider):
    """Dummy provider — always returns valid FREE tier.

    Used as the default so that the OSS version works without any
    license configuration.
    """

    async def validate_key(
        self,
        license_key: str,
        product: str = "paid",
    ) -> LicenseStatus:
        return LicenseStatus(
            valid=True,
            tier=ProductTier.FREE,
            message="No license required (OSS version). Plugin features are not available.",
        )


# ── Factory ─────────────────────────────────────────────────────────


@implements("COM-3199")
def create_license_provider(
    project_path: str | Path,
    settings: Any | None = None,
) -> LicenseProvider:
    """Create a LicenseProvider from configuration.

    Reads ``local.yaml`` → ``license:`` section. Falls back to noop
    if no license section is configured.

    Args:
        project_path: Path to the project directory (contains local.yaml)
        settings: Optional Settings object (from src.config.settings)
    """
    import yaml

    project_path = Path(project_path)

    # Try to read local.yaml
    local_yaml = project_path / "local.yaml"
    if not local_yaml.exists():
        return NoopLicenseProvider()

    from src.config.layered_settings import read_project_settings

    config = read_project_settings(project_path)

    license_cfg = config.get("license", {}) if config else {}
    backend = license_cfg.get("backend", "noop")

    if backend == "gumroad":
        return _create_gumroad_provider(license_cfg)
    elif backend == "file":
        return _create_file_provider(license_cfg, project_path)
    else:
        return NoopLicenseProvider()


def _create_gumroad_provider(cfg: dict) -> LicenseProvider:
    """Create a GumRoad-backed license provider.

    Requires the plugin (spec-editor-plugin) to be installed.
    Falls back to noop if the gumroad module is not available.
    """
    try:
        from src.licensing.cache import LicenseCache
        from src.licensing.gumroad import GumRoadLicenseProvider
    except ImportError:
        import logging

        logging.getLogger(__name__).warning(
            "GumRoad license backend requires spec-editor-plugin. "
            "Falling back to Free tier."
        )
        return NoopLicenseProvider()

    cache_path = cfg.get("cache_path", "~/.spec-editor/license.cache")
    cache_ttl = int(cfg.get("cache_ttl_days", 7))
    offline_validation = bool(cfg.get("offline_validation", False))

    cache = LicenseCache(cache_path, default_ttl_days=cache_ttl)

    provider = GumRoadLicenseProvider(
        product_id=cfg.get("product_id", ""),
        cache=cache if not offline_validation else None,
        cache_ttl_days=cache_ttl,
    )
    # Duck-typed backend: implements validate_key/close without subclassing.
    return cast(LicenseProvider, provider)


def _create_file_provider(cfg: dict, project_path: Path) -> LicenseProvider:
    """Create a file-based (offline) license provider."""
    from src.licensing.file_backend import FileLicenseProvider

    license_file = cfg.get("file_path", str(project_path / ".license"))
    public_key = cfg.get("public_key", "")

    provider = FileLicenseProvider(
        license_file=Path(license_file),
        public_key=public_key,
    )
    # Duck-typed backend: implements validate_key/close without subclassing.
    return cast(LicenseProvider, provider)


def _positive_number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value) if value > 0 else 0.0


@implements("COM-1254", "COM-3199")
def check_confirmed_bonus_months(
    license_cfg: dict[str, Any] | None,
    *,
    now: datetime | None = None,
) -> LicenseStatus | None:
    """Validate vendor-confirmed bonus free months from personal licence config.

    Accepts a bonus period only when vendor confirmation is present and at
    least one confirmed free month is active (and not expired when
    ``valid_until`` is given). Unconfirmed or pending credits are ignored.
    """
    if not isinstance(license_cfg, dict):
        return None
    bonus = license_cfg.get("bonus")
    if not isinstance(bonus, dict):
        return None

    valid_until = bonus.get("valid_until")
    if valid_until is not None:
        if not isinstance(valid_until, str) or not valid_until.strip():
            return None
        try:
            expires_at = datetime.fromisoformat(valid_until)
        except ValueError:
            return None
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        current_time = now if now is not None else datetime.now(UTC)
        if current_time.tzinfo is None:
            current_time = current_time.replace(tzinfo=UTC)
        if expires_at <= current_time:
            return None

    confirmed_months = 0.0
    credits = bonus.get("credits")
    if isinstance(credits, list):
        for entry in credits:
            if (
                isinstance(entry, dict)
                and entry.get("status") == "confirmed"
                and entry.get("vendor_confirmed") is True
            ):
                confirmed_months += _positive_number(entry.get("months"))
    elif bonus.get("vendor_confirmed") is True:
        confirmed_months = _positive_number(bonus.get("confirmed_free_months"))

    if confirmed_months <= 0:
        return None

    return LicenseStatus(
        valid=True,
        tier=ProductTier.ENTERPRISE,
        product_name="Spec Editor Bonus Programme",
        message=(
            f"Vendor-confirmed bonus period active "
            f"({confirmed_months:g} free month(s))."
        ),
    )
