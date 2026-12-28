#!/usr/bin/env python3
"""Save testnet tier metadata and CDN responses for tier_inventory.py.

Read-only. Sends ``eth_call`` requests to a Base Sepolia RPC and GET requests
to cdn.jsdelivr.net. It needs no wallet or key and uses only the standard library.

Token ids are read in order, ten per request with a second between requests, at one block until every tier has a token or
``--max-id`` is reached. The tier comes from the token's own metadata. The
artwork link is the ``image`` field, or the link inside it when ``image`` is an
embedded SVG. Links to any other host are recorded and never fetched.

Written to ``--out``: ``metadata.json``, ``captures.json``, the raw metadata of
each token used and the body of each CDN response.

Exit code: 0 when all four tiers have an artwork link and a saved response,
1 when something is missing, 2 when the RPC cannot be read.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import re
import runpy
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# File-based imports need not put the scripts directory on sys.path.
_INVENTORY = Path(__file__).resolve().with_name("tier_inventory.py")
TIERS = tuple(name for name, _ in runpy.run_path(str(_INVENTORY))["TIERS"])

CONTRACT = "0xD67326eE24F3a5fcb8a12AaD294Dc610642F96cC"
CHAIN_ID = 84532
TOKEN_URI_SELECTOR = "0xc87b56dd"  # tokenURI(uint256)
CDN_HOST = "cdn.jsdelivr.net"
BATCH = 10
PAUSE = 1  # seconds between requests to the same host, so a public RPC does not refuse the run
TIMEOUT = 5  # seconds, per address the host resolves to
MAX_BODY = 20 * 1024 * 1024
JSON_PREFIX = "data:application/json;base64,"
SVG_PREFIX = "data:image/svg+xml;base64,"
USER_AGENT = "noderr-tier-capture/1"
HREF_RE = re.compile(r"""href\s*=\s*["'](https://[^"']+)["']""")


class ReadError(RuntimeError):
    """Raised when the RPC gives no usable answer."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Report a redirect as its own status instead of following it to another host."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def rpc_batch(rpc: str, calls: list[tuple[str, list[Any]]]) -> list[dict[str, Any]]:
    """Send one JSON-RPC batch and return the replies in call order."""
    body = json.dumps(
        [{"jsonrpc": "2.0", "id": i, "method": m, "params": p} for i, (m, p) in enumerate(calls)]
    ).encode()
    request = urllib.request.Request(
        rpc, data=body, headers={"content-type": "application/json", "user-agent": USER_AGENT}
    )
    for attempt in range(3):
        if attempt:
            time.sleep(attempt)
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                replies = json.load(response)
        except urllib.error.HTTPError as exc:  # rate limit or server error, worth another try
            problem = str(exc)
            continue
        except (OSError, ValueError) as exc:
            raise ReadError(f"cannot read {rpc}: {exc}") from exc
        by_id = {r.get("id"): r for r in replies if isinstance(r, dict)} if isinstance(replies, list) else {}
        if all(i in by_id for i in range(len(calls))):
            return [by_id[i] for i in range(len(calls))]
        problem = f"incomplete batch reply: {json.dumps(replies)[:200]}"
    raise ReadError(f"RPC failed after 3 tries: {problem}")


def result(reply: dict[str, Any]) -> str:
    if not isinstance(reply.get("result"), str):
        raise ReadError(f"RPC error: {json.dumps(reply.get('error'))[:200]}")
    return reply["result"]


def is_revert(reply: dict[str, Any]) -> bool:
    """True only for a contract revert, so a rate limit is never read as 'no such token'."""
    error = reply.get("error")
    return isinstance(error, dict) and (error.get("code") == 3 or "revert" in str(error.get("message", "")).lower())


def decode_string(data: str) -> str:
    """Decode a single ABI-encoded string."""
    try:
        raw = bytes.fromhex(data.removeprefix("0x"))
        offset = int.from_bytes(raw[:32], "big")
        length = int.from_bytes(raw[offset : offset + 32], "big")
        body = raw[offset + 32 : offset + 32 + length]
        if len(raw) < 64 or len(body) != length:
            raise ValueError("truncated string")
        return body.decode("utf-8")
    except ValueError as exc:
        raise ReadError(f"tokenURI reply is not an ABI string: {exc}") from exc


def parse_metadata(uri: str) -> dict[str, Any] | None:
    """Return embedded JSON metadata, or None when the URI holds none."""
    if not uri.startswith(JSON_PREFIX):
        return None
    try:
        meta = json.loads(base64.b64decode(uri[len(JSON_PREFIX) :], validate=True))
    except (binascii.Error, ValueError):
        return None
    return meta if isinstance(meta, dict) else None


def tier_of(meta: dict[str, Any]) -> str | None:
    values = [meta.get("tier")]
    attributes = meta.get("attributes")
    for item in attributes if isinstance(attributes, list) else []:
        if isinstance(item, dict) and str(item.get("trait_type", "")).strip().lower() in ("tier", "node tier"):
            values.append(item.get("value"))
    for value in values:
        for tier in TIERS:
            if str(value).strip().lower() == tier.lower():
                return tier
    return None


def artwork_link(meta: dict[str, Any]) -> tuple[str | None, str]:
    """Return the artwork link exactly as written, and where it was found."""
    image = meta.get("image")
    if not isinstance(image, str) or not image:
        return None, "no image field"
    if image.startswith("https://"):
        return image, "image field"
    if not image.startswith(SVG_PREFIX):
        return None, f"image is not a link: {image[:40]}"
    try:
        svg = base64.b64decode(image[len(SVG_PREFIX) :], validate=True).decode("utf-8")
    except (binascii.Error, ValueError):
        return None, "embedded SVG cannot be decoded"
    links = list(dict.fromkeys(HREF_RE.findall(svg)))
    if len(links) == 1:
        return links[0], "link inside embedded SVG"
    return None, f"embedded SVG with {len(links)} links"


def fetch(url: str) -> tuple[int, bytes]:
    """GET one CDN file. HTTP error statuses are returned, not raised."""
    request = urllib.request.Request(url, headers={"user-agent": USER_AGENT})
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=TIMEOUT) as response:
            body = response.read(MAX_BODY + 1)
            if len(body) > MAX_BODY:
                raise OSError(f"response is larger than {MAX_BODY} bytes")
            return response.status, body
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(MAX_BODY)


def find_tiers(rpc: str, block: str, max_id: int) -> tuple[dict[str, tuple[int, dict[str, Any]]], dict[str, int]]:
    """Return the first token of each tier and counts of what was read."""
    found: dict[str, tuple[int, dict[str, Any]]] = {}
    counts = {"last_id_read": 0, "tokens": 0, "without_tier": 0}
    for start in range(1, max_id + 1, BATCH):
        time.sleep(PAUSE)
        ids = range(start, min(start + BATCH, max_id + 1))
        calls = [
            ("eth_call", [{"to": CONTRACT, "data": f"{TOKEN_URI_SELECTOR}{token_id:064x}"}, block]) for token_id in ids
        ]
        for token_id, reply in zip(ids, rpc_batch(rpc, calls)):
            counts["last_id_read"] = token_id
            if is_revert(reply):
                continue
            counts["tokens"] += 1
            meta = parse_metadata(decode_string(result(reply)))
            tier = tier_of(meta) if meta else None
            if tier is None:
                counts["without_tier"] += 1
            elif tier not in found:
                found[tier] = (token_id, meta)
        if len(found) == len(TIERS):
            break
    return found, counts


def capture(rpc: str, out: Path, max_id: int) -> int:
    chain, head = rpc_batch(rpc, [("eth_chainId", []), ("eth_blockNumber", [])])
    chain_id = int(result(chain), 16)
    if chain_id != CHAIN_ID:
        raise ReadError(f"RPC is on chain {chain_id}, expected {CHAIN_ID}")
    block = int(result(head), 16) - 5  # a few blocks back, so every RPC backend has it
    found, counts = find_tiers(rpc, hex(block), max_id)

    out.mkdir(parents=True, exist_ok=True)
    tiers: list[dict[str, Any]] = []
    captures: list[dict[str, Any]] = []
    complete = True
    asked_cdn = False
    for tier in TIERS:
        if tier not in found:
            print(f"{tier}: no token found in ids 1 to {counts['last_id_read']}")
            complete = False
            continue
        token_id, meta = found[tier]
        (out / f"token-{token_id}.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        link, source = artwork_link(meta)
        entry: dict[str, Any] = {"tier": tier, "token_id": token_id, "image_source": source}
        if link:
            entry["image"] = link
        tiers.append(entry)
        if not link:
            print(f"{tier}: token {token_id}, no artwork link ({source})")
            complete = False
            continue
        if urllib.parse.urlsplit(link).hostname != CDN_HOST:
            print(f"{tier}: token {token_id}, not fetched, link is not on {CDN_HOST}: {link}")
            complete = False
            continue
        if asked_cdn:
            time.sleep(PAUSE)
        asked_cdn = True
        try:
            status, body = fetch(link)
        except OSError as exc:
            print(f"{tier}: token {token_id}, CDN request failed: {exc}")
            complete = False
            continue
        name = f"token-{token_id}.body"
        (out / name).write_bytes(body)
        captures.append({"url": link, "status": status, "body_file": name})
        print(f"{tier}: token {token_id}, HTTP {status}, {len(body)} bytes, {link}")

    info = {
        "contract": CONTRACT,
        "chain_id": CHAIN_ID,
        "block": block,
        "read_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        **counts,
    }
    (out / "metadata.json").write_text(json.dumps({**info, "tiers": tiers}, indent=2) + "\n", encoding="utf-8")
    (out / "captures.json").write_text(json.dumps({"captures": captures}, indent=2) + "\n", encoding="utf-8")
    print(f"block {block}, ids read 1 to {counts['last_id_read']}, tokens {counts['tokens']}, saved in {out}")
    return 0 if complete else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, type=Path, help="new directory for the saved files")
    parser.add_argument("--rpc", default="https://sepolia.base.org")
    parser.add_argument("--max-id", type=int, default=400, help="last token id to read (default 400)")
    args = parser.parse_args(argv)
    if args.out.exists():
        parser.error(f"{args.out} already exists")
    try:
        return capture(args.rpc, args.out, args.max_id)
    except ReadError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
