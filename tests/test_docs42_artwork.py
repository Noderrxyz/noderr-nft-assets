"""Tests for scripts/tier_inventory.py using synthetic offline fixtures."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("tier_inventory", REPO_ROOT / "scripts" / "tier_inventory.py")
ti = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
sys.modules["tier_inventory"] = ti
_spec.loader.exec_module(ti)

SHA = "0123456789abcdef0123456789abcdef01234567"
BASE = "https://cdn.jsdelivr.net/gh/Noderrxyz/noderr-nft-assets@"
FILES = dict(ti.TIERS)


def url(filename: str, ref: str = SHA) -> str:
    return f"{BASE}{ref}/{filename}"


@pytest.fixture
def env(tmp_path: Path):
    art = tmp_path / "art"
    art.mkdir()
    for name in FILES.values():
        (art / name).write_bytes(f"synthetic-{name}".encode())
    cap_dir = tmp_path / "cap"
    cap_dir.mkdir()

    def write(meta_entries, capture_entries=None):
        meta = tmp_path / "meta.json"
        meta.write_text(json.dumps({"tiers": meta_entries}))
        caps = None
        if capture_entries is not None:
            caps = cap_dir / "captures.json"
            caps.write_text(json.dumps({"captures": capture_entries}))
        return meta, caps

    def capture(u: str, body: bytes | None, status=200, name=None):
        entry = {"url": u, "status": status}
        if body is not None:
            fname = name or f"body-{abs(hash(u))}.bin"
            (cap_dir / fname).write_bytes(body)
            entry["body_file"] = fname
        return entry

    def good_meta():
        return [{"tier": t, "image": url(f)} for t, f in ti.TIERS]

    def good_caps():
        return [capture(url(f), (art / f).read_bytes()) for f in FILES.values()]

    return {"art": art, "write": write, "capture": capture, "good_meta": good_meta, "good_caps": good_caps}


def run(env, meta, caps, commit=SHA):
    rows = ti.build_inventory(meta, caps, env["art"], commit)
    return {r.tier: r for r in rows}


def test_four_matching_files_all_verified(env, capsys):
    meta, caps = env["write"](env["good_meta"](), env["good_caps"]())
    rows = run(env, meta, caps)
    assert [r for r in rows] == [t for t, _ in ti.TIERS]
    for tier, row in rows.items():
        assert row.status == ti.VERIFIED, row.notes
        assert row.commit_ok and row.path_ok and row.bytes_ok
        assert row.http_status == 200
        assert row.url == url(FILES[tier])
    code = ti.main(["--metadata", str(meta), "--captures", str(caps), "--artwork-dir", str(env["art"]), "--commit", SHA])
    out = capsys.readouterr().out
    assert code == 0
    for f in FILES.values():
        assert f"`{url(f)}`" in out
    assert out.count("| verified |") == 4


def test_swapped_tiers_flag_path_mismatch(env):
    entries = env["good_meta"]()
    entries[0]["image"], entries[1]["image"] = entries[1]["image"], entries[0]["image"]
    meta, caps = env["write"](entries, env["good_caps"]())
    rows = run(env, meta, caps)
    for tier in ("Micro", "Validator"):
        assert rows[tier].status == ti.MISMATCH
        assert rows[tier].path_ok is False
        assert rows[tier].bytes_ok is False
    assert rows["Micro"].url == url("ring.webp")
    assert rows["Guardian"].status == ti.VERIFIED
    assert rows["Oracle"].status == ti.VERIFIED


@pytest.mark.parametrize("ref", ["<commit-sha>", "main", SHA[:7]])
def test_placeholder_pin_is_rejected(env, ref):
    entries = env["good_meta"]()
    entries[2]["image"] = url("sphere.webp", ref)
    caps_entries = env["good_caps"]() + [env["capture"](url("sphere.webp", ref), (env["art"] / "sphere.webp").read_bytes(), name="ph.bin")]
    meta, caps = env["write"](entries, caps_entries)
    row = run(env, meta, caps)["Guardian"]
    assert row.status == ti.MISMATCH
    assert row.commit_ok is False
    assert row.commit == ref
    assert row.url == url("sphere.webp", ref)  # verbatim, placeholder not filled in


def test_other_commit_than_expected_is_mismatch(env):
    meta, caps = env["write"](env["good_meta"](), env["good_caps"]())
    rows = run(env, meta, caps, commit="f" * 40)
    assert all(r.status == ti.MISMATCH and r.commit_ok is False for r in rows.values())


@pytest.mark.parametrize("status", [404, 500, 302])
def test_bad_http_status(env, status):
    caps_entries = env["good_caps"]()
    caps_entries[3]["status"] = status
    meta, caps = env["write"](env["good_meta"](), caps_entries)
    row = run(env, meta, caps)["Oracle"]
    assert row.status == ti.MISMATCH
    assert row.http_status == status
    assert any(f"HTTP {status}" in n for n in row.notes)


def test_wrong_bytes_is_mismatch(env):
    caps_entries = env["good_caps"]()
    caps_entries[0] = env["capture"](url("seed.webp"), b"tampered", name="t.bin")
    meta, caps = env["write"](env["good_meta"](), caps_entries)
    row = run(env, meta, caps)["Micro"]
    assert row.status == ti.MISMATCH and row.bytes_ok is False


def test_missing_captures_are_unverified(env, capsys):
    meta, _ = env["write"](env["good_meta"]())
    rows = run(env, meta, None)
    assert all(r.status == ti.UNVERIFIED and r.bytes_ok is None for r in rows.values())
    meta, caps = env["write"](env["good_meta"](), env["good_caps"]()[:2])
    rows = run(env, meta, caps)
    assert [rows[t].status for t, _ in ti.TIERS] == [ti.VERIFIED, ti.VERIFIED, ti.UNVERIFIED, ti.UNVERIFIED]
    code = ti.main(["--metadata", str(meta), "--captures", str(caps), "--artwork-dir", str(env["art"])])
    assert code == 1
    assert capsys.readouterr().out.count("| unverified |") == 2


def test_incomplete_inputs(env):
    entries = env["good_meta"]()
    del entries[3]  # Oracle absent
    entries[1] = {"tier": "Validator"}  # no image
    caps_entries = env["good_caps"]()
    caps_entries[2] = env["capture"](url("sphere.webp"), None)  # no body
    del caps_entries[0]["status"]  # no status
    meta, caps = env["write"](entries, caps_entries)
    rows = run(env, meta, caps)
    assert rows["Oracle"].status == ti.MISSING and rows["Oracle"].url is None
    assert rows["Validator"].status == ti.MISSING
    assert rows["Guardian"].status == ti.MISMATCH
    assert any("no body_file" in n for n in rows["Guardian"].notes)
    assert rows["Micro"].status == ti.MISMATCH
    assert any("no HTTP status" in n for n in rows["Micro"].notes)


def test_missing_tracked_artwork(env):
    meta, caps = env["write"](env["good_meta"](), env["good_caps"]())
    (env["art"] / "nexus.webp").unlink()
    row = run(env, meta, caps)["Oracle"]
    assert row.status == ti.MISMATCH
    assert any("tracked artwork nexus.webp not found" in n for n in row.notes)


def test_bad_input_files_exit_2(env, tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert ti.main(["--metadata", str(bad)]) == 2
    assert ti.main(["--metadata", str(tmp_path / "nope.json")]) == 2
    bad.write_text(json.dumps({"tiers": "x"}))
    assert ti.main(["--metadata", str(bad)]) == 2
    assert "error:" in capsys.readouterr().err


def test_foreign_url_kept_verbatim_and_flagged(env):
    entries = env["good_meta"]()
    foreign = "https://example.invalid/seed.webp?x=1&y=2"
    entries[0]["image"] = foreign
    meta, caps = env["write"](entries, env["good_caps"]())
    row = run(env, meta, caps)["Micro"]
    assert row.url == foreign and row.status == ti.MISMATCH
    assert f"`{foreign}`" in ti.render_markdown([row])


def test_tier_map_matches_tracked_repo_artwork():
    assert [t for t, _ in ti.TIERS] == ["Micro", "Validator", "Guardian", "Oracle"]
    for _, f in ti.TIERS:
        assert (REPO_ROOT / f).is_file()
    readme = (REPO_ROOT / "README.md").read_text()
    for t, f in ti.TIERS:
        assert f"| {t} | `{f}` |" in readme
