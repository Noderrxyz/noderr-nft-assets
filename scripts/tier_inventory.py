#!/usr/bin/env python3
"""Build a four-tier reference table for the node tier artwork.

Inputs (all local files, no network access):

* ``--metadata``: testnet token metadata as JSON. Either a list of objects or
  an object with a ``tiers`` list. Each entry needs a tier name (``tier`` or
  ``name``) and an ``image`` URL.
* ``--captures``: optional JSON describing captured CDN responses. A list of
  objects (or an object with a ``captures`` list) holding ``url``, ``status``
  and ``body_file`` (path relative to the captures file).
* ``--artwork-dir``: directory with the tracked artwork (default: repo root).
* ``--commit``: optional commit sha the URLs are expected to be pinned to.

Every metadata URL is copied into the table exactly as supplied. For each
tier the pinned commit, the file path and the captured bytes are compared
with the tracked artwork. A tier with no capture is labelled ``unverified``.
The exit code is 0 only when all four tiers are ``verified``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent

# Tier order and tracked artwork, as documented in README.md.
TIERS: tuple[tuple[str, str], ...] = (
    ("Micro", "seed.webp"),
    ("Validator", "ring.webp"),
    ("Guardian", "sphere.webp"),
    ("Oracle", "nexus.webp"),
)

CDN_URL_RE = re.compile(
    r"^https://cdn\.jsdelivr\.net/gh/Noderrxyz/noderr-nft-assets@(?P<ref>[^/]+)/(?P<path>.+)$"
)
FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")

VERIFIED = "verified"
UNVERIFIED = "unverified"
MISMATCH = "mismatch"
MISSING = "missing"


class InputError(ValueError):
    """Raised when an input file cannot be read or has the wrong shape."""


@dataclass
class TierRow:
    tier: str
    expected_file: str
    url: str | None = None
    commit: str | None = None
    path: str | None = None
    commit_ok: bool | None = None
    path_ok: bool | None = None
    bytes_ok: bool | None = None
    http_status: int | None = None
    status: str = MISSING
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier,
            "expected_file": self.expected_file,
            "url": self.url,
            "commit": self.commit,
            "path": self.path,
            "commit_ok": self.commit_ok,
            "path_ok": self.path_ok,
            "bytes_ok": self.bytes_ok,
            "http_status": self.http_status,
            "status": self.status,
            "notes": list(self.notes),
        }


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise InputError(f"file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise InputError(f"invalid JSON in {path}: {exc}") from exc


def _entries(data: Any, key: str, source: Path) -> list[Any]:
    if isinstance(data, dict) and key in data:
        data = data[key]
    if not isinstance(data, list):
        raise InputError(f"{source}: expected a list or an object with a '{key}' list")
    return data


def load_metadata(path: Path) -> dict[str, dict[str, Any]]:
    """Return metadata entries keyed by lower-case tier name."""
    by_tier: dict[str, dict[str, Any]] = {}
    for entry in _entries(_load_json(path), "tiers", path):
        if not isinstance(entry, dict):
            continue
        name = entry.get("tier", entry.get("name"))
        if not isinstance(name, str) or not name.strip():
            continue
        key = name.strip().lower()
        if key in by_tier:
            by_tier[key]["_duplicate"] = True
            continue
        by_tier[key] = dict(entry)
    return by_tier


def load_captures(path: Path | None) -> dict[str, dict[str, Any]]:
    """Return capture entries keyed by the exact URL string."""
    if path is None:
        return {}
    captures: dict[str, dict[str, Any]] = {}
    for entry in _entries(_load_json(path), "captures", path):
        if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
            continue
        item = dict(entry)
        body = item.get("body_file")
        if isinstance(body, str) and body:
            item["_body_path"] = (path.parent / body)
        captures.setdefault(item["url"], item)
    return captures


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_tier(
    tier: str,
    expected_file: str,
    meta: dict[str, Any] | None,
    captures: dict[str, dict[str, Any]],
    artwork_dir: Path,
    expected_commit: str | None,
) -> TierRow:
    row = TierRow(tier=tier, expected_file=expected_file)
    if meta is None:
        row.notes.append("tier not in metadata")
        return row
    if meta.get("_duplicate"):
        row.notes.append("tier listed more than once in metadata; first entry used")
    url = meta.get("image")
    if not isinstance(url, str) or not url:
        row.notes.append("metadata entry has no image URL")
        return row
    row.url = url  # kept verbatim, never normalised

    problems: list[str] = []
    match = CDN_URL_RE.match(url)
    if match is None:
        problems.append("URL is not a jsDelivr link to this repo")
    else:
        row.commit = match.group("ref")
        row.path = match.group("path")
        if not FULL_SHA_RE.match(row.commit):
            row.commit_ok = False
            problems.append(f"pin '{row.commit}' is not a full commit sha")
        elif expected_commit and row.commit != expected_commit.lower():
            row.commit_ok = False
            problems.append(f"pinned commit {row.commit} != expected {expected_commit}")
        else:
            row.commit_ok = True
        row.path_ok = row.path == expected_file
        if not row.path_ok:
            problems.append(f"path '{row.path}' != tracked '{expected_file}' for {tier}")

    tracked = artwork_dir / expected_file
    if not tracked.is_file():
        problems.append(f"tracked artwork {expected_file} not found")

    capture = captures.get(url)
    if capture is None:
        row.notes.append("no CDN capture for this URL")
    else:
        status = capture.get("status")
        row.http_status = status if isinstance(status, int) else None
        body = capture.get("_body_path")
        if row.http_status is None:
            problems.append("capture has no HTTP status")
        elif row.http_status != 200:
            problems.append(f"CDN returned HTTP {row.http_status}")
        if body is None:
            problems.append("capture has no body_file")
        elif not Path(body).is_file():
            problems.append(f"capture body {body} not found")
        elif tracked.is_file():
            row.bytes_ok = _sha256(Path(body)) == _sha256(tracked)
            if not row.bytes_ok:
                problems.append(f"returned bytes differ from tracked {expected_file}")

    row.notes.extend(problems)
    if problems:
        row.status = MISMATCH
    elif capture is None:
        row.status = UNVERIFIED
    else:
        row.status = VERIFIED
    return row


def build_inventory(
    metadata_path: Path,
    captures_path: Path | None = None,
    artwork_dir: Path = REPO_ROOT,
    expected_commit: str | None = None,
) -> list[TierRow]:
    metadata = load_metadata(metadata_path)
    captures = load_captures(captures_path)
    return [
        check_tier(tier, filename, metadata.get(tier.lower()), captures, artwork_dir, expected_commit)
        for tier, filename in TIERS
    ]


def _mark(value: bool | None) -> str:
    return {True: "yes", False: "no", None: "-"}[value]


def _cell(text: str | None) -> str:
    if not text:
        return "-"
    return "`" + text + "`"


def render_markdown(rows: list[TierRow]) -> str:
    lines = [
        "| Tier | Tracked file | Metadata URL | Commit ok | Path ok | Bytes ok | HTTP | Status | Notes |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        lines.append(
            "| {tier} | `{file}` | {url} | {c} | {p} | {b} | {h} | {s} | {n} |".format(
                tier=row.tier,
                file=row.expected_file,
                url=_cell(row.url),
                c=_mark(row.commit_ok),
                p=_mark(row.path_ok),
                b=_mark(row.bytes_ok),
                h=row.http_status if row.http_status is not None else "-",
                s=row.status,
                n="; ".join(row.notes).replace("|", "\\|") or "-",
            )
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--metadata", required=True, type=Path)
    parser.add_argument("--captures", type=Path)
    parser.add_argument("--artwork-dir", type=Path, default=REPO_ROOT)
    parser.add_argument("--commit", help="commit sha the URLs must be pinned to")
    parser.add_argument("--json", action="store_true", help="print JSON instead of markdown")
    args = parser.parse_args(argv)

    try:
        rows = build_inventory(args.metadata, args.captures, args.artwork_dir, args.commit)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps([row.as_dict() for row in rows], indent=2))
    else:
        sys.stdout.write(render_markdown(rows))
    return 0 if all(row.status == VERIFIED for row in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
