"""Tests for the OpenSpec capability spec and pending-change importer."""

from pathlib import Path

import pytest

from src.config._data_path import data_path
from src.ingestion.openspec_import import import_openspec, import_openspec_changes
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

METHODOLOGY_PATH = SAMPLE_METHODOLOGY_PATH


@pytest.fixture(autouse=True)
def _methodology_in_project(tmp_path: Path) -> None:
    (tmp_path / "methodology.yaml").write_text(
        METHODOLOGY_PATH.read_text(encoding="utf-8"), encoding="utf-8"
    )


AUTH_SPEC = """\
# Auth Specification

## Purpose

Authenticate users and manage session tokens.

## Requirements

### Requirement: User Login
The system SHALL authenticate users with email and password.

#### Scenario: Valid credentials
- **GIVEN** a registered user
- **WHEN** valid credentials are submitted
- **THEN** an access token is issued

#### Scenario: Invalid password
- **GIVEN** a registered user
- **WHEN** an invalid password is submitted
- **THEN** the system returns 401

### Requirement: Token Refresh
The system MUST allow refreshing an expired access token.

#### Scenario: Valid refresh token
- **GIVEN** an expired access token and valid refresh token
- **WHEN** refresh is requested
- **THEN** a new access token is returned

### Requirement: Session Logout
The system SHALL invalidate the session on logout.

#### Scenario: Active session logout
- **GIVEN** an active session
- **WHEN** the user logs out
- **THEN** subsequent requests with that token are rejected
"""

BILLING_SPEC = """\
# Billing Specification

## Purpose

Create invoices and record customer payments.

## Requirements

### Requirement: Invoice Creation
The system SHALL create a draft invoice for every completed order.

#### Scenario: Standard order
- **GIVEN** a completed order
- **WHEN** invoicing runs
- **THEN** a draft invoice is saved

#### Scenario: Zero-amount order
- **GIVEN** a zero-amount order
- **WHEN** invoicing runs
- **THEN** an invoice with zero total is saved

### Requirement: Payment Capture
The system MUST record payment status after gateway confirmation.

#### Scenario: Successful charge
- **GIVEN** an unpaid invoice
- **WHEN** the payment gateway confirms capture
- **THEN** the invoice is marked paid

#### Scenario: Declined charge
- **GIVEN** an unpaid invoice
- **WHEN** the payment gateway declines capture
- **THEN** the invoice remains unpaid
"""


def _write_fixture_openspec(base_dir: Path) -> Path:
    openspec_dir = base_dir / "openspec"
    auth_dir = openspec_dir / "specs" / "auth"
    billing_dir = openspec_dir / "specs" / "billing"
    auth_dir.mkdir(parents=True)
    billing_dir.mkdir(parents=True)
    (auth_dir / "spec.md").write_text(AUTH_SPEC, encoding="utf-8")
    (billing_dir / "spec.md").write_text(BILLING_SPEC, encoding="utf-8")
    return openspec_dir


@verifies("COM-3103")
def test_openspec_import_and_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = FilesystemStorage(tmp_path)
    openspec_dir = _write_fixture_openspec(tmp_path)

    first = import_openspec(storage, openspec_dir)

    assert first.capabilities_read == 2
    assert first.requirements_read == 5
    assert first.scenarios_read == 8
    assert len(first.created_capabilities) == 2
    assert len(first.created_requirements) == 5
    assert len(first.created) == 7
    assert first.updated == []
    assert first.unchanged == []
    assert first.disappeared == []

    parents = [storage.read_element(cid) for cid in first.created_capabilities]
    children = [storage.read_element(rid) for rid in first.created_requirements]

    parent_by_title = {p.title: p for p in parents}
    assert set(parent_by_title.keys()) == {"auth", "billing"}
    assert "Authenticate users" in parent_by_title["auth"].content
    assert "Create invoices" in parent_by_title["billing"].content

    total_criteria = 0
    for el in parents + children:
        assert el.status == ElementStatus.DRAFT
        assert el.status != ElementStatus.CONFIRMED
        assert el.provenance is not None
        assert el.provenance.source.startswith("openspec/specs/")
        assert ":" in el.provenance.source
        line_str = el.provenance.source.rsplit(":", 1)[1]
        assert int(line_str) > 0

    for child in children:
        assert child.parent in first.created_capabilities
        criteria = child.attributes.get("acceptance") or []
        total_criteria += len(criteria)
        assert len(criteria) >= 1
    assert total_criteria == 8

    write_calls: list[str] = []
    orig_write = storage.write_element

    def _spy_write(*args, **kwargs):
        write_calls.append("write")
        return orig_write(*args, **kwargs)

    monkeypatch.setattr(storage, "write_element", _spy_write)

    second = import_openspec(storage, openspec_dir)

    assert second.created == []
    assert second.updated == []
    assert len(second.unchanged) == 5
    assert second.disappeared == []
    assert write_calls == []


@verifies("COM-3103")
def test_openspec_reimport_edit_and_removed(tmp_path: Path) -> None:
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="COM-900",
            aspect="modules",
            element_type="component",
            title="Manual Component",
            content="Hand-authored requirement.",
            status=ElementStatus.DRAFT,
        )
    )

    openspec_dir = _write_fixture_openspec(tmp_path)
    first = import_openspec(storage, openspec_dir)

    token_refresh_id = first.imported_by_key[("auth", "Token Refresh")]
    logout_id = first.imported_by_key[("auth", "Session Logout")]

    edited_auth = """\
# Auth Specification

## Purpose

Authenticate users and manage session tokens.

## Requirements

### Requirement: User Login
The system SHALL authenticate users with email and password.

#### Scenario: Valid credentials
- **GIVEN** a registered user
- **WHEN** valid credentials are submitted
- **THEN** an access token is issued

#### Scenario: Invalid password
- **GIVEN** a registered user
- **WHEN** an invalid password is submitted
- **THEN** the system returns 401

### Requirement: Token Refresh
The system MUST rotate refresh tokens on every refresh request.

#### Scenario: Valid refresh token
- **GIVEN** an expired access token and valid refresh token
- **WHEN** refresh is requested
- **THEN** a new access token and rotated refresh token are returned
"""
    (openspec_dir / "specs" / "auth" / "spec.md").write_text(
        edited_auth, encoding="utf-8"
    )

    second = import_openspec(storage, openspec_dir)

    assert second.created == []
    assert second.updated == [token_refresh_id]
    assert second.disappeared == [logout_id]
    assert len(second.unchanged) == 3

    updated_el = storage.read_element(token_refresh_id)
    assert "rotate refresh tokens" in updated_el.content

    removed_el = storage.read_element(logout_id)
    assert removed_el.title == "Session Logout"

    manual_el = storage.read_element("COM-900")
    assert manual_el.title == "Manual Component"
    assert manual_el.content == "Hand-authored requirement."


@verifies("COM-3104")
def test_openspec_change_folder_source(tmp_path: Path) -> None:
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="SRC-900",
            aspect="sources",
            element_type="source",
            title="Manual Source",
            content="Manually created source.",
            status=ElementStatus.DRAFT,
        )
    )

    openspec_dir = _write_fixture_openspec(tmp_path)
    first = import_openspec(storage, openspec_dir)
    token_refresh_id = first.imported_by_key[("auth", "Token Refresh")]

    change_dir = openspec_dir / "changes" / "harden-auth"
    (change_dir / "specs" / "auth").mkdir(parents=True)
    (change_dir / "proposal.md").write_text(
        "# Harden Authentication\n\nRotate refresh tokens and add MFA enforcement.\n",
        encoding="utf-8",
    )
    (change_dir / "tasks.md").write_text(
        "- [ ] Rotate refresh tokens\n- [ ] Add MFA check\n",
        encoding="utf-8",
    )
    (change_dir / "specs" / "auth" / "spec.md").write_text(
        """\
## ADDED Requirements

### Requirement: MFA Verification
The system SHALL require a second factor for admin logins.

#### Scenario: Admin login
- **GIVEN** an admin user
- **WHEN** password login succeeds
- **THEN** the system prompts for a TOTP code

## MODIFIED Requirements

### Requirement: Token Refresh
The system MUST rotate refresh tokens on every refresh and revoke reused tokens.
""",
        encoding="utf-8",
    )

    created_sources = import_openspec_changes(
        storage, openspec_dir, first.imported_by_key
    )
    assert len(created_sources) == 1

    src = storage.read_element(created_sources[0])
    assert src.aspect == "sources"
    assert src.element_type == "source"
    assert src.status == ElementStatus.DRAFT
    assert src.status != ElementStatus.CONFIRMED
    assert src.provenance is not None
    assert src.provenance.source == "openspec/changes/harden-auth"
    assert "Rotate refresh tokens and add MFA enforcement." in src.content
    assert "## ADDED Requirements" in src.content
    assert "## MODIFIED Requirements" in src.content
    assert token_refresh_id in src.content
    affects_targets = [entry.target for entry in src.relationships.get("affects", [])]
    assert token_refresh_id in affects_targets

    # Repeat unchanged -> left alone
    repeat = import_openspec_changes(storage, openspec_dir, first.imported_by_key)
    assert repeat == []

    # Edit proposal -> updates same source in place
    (change_dir / "proposal.md").write_text(
        "# Harden Authentication\n\nUpdated proposal: enforce hardware keys too.\n",
        encoding="utf-8",
    )
    updated_sources = import_openspec_changes(
        storage, openspec_dir, first.imported_by_key
    )
    assert updated_sources == created_sources
    updated_src = storage.read_element(created_sources[0])
    assert "enforce hardware keys too" in updated_src.content

    # Manual source untouched
    manual_src = storage.read_element("SRC-900")
    assert manual_src.content == "Manually created source."
