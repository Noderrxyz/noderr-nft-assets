# noderr-nft-assets

Artwork for the Noderr node tier NFTs (the UtilityNFT contract on Base Sepolia testnet).

## Status

Live. Public files served through the jsDelivr CDN, pinned to a commit sha so the links never change.

## Published artwork

On 29 December 2026, we checked one token per tier at Base Sepolia block
77,965,922. Each file name below links to the exact URL in that token’s
metadata. All four requests returned HTTP 200. Each response matched the
size and SHA-256 hash of the file at the commit in its URL.

| Tier | Token ID | Image | Bytes |
|---|---:|---|---:|
| Micro | 1 | [seed.webp](https://cdn.jsdelivr.net/gh/Noderrxyz/noderr-nft-assets@ccb45c9db50adb7ecba05306ae7fc4d967b0b7b8/seed.webp) | 162,928 |
| Validator | 43 | [ring.webp](https://cdn.jsdelivr.net/gh/Noderrxyz/noderr-nft-assets@ccb45c9db50adb7ecba05306ae7fc4d967b0b7b8/ring.webp) | 166,276 |
| Guardian | 45 | [sphere.webp](https://cdn.jsdelivr.net/gh/Noderrxyz/noderr-nft-assets@ccb45c9db50adb7ecba05306ae7fc4d967b0b7b8/sphere.webp) | 287,508 |
| Oracle | 112 | [nexus.webp](https://cdn.jsdelivr.net/gh/Noderrxyz/noderr-nft-assets@ccb45c9db50adb7ecba05306ae7fc4d967b0b7b8/nexus.webp) | 187,742 |

UtilityNFT contract (Base Sepolia testnet): `0xD67326eE24F3a5fcb8a12AaD294Dc610642F96cC`

## How to use

Link a file through jsDelivr with a commit sha, for example:

```
https://cdn.jsdelivr.net/gh/Noderrxyz/noderr-nft-assets@<commit-sha>/seed.webp
```

Do not rename or delete files that minted tokens already point to. Add new artwork as new files.

## Checking the tier links

First save the testnet metadata and the CDN responses. This needs internet access. It only reads, and it needs no wallet or key.

```
python3 scripts/capture_tiers.py --out capture
```

It waits a second between requests, so all 400 token ids take about a minute. It reads tokens at one block until it has one of each tier, then downloads the artwork each token links to. The block number and read time are saved in `capture/metadata.json`. It exits 1 and names the tier if a tier has no token, no link or no response.

`scripts/tier_inventory.py` then builds a four-tier reference table from the saved files. It runs offline and only reads local files.

```
python3 scripts/tier_inventory.py --metadata capture/metadata.json --captures capture/captures.json --commit <commit-sha>
```

- `metadata.json`: `{"tiers": [{"tier": "Micro", "image": "<url>"}, ...]}`
- `captures.json`: `{"captures": [{"url": "<url>", "status": 200, "body_file": "seed.bin"}, ...]}` (`body_file` is relative to the captures file)

Each metadata URL is printed exactly as supplied. For every tier the script checks the pinned commit (a full sha, matching `--commit` if given), the file path against the table above, and the returned bytes against the tracked file. Status per tier: `verified`, `mismatch`, `unverified` (no capture for that URL) or `missing` (tier or URL absent from the metadata). Add `--json` for JSON output. The exit code is 0 only when all four tiers are `verified`, 1 otherwise, 2 for unreadable input.

Tests: `python3 -m pytest -q tests`
