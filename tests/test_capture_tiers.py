"""Tests for scripts/capture_tiers.py against a local fake RPC. No outside network access."""

from __future__ import annotations

import base64
import importlib.util
import json
import runpy
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ct = load("capture_tiers")
ti = load("tier_inventory")
SHA = "0123456789abcdef0123456789abcdef01234567"
FILES = dict(ti.TIERS)


def test_capture_follows_sibling_inventory_order(tmp_path):
    scripts = REPO_ROOT / "scripts"
    capture = tmp_path / "capture_tiers.py"
    capture.write_bytes((scripts / capture.name).read_bytes())
    inventory = tmp_path / "tier_inventory.py"
    inventory.write_text((scripts / inventory.name).read_text() + "\nTIERS = TIERS[::-1]\n")

    reordered = runpy.run_path(str(capture))
    assert reordered["TIERS"] == tuple(reversed(FILES))


@pytest.mark.parametrize("script, option", [("capture_tiers.py", "--out"), ("tier_inventory.py", "--metadata")])
def test_standalone_help(script, option, tmp_path):
    result = subprocess.run(
        [sys.executable, "-I", str(REPO_ROOT / "scripts" / script), "--help"],
        cwd=tmp_path, capture_output=True, text=True, check=True,
    )
    assert option in result.stdout


def link(tier: str) -> str:
    return f"https://cdn.jsdelivr.net/gh/Noderrxyz/noderr-nft-assets@{SHA}/{FILES[tier]}"


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def token(tier: str, image: str | None = None) -> str:
    meta = {"name": "Noderr node", "attributes": [{"trait_type": "Tier", "value": tier}]}
    meta["image"] = link(tier) if image is None else image
    return ct.JSON_PREFIX + b64(json.dumps(meta))


def abi_string(text: str) -> str:
    raw = text.encode()
    padded = raw + b"\0" * (-len(raw) % 32)
    return "0x" + (32).to_bytes(32, "big").hex() + len(raw).to_bytes(32, "big").hex() + padded.hex()


@pytest.fixture
def chain(monkeypatch):
    """A fake chain: state['tokens'] maps token id to tokenURI, missing ids revert. Pauses are noted, not waited."""
    state = {"log": [], "tokens": {}, "chain_id": 84532, "error": None, "blocks": set(), "fetched": []}

    monkeypatch.setattr(ct.time, "sleep", lambda seconds: state["log"].append(seconds))

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            state["log"].append("rpc")
            calls = json.loads(self.rfile.read(int(self.headers["content-length"])))
            replies = []
            for call in calls:
                reply = {"jsonrpc": "2.0", "id": call["id"]}
                if call["method"] == "eth_chainId":
                    reply["result"] = hex(state["chain_id"])
                elif call["method"] == "eth_blockNumber":
                    reply["result"] = hex(1005)
                else:
                    target, block = call["params"]
                    state["blocks"].add(block)
                    assert target["to"] == ct.CONTRACT and target["data"].startswith("0xc87b56dd")
                    uri = state["tokens"].get(int(target["data"][10:], 16))
                    if state["error"]:
                        reply["error"] = state["error"]
                    elif uri is None:
                        reply["error"] = {"code": 3, "message": "execution reverted"}
                    else:
                        reply["result"] = abi_string(uri)
                replies.append(reply)
            body = json.dumps(replies[::-1]).encode()  # batch replies may arrive in any order
            self.send_response(200)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    def fetch(url):
        state["fetched"].append(url)
        state["log"].append("cdn")
        return 200, (REPO_ROOT / url.rsplit("/", 1)[1]).read_bytes()

    monkeypatch.setattr(ct, "fetch", fetch)
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    state["rpc"] = f"http://127.0.0.1:{server.server_port}"
    yield state
    server.shutdown()
    server.server_close()


def run(chain, out: Path, *extra: str) -> int:
    return ct.main(["--rpc", chain["rpc"], "--out", str(out), *extra])


def test_saved_files_pass_the_inventory_check(chain, tmp_path):
    chain["tokens"] = {2: token("Micro"), 3: token("Micro"), 14: token("Validator"), 15: token("Guardian"), 27: token("Oracle")}
    out = tmp_path / "out"
    assert run(chain, out) == 0
    saved = json.loads((out / "metadata.json").read_text())
    assert [(t["tier"], t["token_id"]) for t in saved["tiers"]] == [("Micro", 2), ("Validator", 14), ("Guardian", 15), ("Oracle", 27)]
    assert saved["block"] == 1000 and chain["blocks"] == {hex(1000)}
    assert saved["last_id_read"] == 30  # stops once every tier is found
    args = ["--metadata", str(out / "metadata.json"), "--captures", str(out / "captures.json"), "--commit", SHA]
    assert ti.main(args) == 0


def test_link_inside_embedded_svg_is_used(chain, tmp_path):
    svg = f'<svg xmlns="http://www.w3.org/2000/svg"><image href="{link("Micro")}"/></svg>'
    chain["tokens"] = {1: token("Micro", ct.SVG_PREFIX + b64(svg))}
    assert run(chain, tmp_path / "out", "--max-id", "10") == 1  # three tiers are absent
    entry = json.loads((tmp_path / "out" / "metadata.json").read_text())["tiers"][0]
    assert entry["image"] == link("Micro") and entry["image_source"] == "link inside embedded SVG"


def test_svg_without_a_link_is_reported_not_guessed(chain, tmp_path, capsys):
    chain["tokens"] = {1: token("Micro", ct.SVG_PREFIX + b64("<svg><circle r='4'/></svg>"))}
    assert run(chain, tmp_path / "out", "--max-id", "10") == 1
    entry = json.loads((tmp_path / "out" / "metadata.json").read_text())["tiers"][0]
    assert "image" not in entry and chain["fetched"] == []
    assert "no artwork link (embedded SVG with 0 links)" in capsys.readouterr().out


@pytest.mark.parametrize("url", ["https://example.com/seed.webp", "https://cdn.jsdelivr.net@10.0.0.1/seed.webp"])
def test_other_hosts_are_never_fetched(chain, tmp_path, url):
    chain["tokens"] = {1: token("Micro", url)}
    assert run(chain, tmp_path / "out", "--max-id", "10") == 1
    assert chain["fetched"] == []
    assert json.loads((tmp_path / "out" / "metadata.json").read_text())["tiers"][0]["image"] == url


def test_rate_limit_stops_the_run_and_is_not_a_missing_token(chain, tmp_path, capsys):
    chain["error"] = {"code": -32005, "message": "over rate limit"}
    assert run(chain, tmp_path / "out") == 2
    assert "over rate limit" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_unreachable_rpc_fails_without_retries(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(ct.time, "sleep", lambda seconds: pytest.fail("retried a dead connection"))
    assert ct.main(["--rpc", "http://127.0.0.1:1", "--out", str(tmp_path / "out")]) == 2
    assert "cannot read http://127.0.0.1:1" in capsys.readouterr().err


def test_http_429_is_retried(chain, monkeypatch, tmp_path):
    real, tries = ct.urllib.request.urlopen, []

    def busy_once(request, timeout):
        tries.append(1)
        if len(tries) == 1:
            raise ct.urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", None, None)
        return real(request, timeout=timeout)

    monkeypatch.setattr(ct.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(ct.urllib.request, "urlopen", busy_once)
    chain["tokens"] = {1: token("Micro")}
    assert run(chain, tmp_path / "out", "--max-id", "10") == 1  # three tiers are absent
    assert len(tries) == 3  # one refused, then the header batch and the token batch


@pytest.mark.parametrize(
    "http_error, expected",
    [
        (False, 'incomplete batch reply: [{"id": 3}]'),
        (True, "HTTP Error 503: busy on attempt 3"),
    ],
)
def test_rpc_batch_reports_last_failure(monkeypatch, http_error, expected):
    events = []

    def fail(request, timeout):
        events.append("rpc")
        attempt = events.count("rpc")
        if http_error:
            raise ct.urllib.error.HTTPError(request.full_url, 503, f"busy on attempt {attempt}", None, None)
        return BytesIO(json.dumps([{"id": attempt}]).encode())  # requested id is 0

    monkeypatch.setattr(ct.time, "sleep", events.append)
    monkeypatch.setattr(ct.urllib.request, "urlopen", fail)
    with pytest.raises(ct.ReadError) as error:
        ct.rpc_batch("https://rpc.invalid", [("eth_chainId", [])])
    assert str(error.value) == f"RPC failed after 3 tries: {expected}"
    assert events == ["rpc", 1, "rpc", 2, "rpc"]


def test_wrong_chain_is_refused(chain, tmp_path, capsys):
    chain["chain_id"] = 8453
    with patch.object(ct, "int", wraps=int, create=True) as parse:
        assert run(chain, tmp_path / "out") == 2
    assert capsys.readouterr().err == "error: RPC is on chain 8453, expected 84532\n"
    parse.assert_called_once_with(hex(chain["chain_id"]), 16)


def test_blank_metadata_counts_as_a_token_without_a_tier(chain, tmp_path):
    chain["tokens"] = {1: "", 2: token("Unknown", link("Micro"))}
    assert run(chain, tmp_path / "out", "--max-id", "10") == 1
    saved = json.loads((tmp_path / "out" / "metadata.json").read_text())
    assert saved["tokens"] == 2 and saved["without_tier"] == 2 and saved["tiers"] == []


def test_requests_to_one_host_are_a_pause_apart(chain, tmp_path):
    chain["tokens"] = {5: token("Micro"), 15: token("Validator"), 25: token("Guardian"), 26: token("Oracle")}
    assert run(chain, tmp_path / "out") == 0
    # the chain and block read, three batches of token ids, then four downloads
    assert chain["log"] == ["rpc"] + [ct.PAUSE, "rpc"] * 3 + ["cdn"] + [ct.PAUSE, "cdn"] * 3
    assert ct.PAUSE >= 1
