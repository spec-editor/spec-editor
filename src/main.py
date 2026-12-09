"""CLI entry point — spec-editor."""

from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from rich.console import Console

from src.tracing import implements, implements_module

implements_module(
    "COM-1371", note="the CLI group callback is `cli` in src/cli/commands.py:"
)


load_dotenv()  # load .env with API keys

from src.cli.commands import cli as commands_cli
from src.config import get_logger
from src.config.settings import Settings
from src.storage.filesystem import FilesystemStorage, shared_storage

console = Console()
logger = get_logger(__name__)


# before any subcommand runs a traced call it binds the
# process project through `bind_from_args_or_env` (which calls
# `bind_process_project`).
# An unbound emit is refused, never falls back to a `project_path` (REQ-010).
cli = commands_cli


async def _sync_channels(project_path: Path, direction: str = "in") -> None:
    """Pull from / push to external channels (Planka, Jira, Trello, etc.).

    Called before and after each run.  Reads channel config from
    ``local.yaml`` → ``channels:`` section.

    Uses ``print()`` (not ``console.print()``) so output is captured
    by the ``_TeeWriter`` that mirrors stdout to the run log file.
    """
    local_yaml = project_path / "local.yaml"
    if not local_yaml.exists():
        return

    try:
        from src.config.layered_settings import read_project_settings

        config_data = read_project_settings(local_yaml.parent)
        channels_list = config_data.get("channels", [])
    except Exception:
        return

    if not channels_list:
        return

    from src.channels import create_channel
    from src.channels.models import ChannelConfig

    label = "PULL" if direction == "in" else "PUSH"
    synced = 0
    errors: list[str] = []

    for raw in channels_list:
        if not raw.get("enabled", True):
            continue

        channel_type = raw.get("type", "unknown")
        channel_name = raw.get("name", "")
        channel_id = f"{channel_type}:{channel_name}" if channel_name else channel_type

        try:
            cfg = ChannelConfig(**raw)
            channel = create_channel(cfg)
            if channel is None:
                continue

            if direction == "in":
                # PULL: Planka cards → spec-editor elements
                created, updated = await _pull_cards_to_elements(
                    project_path, channel, cfg, channel_id
                )
                if created or updated:
                    print(f"[ch:{channel_id}] PULL: {created} new, {updated} updated")
                synced += 1
            else:
                # PUSH: spec-editor elements → Planka cards
                created, updated = await _push_elements_to_cards(
                    project_path, channel, cfg, channel_id
                )
                if created or updated:
                    print(f"[ch:{channel_id}] PUSH: {created} new, {updated} updated")
                synced += 1

        except Exception as exc:
            errors.append(f"{channel_id}: {exc}")

    if synced > 0 and not errors:
        print(f"Channels {label}: {synced} synced")
    elif errors:
        print(f"Channel {label} errors: {'; '.join(errors[:3])}")


# ═══════════════════════════════════════════════════════════════════
# Bidirectional sync helpers
# ═══════════════════════════════════════════════════════════════════

_TRACKER_ID_KEY = "_tracker_ids"  # element metadata: {channel_type: card_id}


def _get_tracker_id(el: Any, channel_id: str) -> str:
    """Extract Planka card ID from element tags (format: tracker:{channel}:{id})."""
    prefix = f"tracker:{channel_id}:"
    for tag in el.tags or []:
        if tag.startswith(prefix):
            return tag[len(prefix) :]
    return ""


def _set_tracker_id(storage: Any, el_id: str, channel_id: str, card_id: str) -> None:
    """Store Planka card ID as a tag on the element."""
    el = storage.read_element(el_id)
    prefix = f"tracker:{channel_id}:"
    new_tags = [t for t in (el.tags or []) if not t.startswith(prefix)]
    new_tags.append(f"{prefix}{card_id}")
    el.tags = new_tags
    storage.write_element(el)


@implements("COM-702")
async def _pull_cards_to_elements(
    project_path: Path,
    channel: Any,
    cfg: Any,
    channel_id: str,
) -> tuple[int, int]:
    """Pull Planka cards → create/update spec-editor elements.



    - New cards → create DRAFT SRC elements
    - Existing cards newer than element → update element title/status
    - Stores card ID in element metadata for dedup.

    Returns (created, updated) counts.
    """
    if cfg.kind.value != "tracker":
        return 0, 0

    cards = await channel.pull()
    if not cards:
        return 0, 0

    from src.storage.models import Element, ElementStatus

    storage: FilesystemStorage = shared_storage(project_path)
    all_elements = storage.list_all()
    el_by_tracker_id: dict[str, Any] = {}
    for el in all_elements:
        cid = _get_tracker_id(el, channel_id)
        if cid:
            el_by_tracker_id[cid] = el

    status_map = cfg.mapping.get("status", {})  # lane_name → element_status
    created = 0
    updated = 0

    for card in cards:
        card_id = card.id
        card_title = card.title
        card_status = card.status  # lane name

        if card_id in el_by_tracker_id:
            # Card already linked — check if newer
            existing = el_by_tracker_id[card_id]
            el_mtime = _get_element_mtime(project_path, existing.id)
            card_mtime = _parse_planka_time(card.raw.get("updatedAt", ""))

            if card_mtime and el_mtime and card_mtime > el_mtime:
                # Card is newer — update element
                new_status = status_map.get(card_status, "draft")
                full_el = storage.read_element(existing.id)
                full_el.title = card_title
                full_el.status = ElementStatus(new_status)
                storage.write_element(
                    full_el,
                    actor=f"planka:{channel_id}",
                    run_id=f"rule:planka_pull:{channel_id}",
                )
                updated += 1
        else:
            # New card — create SRC element
            new_status = status_map.get(card_status, "draft")
            el_id = f"SRC-PL-{card_id[-8:]}"  # short unique ID
            content = card.description or card_title
            storage.write_element(
                Element(
                    id=el_id,
                    aspect="sources",
                    element_type="source",
                    title=card_title,
                    content=content,
                    status=ElementStatus(new_status),
                    tags=[f"tracker:{channel_id}:{card_id}"],
                ),
                actor=f"planka:{channel_id}",
                run_id=f"rule:planka_pull:{channel_id}",
            )
            created += 1

    return created, updated


async def _push_elements_to_cards(
    project_path: Path,
    channel: Any,
    cfg: Any,
    channel_id: str,
) -> tuple[int, int]:
    """Push spec-editor elements → create/update Planka cards.

    - Elements without linked card → create in Backlog lane
    - Elements newer than linked card → update card title/lane
    - Compares mtime for conflict resolution.

    Returns (created, updated) counts.
    """
    if cfg.kind.value != "tracker":
        return 0, 0

    storage: FilesystemStorage = shared_storage(project_path)
    elements = storage.list_all()
    if not elements:
        return 0, 0

    # Get existing cards for dedup
    cards = await channel.pull()
    card_by_title = {c.title.lower(): c for c in cards if c.title}

    status_map = cfg.mapping.get("status", {})
    reverse_map = {v: k for k, v in status_map.items()}  # element_status → lane

    token = cfg.config.get("token", "")
    board_id = cfg.config.get("board_id", "")
    url = cfg.config.get("url", "").rstrip("/")
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    import aiohttp

    # Pre-fetch lanes for efficiency
    lane_by_name: dict[str, str] = {}
    async with aiohttp.ClientSession() as s:
        board_url = f"{url}/api/boards/{board_id}?with=lists"
        async with s.get(board_url, headers=headers) as r:
            if r.status == 200:
                data = await r.json()
                for lst in data.get("included", {}).get("lists", []):
                    name = lst.get("name", "")
                    if name:
                        lane_by_name[name.lower()] = lst["id"]

    created = 0
    updated = 0

    for el in elements[:50]:
        el_title = el.title or el.id
        el_status = (
            (el.status.value if hasattr(el.status, "value") else str(el.status))
            if el.status
            else "draft"
        )
        linked_card_id = _get_tracker_id(el, channel_id)

        # Find matching card: by linked ID first, then by title
        card = None
        if linked_card_id:
            for c in cards:
                if c.id == linked_card_id:
                    card = c
                    break
        if card is None:
            card = card_by_title.get(el_title.lower())

        if card:
            # Card exists — update if element is newer
            el_mtime = _get_element_mtime(project_path, el.id)
            card_mtime = _parse_planka_time(card.raw.get("updatedAt", ""))

            if (not card_mtime) or (el_mtime and el_mtime > card_mtime):
                target_lane = reverse_map.get(el_status, "")
                lane_id = (
                    lane_by_name.get((target_lane or "").lower(), "")
                    if target_lane
                    else ""
                )
                el_content = getattr(el, "content", "") or ""
                desc = f"**{el.id}** | {el.aspect} | {el_status}\n\n{el_content[:500]}"
                if lane_id and card.status != target_lane:
                    async with aiohttp.ClientSession() as s2:
                        move_url = f"{url}/api/cards/{card.id}"
                        async with s2.patch(
                            move_url,
                            headers=headers,
                            json={"listId": lane_id, "description": desc},
                        ) as resp:
                            if resp.status in (200, 204):
                                updated += 1
                elif desc:
                    # Update description even if lane hasn't changed
                    async with aiohttp.ClientSession() as s2:
                        patch_url = f"{url}/api/cards/{card.id}"
                        async with s2.patch(
                            patch_url, headers=headers, json={"description": desc}
                        ) as resp:
                            if resp.status in (200, 204):
                                pass  # description updated
                # Store card ID on element for future dedup
                if not linked_card_id:
                    _set_tracker_id(storage, el.id, channel_id, card.id)
        else:
            # No card — create in Backlog
            lane_name = "Backlog"
            lane_id = lane_by_name.get(lane_name.lower(), "")
            if not lane_id and lane_by_name:
                lane_id = list(lane_by_name.values())[0]

            if lane_id:
                async with aiohttp.ClientSession() as s2:
                    create_url = f"{url}/api/lists/{lane_id}/cards"
                    # Build description: element content (first 500 chars) + metadata
                    el_content = getattr(el, "content", "") or ""
                    desc = (
                        f"**{el.id}** | {el.aspect} | {el_status}\n\n{el_content[:500]}"
                    )
                    payload = {
                        "name": el_title[:200],
                        "type": "project",
                        "position": 1,
                        "description": desc,
                    }
                    async with s2.post(
                        create_url, headers=headers, json=payload
                    ) as resp:
                        if resp.status in (200, 201):
                            data = await resp.json()
                            new_card_id = data.get("item", {}).get("id", "")
                            if new_card_id:
                                _set_tracker_id(storage, el.id, channel_id, new_card_id)
                            created += 1

    return created, updated


def _get_element_mtime(project_path: Path, element_id: str) -> float | None:
    """Get modification time of an element's .md file."""
    md_file = project_path / "aspects" / "sources" / f"{element_id}.md"
    if not md_file.exists():
        # Search recursively
        for f in project_path.rglob(f"{element_id}.md"):
            return f.stat().st_mtime
        return None
    return md_file.stat().st_mtime


def _parse_planka_time(ts: str) -> float | None:
    """Parse Planka ISO timestamp to Unix timestamp."""
    if not ts:
        return None
    try:
        from datetime import datetime

        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.timestamp()
    except (ValueError, TypeError):
        return None


# ── License check ───────────────────────────────────────────────────


@implements("COM-642")
def _auto_detect_language(project_path: Path, settings: Settings) -> str:
    """Detect source document language and switch prompts accordingly."""
    source_dir = project_path / "source"
    if not source_dir.is_dir():
        return "en"
    # Sample up to 10KB from source files to detect language
    sample = ""
    for f in sorted(source_dir.glob("*.md")) + sorted(source_dir.glob("*.txt")):
        try:
            sample += f.read_text(encoding="utf-8")[:5000]
        except Exception:
            pass
        if len(sample) > 10000:
            break
    if not sample:
        return "en"
    # Count Cyrillic vs Latin characters (escaped ranges keep code ASCII-only)

    cyrillic = sum(
        1 for c in sample if "\u0410" <= c <= "\u044f" or c in "\u0401\u0451"
    )
    latin = sum(1 for c in sample if c.isalpha() and c.isascii())
    if cyrillic > latin * 0.3:  # >30% Cyrillic → Russian
        from src.agents.prompts import set_prompt_language

        set_prompt_language("ru")
        console.print(
            f"[dim]Language auto-detected: Russian "
            f"({cyrillic} cyrillic / {latin} latin chars)[/dim]"
        )
        return "ru"

    # TODO: Spanish (es) detection
    # Heuristic: ¿ ¡ ñ characters, high ratio of 'a'/'o' word endings
    # Requires: word-frequency analysis or langdetect library
    #
    # TODO: French (fr) detection
    # Heuristic: àâçèéêëîïôûù characters, articles le/la/les/des
    # Requires: word-frequency analysis or langdetect library
    #
    # TODO: German (de) detection
    # Heuristic: ß äöü umlauts, capitalised nouns, long compound words
    # Requires: word-frequency analysis or langdetect library
    #
    # For non-Russian Latin-script documents, prompts default to English.
    # To force a language: SPEC_EDITOR__PROMPT_LANGUAGE=ru|es|fr|de
    return "en"


if __name__ == "__main__":
    cli()
