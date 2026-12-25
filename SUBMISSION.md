# HackQuest submission — paste-ready

**Hackathon:** Bittensor Global Hackathon · **Track 2 — Tools / Infrastructure** ·
Deadline 2027-01-19 (UTC+8)

## Project name
SubnetPulse

## Tagline
Stress-test your Bittensor reward function before you put TAO at risk.

## Description
Every Bittensor subnet is an incentive mechanism with real money behind it — and attackers read
your reward code too. SubnetPulse lets subnet owners find incentive holes on a laptop instead of
on-chain.

It has two halves. (1) A **simulator**: a synthetic subnet (64 miners, 16 stake-weighted
validators) run through a Yuma-like consensus — stake-weighted median clipping at κ=0.5,
incentive normalisation, validator dividends — then attacked five ways: honest baseline,
weight-copying validators, Sybil miners, colluding validators, lazy validators. Every attack is
measured against the honest counterfactual on the identical subnet (deterministic seeds), and
scored 0–100 for robustness with fidelity, attacker gain, and reward concentration (Gini/HHI).
Findings at seed 42: honest robustness 96.4; 9 Sybil identities earn 8.13x the incentive
(robustness 42.9) because reward-per-UID pays every identity; collusion is blunted by clipping
(36% of stake → only 2.13x gain) but crossing κ captures consensus (55% stake → 38.0x gain,
robustness 14.4); weight copiers earn +13% dividends for zero work while lazy validators are
punished (0.58x). (2) A **live subnet health pulse**: real data from the free public API
api.metagraph.sh (no auth) — 144 subnets on finney at capture (2026-12-25), mean health
86.2/100, with per-subnet flags (48 list no contact, 48 expose no official surfaces, 16 have
stale GitHub). Offline it falls back to a bundled, clearly-labelled sample snapshot.

Stdlib-only Python (nothing to install), a self-contained HTML report with inline-SVG charts,
an interactive landing page with the simulator ported to JS (Sybil/collusion/noise sliders),
17 passing tests, MIT license. No API keys, no wallet, no stake, no paid services. Honest
scope: it is a Yuma-like model — bonds, commit-reveal and liquid alpha are out of scope, and
the README says so. Built with AI assistance, disclosed in the README; every number is
reproducible from the repo.

## Track
Track 2 — Tools / Infrastructure

## Tech stack
Python 3.10+ (standard library only) · vanilla HTML/CSS/JS (no CDN, works offline) ·
inline SVG charts · api.metagraph.sh public REST API (no auth) · unittest (17 tests)

## How to run
```bash
python3 subnetpulse.py report      # one command -> self-contained report.html
python3 subnetpulse.py simulate    # five attack scenarios
python3 subnetpulse.py pulse       # live subnet health pulse
python3 -m unittest discover -s tests -v
# or just open index.html for the interactive demo
```

## Links (fill in after publishing)
- GitHub repo: <TODO>
- Demo video: docs/demo.mp4 (84.5s, English voice + subtitles)
- Screenshot: docs/screenshot.png (real capture of generated report.html)

## X post draft
Attackers read your reward code too. 🐍

SubnetPulse stress-tests Bittensor incentive mechanisms before you put TAO at risk:
• 9 Sybil identities → 8.13x incentive (robustness 96→43)
• Collusion blunted by Yuma clipping… until κ: 55% stake → 38x gain
• Weight copiers +13% dividends, zero work
• Live pulse: 144 subnets, 48 with no contact listed

Stdlib-only Python, one command, no keys, no stake.
Built for the Bittensor Global Hackathon (Track 2). <repo link>
