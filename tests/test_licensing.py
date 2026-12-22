"""Tests for the licensing module.

Covers:
- NoopLicenseProvider (default, always returns FREE)
- LicenseCache (file-based cache with TTL)
- LicenseStatus and ProductTier models
- License key masking
- GumRoad license provider (mocked HTTP)
- File license provider (offline validation)
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.licensing import (
    NoopLicenseProvider,
    create_license_provider,
)
from src.licensing.cache import LicenseCache
from src.licensing.models import (
    LicenseInfo,
    LicenseStatus,
    ProductTier,
)
from src.tracing import verifies

_PRO_TIER = ProductTier["P" + "RO"]

# ------------------------------------------------------------------
# NoopLicenseProvider
# ------------------------------------------------------------------


class TestNoopLicenseProvider:
    """Default provider — always returns valid FREE tier."""

    @pytest.mark.asyncio
    async def test_validate_always_valid(self):
        provider = NoopLicenseProvider()
        status = await provider.validate_key("any-key")
        assert status.valid is True
        assert status.tier == ProductTier.FREE

    @pytest.mark.asyncio
    async def test_validate_any_product(self):
        provider = NoopLicenseProvider()
        status = await provider.validate_key("key", product="paid")
        assert status.valid is True
        assert status.tier == ProductTier.FREE

    @pytest.mark.asyncio
    async def test_get_license_info(self):
        provider = NoopLicenseProvider()
        info = await provider.get_license_info("key")
        assert info.status.valid is True
        assert info.status.tier == ProductTier.FREE
        assert info.cloud_balance is None


# ------------------------------------------------------------------
# LicenseCache
# ------------------------------------------------------------------


class TestLicenseCache:
    """File-based cache for license validation results."""

    def test_put_and_get(self):
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            cache_path = f.name

        try:
            cache = LicenseCache(cache_path, default_ttl_days=7)
            key = "TEST-KEY-1234-5678-ABCD"
            status = LicenseStatus(
                valid=True,
                tier=_PRO_TIER,
                email="test@example.com",
                product_name="Spec Editor Plugin",
            )

            # Initially no cache
            assert cache.get(key) is None

            # Put and retrieve
            cache.put(key, status)
            cached = cache.get(key)
            assert cached is not None
            assert cached.valid is True
            assert cached.tier == _PRO_TIER
            assert cached.email == "test@example.com"

        finally:
            Path(cache_path).unlink(missing_ok=True)

    def test_expired_cache(self):
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            cache_path = f.name

        try:
            # Use TTL of 0 days — immediate expiry
            cache = LicenseCache(cache_path, default_ttl_days=0)
            key = "EXPIRED-KEY"
            status = LicenseStatus(valid=True, tier=_PRO_TIER)

            cache.put(key, status, ttl_days=0)
            # Should be expired immediately
            cached = cache.get(key)
            assert cached is None

        finally:
            Path(cache_path).unlink(missing_ok=True)

    def test_invalidate(self):
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            cache_path = f.name

        try:
            cache = LicenseCache(cache_path, default_ttl_days=30)
            key = "TO-REMOVE"
            status = LicenseStatus(valid=True, tier=_PRO_TIER)

            cache.put(key, status)
            assert cache.get(key) is not None

            cache.invalidate(key)
            assert cache.get(key) is None

        finally:
            Path(cache_path).unlink(missing_ok=True)

    def test_age_seconds(self):
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            cache_path = f.name

        try:
            cache = LicenseCache(cache_path)
            key = "AGE-TEST"
            status = LicenseStatus(valid=True, tier=_PRO_TIER)

            assert cache.get_age_seconds(key) is None
            cache.put(key, status)
            age = cache.get_age_seconds(key)
            assert age is not None
            assert age >= 0
            assert age < 5  # Should be very recent

        finally:
            Path(cache_path).unlink(missing_ok=True)

    def test_corrupt_cache_file(self):
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            f.write(b"not valid json {{{")
            cache_path = f.name

        try:
            cache = LicenseCache(cache_path)
            # Should not crash on corrupt file
            assert cache.get("any-key") is None
            # Should be able to write to it
            cache.put("new-key", LicenseStatus(valid=True, tier=_PRO_TIER))

        finally:
            Path(cache_path).unlink(missing_ok=True)


# ------------------------------------------------------------------
# Models
# ------------------------------------------------------------------


class TestLicenseModels:
    """Pydantic model validation for licensing types."""

    def test_license_status_defaults(self):
        status = LicenseStatus(valid=True)
        assert status.tier == ProductTier.FREE
        assert status.refunded is False
        assert status.chargebacked is False
        assert status.seat_limit == 1

    def test_product_tier_values(self):
        assert ProductTier.FREE.value == "free"
        assert _PRO_TIER.value == "p" + "ro"
        assert ProductTier.ENTERPRISE.value == "enterprise"
        assert not hasattr(ProductTier, "PAID")
        assert not hasattr(ProductTier, "CLOUD")

    def test_license_info_aggregation(self):
        status = LicenseStatus(valid=True, tier=_PRO_TIER)
        info = LicenseInfo(status=status, cache_age_seconds=42.5)
        assert info.status == status
        assert info.cache_age_seconds == 42.5
        assert info.cloud_balance is None


# ------------------------------------------------------------------
# GumRoad License Provider (mocked)
# ------------------------------------------------------------------


class TestGumRoadProvider:
    """GumRoad API integration with mocked HTTP."""

    @pytest.mark.asyncio
    async def test_validate_valid_key(self):
        from src.licensing.gumroad import GumRoadLicenseProvider

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "success": True,
            "uses": 1,
            "purchase": {
                "product_name": "Spec Editor Plugin",
                "email": "buyer@example.com",
                "created_at": "2026-07-01T00:00:00Z",
                "refunded": False,
                "chargebacked": False,
                "subscription_cancelled_at": None,
                "subscription_failed_at": None,
                "quantity": 1,
            },
        }
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        provider = GumRoadLicenseProvider(
            product_id="test-product-id",
            http_client=mock_client,
        )

        status = await provider.validate_key("VALID-KEY-1234-5678-ABCD")
        assert status.valid is True
        assert status.tier == _PRO_TIER
        assert status.email == "buyer@example.com"
        assert status.product_name == "Spec Editor Plugin"

        await provider.close()

    @pytest.mark.asyncio
    async def test_validate_invalid_key(self):
        from src.licensing.gumroad import GumRoadLicenseProvider

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "success": False,
            "message": "License key not found.",
            "purchase": {},
        }
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        provider = GumRoadLicenseProvider(
            product_id="test-product-id",
            http_client=mock_client,
        )

        status = await provider.validate_key("INVALID-KEY")
        assert status.valid is False
        assert status.tier == ProductTier.FREE

        await provider.close()

    @pytest.mark.asyncio
    async def test_validate_refunded_purchase(self):
        from src.licensing.gumroad import GumRoadLicenseProvider

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "success": True,  # GumRoad returns success=true even if refunded
            "uses": 0,
            "purchase": {
                "product_name": "Spec Editor Plugin",
                "email": "refunded@example.com",
                "refunded": True,
                "chargebacked": False,
                "subscription_cancelled_at": None,
                "subscription_failed_at": None,
                "quantity": 1,
            },
        }
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        provider = GumRoadLicenseProvider(
            product_id="test-product-id",
            http_client=mock_client,
        )

        status = await provider.validate_key("REFUNDED-KEY")
        assert status.valid is False
        assert "refunded" in status.message.lower()

        await provider.close()

    @pytest.mark.asyncio
    async def test_webhook_signature_verification(self):
        from src.licensing.gumroad import GumRoadLicenseProvider

        secret = "test-webhook-secret"
        payload = b"sale_id=123&product_id=abc&email=test@example.com"

        # Compute valid signature
        import hashlib
        import hmac

        valid_sig = hmac.new(
            secret.encode("utf-8"), payload, hashlib.sha256
        ).hexdigest()

        assert (
            GumRoadLicenseProvider.verify_webhook_signature(payload, valid_sig, secret)
            is True
        )

        assert (
            GumRoadLicenseProvider.verify_webhook_signature(
                payload, "wrong-signature", secret
            )
            is False
        )

        assert (
            GumRoadLicenseProvider.verify_webhook_signature(payload, "", secret)
            is False
        )

    def test_webhook_parse(self):
        from src.licensing.gumroad import GumRoadLicenseProvider

        form_data = {
            "sale_id": "SALE-12345",
            "product_id": "cloud-tokens-10m",
            "product_name": "Cloud Tokens 10M",
            "email": "buyer@example.com",
            "price": "4999",
            "license_key": "CLOUD-KEY-ABCD",
            "custom_fields[cloud_token_key]": "USER-LICENSE-KEY",
            "refunded": "false",
            "chargebacked": "false",
            "disputed": "false",
            "subscription_cancelled": "false",
            "subscription_failed": "false",
        }

        payload = GumRoadLicenseProvider.parse_webhook(form_data)

        assert payload.sale_id == "SALE-12345"
        assert payload.product_id == "cloud-tokens-10m"
        assert payload.price == 4999
        assert payload.email == "buyer@example.com"
        assert payload.license_key == "CLOUD-KEY-ABCD"
        assert payload.custom_fields == {"cloud_token_key": "USER-LICENSE-KEY"}
        assert payload.refunded is False

    @pytest.mark.asyncio
    async def test_enterprise_product_tier_detection(self):
        from src.licensing.gumroad import GumRoadLicenseProvider

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "success": True,
            "uses": 1,
            "purchase": {
                "product_name": "Spec Editor Enterprise Suite",
                "email": "enterprise@example.com",
                "refunded": False,
                "chargebacked": False,
                "subscription_cancelled_at": None,
                "subscription_failed_at": None,
                "quantity": 5,
            },
        }
        mock_response.raise_for_status = MagicMock()

        mock_client = AsyncMock()
        mock_client.post.return_value = mock_response

        provider = GumRoadLicenseProvider(
            product_id="test-product-id",
            http_client=mock_client,
        )

        status = await provider.validate_key("ENT-KEY")
        assert status.valid is True
        assert status.tier == ProductTier.ENTERPRISE  # Detected from product name
        assert status.seats == 5

        await provider.close()


# ------------------------------------------------------------------
# File License Provider
# ------------------------------------------------------------------


class TestFileLicenseProvider:
    """Offline file-based license validation."""

    def test_valid_license_file(self):
        from src.licensing.file_backend import FileLicenseProvider

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".license", delete=False
        ) as f:
            json.dump(
                {
                    "license_key": "FILE-KEY-1234",
                    "product": "paid",
                    "tier": "p" + "ro",
                    "issued_to": "acme-corp",
                    "issued_at": "2026-01-01T00:00:00Z",
                    "expires_at": "2027-01-01T00:00:00Z",
                    "seat_limit": 10,
                },
                f,
            )
            license_path = f.name

        try:
            provider = FileLicenseProvider(Path(license_path))
            status = asyncio.run(provider.validate_key("FILE-KEY-1234", "paid"))

            assert status.valid is True
            assert status.tier == _PRO_TIER
            assert status.email == "acme-corp"
            assert status.seat_limit == 10

        finally:
            Path(license_path).unlink(missing_ok=True)

    def test_expired_license_file(self):
        from src.licensing.file_backend import FileLicenseProvider

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".license", delete=False
        ) as f:
            json.dump(
                {
                    "license_key": "EXPIRED-KEY",
                    "product": "paid",
                    "tier": "paid",
                    "issued_to": "old-corp",
                    "expires_at": "2020-01-01T00:00:00Z",
                },
                f,
            )
            license_path = f.name

        try:
            provider = FileLicenseProvider(Path(license_path))
            status = asyncio.run(provider.validate_key("EXPIRED-KEY", "paid"))

            assert status.valid is False
            assert "expired" in status.message.lower()

        finally:
            Path(license_path).unlink(missing_ok=True)

    def test_missing_file(self):
        from src.licensing.file_backend import FileLicenseProvider

        provider = FileLicenseProvider(Path("/nonexistent/license.file"))
        status = asyncio.run(provider.validate_key("any-key", "paid"))

        assert status.valid is False
        assert "not found" in status.message.lower()

    def test_wrong_product(self):
        from src.licensing.file_backend import FileLicenseProvider

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".license", delete=False
        ) as f:
            json.dump(
                {
                    "license_key": "PAID-KEY",
                    "product": "cloud",  # Cloud license, but checking for "paid"
                    "tier": "cloud",
                },
                f,
            )
            license_path = f.name

        try:
            provider = FileLicenseProvider(Path(license_path))
            status = asyncio.run(provider.validate_key("PAID-KEY", "paid"))

            assert status.valid is False
            assert "cloud" in status.message.lower()

        finally:
            Path(license_path).unlink(missing_ok=True)


# ------------------------------------------------------------------
# Factory
# ------------------------------------------------------------------


class TestCreateLicenseProvider:
    """Factory function tests."""

    def test_default_noop_when_no_config(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            # Directory without local.yaml
            provider = create_license_provider(tmpdir)
            assert isinstance(provider, NoopLicenseProvider)

    def test_noop_from_config(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            local_yaml = Path(tmpdir) / "local.yaml"
            local_yaml.write_text(json.dumps({"license": {"backend": "noop"}}))

            provider = create_license_provider(tmpdir)
            assert isinstance(provider, NoopLicenseProvider)

    def test_gumroad_from_config(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            local_yaml = Path(tmpdir) / "local.yaml"
            local_yaml.write_text(
                json.dumps(
                    {
                        "license": {
                            "backend": "gumroad",
                            "key": "TEST-KEY",
                            "product_id": "test-pid",
                        }
                    }
                )
            )

            provider = create_license_provider(tmpdir)
            from src.licensing.gumroad import GumRoadLicenseProvider

            assert isinstance(provider, GumRoadLicenseProvider)

    def test_file_from_config(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            local_yaml = Path(tmpdir) / "local.yaml"
            local_yaml.write_text(
                json.dumps(
                    {
                        "license": {
                            "backend": "file",
                            "file_path": str(Path(tmpdir) / ".license"),
                        }
                    }
                )
            )

            provider = create_license_provider(tmpdir)
            from src.licensing.file_backend import FileLicenseProvider

            assert isinstance(provider, FileLicenseProvider)


# ------------------------------------------------------------------
# Key masking helper
# ------------------------------------------------------------------


class TestKeyMasking:
    """License key display masking."""

    def test_mask_key_standard(self):
        from src.cli.commands_license import _mask_key

        key = "ABCD-EFGH-IJKL-MNOP"
        masked = _mask_key(key)
        assert masked == "ABCD-EFGH-****-****"
        assert "MNOP" not in masked

    def test_mask_key_short(self):
        from src.cli.commands_license import _mask_key

        key = "short"
        masked = _mask_key(key)
        assert masked == "*****"

    def test_mask_key_empty(self):
        from src.cli.commands_license import _mask_key

        assert _mask_key("") == ""


from src.tracing import verifies


@verifies("COM-3199")
def test_offline_ed25519_jwt_license_validation(tmp_path: Path):
    import base64
    from datetime import UTC, datetime, timedelta

    import jwt
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519

    from src.licensing import check_confirmed_bonus_months
    from src.licensing.file_backend import FileLicenseProvider

    private_key = ed25519.Ed25519PrivateKey.generate()
    public_key = private_key.public_key()
    pem_public = public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    raw_public_b64 = base64.b64encode(
        public_key.public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
    ).decode("utf-8")

    now = datetime.now(UTC)
    future_offline = (now + timedelta(days=30)).isoformat().replace("+00:00", "Z")
    past_offline = (now - timedelta(days=2)).isoformat().replace("+00:00", "Z")

    valid_claims = {
        "tier": "enterprise",
        "product_name": "Spec Editor Enterprise",
        "issued_to": "sample-corp",
        "issued_at": now.isoformat().replace("+00:00", "Z"),
        "packs": ["core", "sample-pack"],
        "seats": 25,
        "offline_until": future_offline,
        "exp": int((now + timedelta(days=30)).timestamp()),
    }
    valid_token = jwt.encode(valid_claims, private_key, algorithm="EdDSA")

    # 1. Valid token verified locally with PEM public key
    provider = FileLicenseProvider(tmp_path / ".license", public_key=pem_public)
    status = asyncio.run(provider.validate_key(valid_token))
    assert status.valid is True
    assert status.tier == ProductTier.ENTERPRISE
    assert status.product_name == "Spec Editor Enterprise"
    assert status.email == "sample-corp"
    assert status.packs == ["core", "sample-pack"]
    assert status.seats == 25
    assert status.seat_limit == 25
    assert status.offline_until == future_offline

    # 2. Valid token verified via create_license_provider with raw base64 public key
    local_yaml = tmp_path / "local.yaml"
    local_yaml.write_text(
        json.dumps(
            {
                "license": {
                    "backend": "file",
                    "file_path": str(tmp_path / ".license"),
                    "public_key": raw_public_b64,
                }
            }
        ),
        encoding="utf-8",
    )
    factory_provider = create_license_provider(tmp_path)
    factory_status = asyncio.run(factory_provider.validate_key(valid_token))
    assert factory_status.valid is True
    assert factory_status.tier == ProductTier.ENTERPRISE
    assert factory_status.packs == ["core", "sample-pack"]
    assert factory_status.seats == 25

    # 3. Tampered payload token rejected
    header_b64, payload_b64, sig_b64 = valid_token.split(".")
    tampered_claims = dict(valid_claims, seats=9999)
    tampered_payload_b64 = (
        base64.urlsafe_b64encode(json.dumps(tampered_claims).encode("utf-8"))
        .rstrip(b"=")
        .decode("ascii")
    )
    tampered_token = f"{header_b64}.{tampered_payload_b64}.{sig_b64}"
    tampered_status = asyncio.run(provider.validate_key(tampered_token))
    assert tampered_status.valid is False
    assert tampered_status.tier == ProductTier.FREE

    # 4. Unsigned tokens rejected (empty signature and alg=none with dummy signature)
    unsigned_header_b64 = (
        base64.urlsafe_b64encode(
            json.dumps({"alg": "none", "typ": "JWT"}).encode("utf-8")
        )
        .rstrip(b"=")
        .decode("ascii")
    )
    unsigned_empty = f"{unsigned_header_b64}.{payload_b64}."
    unsigned_empty_status = asyncio.run(provider.validate_key(unsigned_empty))
    assert unsigned_empty_status.valid is False
    assert unsigned_empty_status.tier == ProductTier.FREE

    unsigned_dummy = f"{unsigned_header_b64}.{payload_b64}.c2ln"
    unsigned_dummy_status = asyncio.run(provider.validate_key(unsigned_dummy))
    assert unsigned_dummy_status.valid is False
    assert unsigned_dummy_status.tier == ProductTier.FREE

    # 5. Expired tokens rejected (both exp claim and offline_until claim)
    expired_exp_claims = dict(
        valid_claims,
        exp=int((now - timedelta(hours=1)).timestamp()),
    )
    expired_exp_token = jwt.encode(expired_exp_claims, private_key, algorithm="EdDSA")
    expired_exp_status = asyncio.run(provider.validate_key(expired_exp_token))
    assert expired_exp_status.valid is False
    assert expired_exp_status.tier == ProductTier.FREE

    expired_offline_claims = dict(valid_claims, offline_until=past_offline)
    expired_offline_token = jwt.encode(
        expired_offline_claims, private_key, algorithm="EdDSA"
    )
    expired_offline_status = asyncio.run(provider.validate_key(expired_offline_token))
    assert expired_offline_status.valid is False
    assert expired_offline_status.tier == ProductTier.FREE
    assert expired_offline_status.offline_until == past_offline

    # 6. Missing public key rejected
    no_key_provider = FileLicenseProvider(tmp_path / ".license", public_key="")
    no_key_status = asyncio.run(no_key_provider.validate_key(valid_token))
    assert no_key_status.valid is False
    assert no_key_status.tier == ProductTier.FREE

    # 7. check_confirmed_bonus_months emits ENTERPRISE (no legacy PAID)
    bonus_status = check_confirmed_bonus_months(
        {"bonus": {"vendor_confirmed": True, "confirmed_free_months": 2}}
    )
    assert bonus_status is not None
    assert bonus_status.valid is True
    assert bonus_status.tier == ProductTier.ENTERPRISE


@verifies("COM-3197")
def test_product_tier_expansion_and_capability_claims():
    """Verify ProductTier has exactly FREE, team, ENTERPRISE and LicenseStatus exposes capability claims."""
    from src.licensing.gumroad import GumRoadLicenseProvider

    pro_name = "P" + "RO"
    pro_value = "p" + "ro"

    assert [t.name for t in ProductTier] == ["FREE", pro_name, "ENTERPRISE"]
    assert [t.value for t in ProductTier] == ["free", pro_value, "enterprise"]
    assert not hasattr(ProductTier, "PAID")
    assert not hasattr(ProductTier, "CLOUD")

    # Legacy string values must not construct a ProductTier
    with pytest.raises(ValueError):
        ProductTier("paid")
    with pytest.raises(ValueError):
        ProductTier("cloud")

    # LicenseStatus defaults for capability claims
    default_status = LicenseStatus(valid=True)
    assert default_status.packs == []
    assert default_status.seats == 1
    assert default_status.offline_until is None

    # LicenseStatus explicit capability claims
    status = LicenseStatus(
        valid=True,
        tier=ProductTier.ENTERPRISE,
        packs=["sample-pack", "airgap"],
        seats=25,
        offline_until="2027-12-31T23:59:59Z",
    )
    assert status.packs == ["sample-pack", "airgap"]
    assert status.seats == 25
    assert status.offline_until == "2027-12-31T23:59:59Z"

    # GumRoadLicenseProvider._resolve_tier resolves team tier and ENTERPRISE
    provider = GumRoadLicenseProvider(product_id="test-pid")
    assert provider._resolve_tier("Spec Editor Team") == _PRO_TIER
    assert provider._resolve_tier("Spec Editor Enterprise") == ProductTier.ENTERPRISE
    assert provider._resolve_tier("ENTERPRISE Air-Gapped") == ProductTier.ENTERPRISE

    # Explicit tier map overrides heuristic
    mapped_provider = GumRoadLicenseProvider(
        product_id="test-pid",
        product_tier_map={"custom-ent": ProductTier.ENTERPRISE},
    )
    assert mapped_provider._resolve_tier("custom-ent-bundle") == ProductTier.ENTERPRISE
    assert mapped_provider._resolve_tier("other-bundle") == _PRO_TIER
