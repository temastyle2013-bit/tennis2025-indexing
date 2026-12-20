"""Pure archive deduplication. No network, no quota calls, no clocks."""
import json
import re
from pathlib import Path

BASE = "https://tennis2025.ru/"
PREFIX = "accepted-ended:"
CHANNELS = {"google", "yandex", "indexnow"}


def is_ended(fp):
    return isinstance(fp, str) and re.fullmatch(r"ended:[0-9a-f]{64}", fp) is not None


def _key(channel, url, fp):
    if channel not in CHANNELS:
        raise ValueError("Unknown channel")
    if not isinstance(url, str) or not url.startswith(BASE) or url == BASE or not is_ended(fp):
        return None
    return f"{PREFIX}{channel}:{url}:{fp}"


def remember(history, channel, url, fp):
    key = _key(channel, url, fp)
    if key is not None:
        history[key] = fp


def repeat(history, channel, url, current, candidate):
    # Never suppress a transition from upcoming/live to ended, even if an old
    # ended fingerprint is known. Non-archive phases keep existing rules.
    if not is_ended(current) or not is_ended(candidate):
        return False
    return history.get(_key(channel, url, candidate)) == candidate


def seed_google(state):
    history = state.setdefault("accepted_ended", {})
    for mapping in (state.get("pages", {}), state.get("previous_ended", {})):
        for url, fp in mapping.items():
            remember(history, "google", url, fp)
    return history


def seed_yandex(state):
    # Preserve the flat string-to-string state schema. History keys cannot be URLs.
    for url, fp in list(state.items()):
        if url.startswith("indexnow:"):
            remember(state, "indexnow", url[len("indexnow:"):], fp)
        elif url.startswith(BASE):
            remember(state, "yandex", url, fp)
    return state


def seed_from_evidence(history, channel, audit_path="render_audit.json", seed_path="archive_history_seed.json"):
    """Merge only channel-specific accepted events, not inspection or pending rows.

    Invalid/missing evidence is reported to caller; existing state remains intact.
    The seed file must be generated from verified committed state/API audit.
    """
    warnings = []
    for path, is_seed in ((seed_path, True), (audit_path, False)):
        try:
            rows = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(rows, list):
                raise ValueError("expected a list")
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError("invalid evidence row")
                if is_seed:
                    if row.get("channel") == channel:
                        remember(history, channel, row.get("url"), row.get("fingerprint"))
                    continue
                if channel == "google":
                    engine, field, code, rev = "google", "http", 200, "google"
                elif channel == "yandex":
                    engine, field, code, rev = "yandex", "http", 202, "yandex"
                else:
                    # No IndexNow archive backfill from Render unless the journal
                    # explicitly proves the IndexNow request and its exact revision.
                    continue
                for item in row.get("engines", []):
                    if (item.get("engine") == engine and item.get("api_acceptance") == "confirmed"
                            and code in item.get(field, [])):
                        remember(history, channel, row.get("url"), row.get("revision", {}).get(rev))
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            warnings.append(f"{path}: {type(exc).__name__}")
    return warnings
