# SubnetPulse — stress-test your Bittensor reward function before you put TAO at risk

SubnetPulse attacks a Yuma-like consensus model five ways (weight-copying, Sybil miners,
colluding validators, lazy validators) and pulses the live subnet network's health, so subnet
owners can find incentive holes on a laptop instead of on-chain.

![SubnetPulse report dashboard](docs/screenshot.png)
*Real capture of the generated `report.html` (headless Chromium, seed 42, live pulse data).*

## Quickstart (one command)

```bash
python3 subnetpulse.py report        # writes self-contained report.html — open it in a browser
```

Python 3.10+ **standard library only** — nothing to install, no API keys, no wallet, no stake.

```bash
python3 subnetpulse.py simulate                       # five attack scenarios, seed 42
python3 subnetpulse.py simulate --scenario sybil --sybil-count 16 --json
python3 subnetpulse.py pulse                          # live health pulse (144 subnets)
python3 subnetpulse.py pulse --offline                # bundled labelled sample snapshot
python3 -m unittest discover -s tests -v              # 17 tests
```

`index.html` is a self-contained interactive demo (same model ported to JS, works offline):
drag Sybil / collusion / noise sliders and watch the robustness score.

## What we found (real runs, seed 42, 64 miners / 16 validators, noise 0.35)

| Scenario | Robustness /100 | Fidelity | Attacker gain vs honest | Gini | HHI |
|---|---|---|---|---|---|
| Honest | **96.4** | 0.970 | 1.00x | 0.528 | 0.032 |
| Weight-copying (6 validators, 8.5% stake) | 92.0 | 0.967 | **1.13x dividends, zero work** | 0.526 | 0.032 |
| Sybil miners (9 identities, median miner) | **42.9** | 0.910 | **8.13x incentive** (1.15% → 9.37%) | 0.506 | 0.028 |
| Colluding validators (36.3% stake) | 71.3 | 0.941 | 2.13x | 0.541 | 0.033 |
| Lazy validators (uniform weights) | 94.5 | 0.954 | 0.58x — dividends punish laziness | 0.506 | 0.030 |

Three findings a subnet owner should act on:

1. **Sybils are the open hole.** Reward-per-UID pays every identity: 9 identities earn 8.13x.
   Robustness falls monotonically with identity count (0→96.4, 2→66.0, 4→54.2, 8→42.9,
   16→32.6, 32→22.4). If your mechanism can't tell one operator from nine, price that in.
2. **Median clipping holds — until κ.** Collusion gain stays ≤2.46x up to 45% of stake
   (score 67.9), then consensus is captured: at 55% stake the gain jumps to **38.0x** and
   robustness collapses to **14.4**. Stake concentration near 50% is the metric to watch.
3. **Copying pays, laziness doesn't.** Validators who copy last epoch's consensus earn
   +13% dividends for no evaluation; uniform-weight validators lose 42%. Commit-reveal /
   copying defences matter more than anti-laziness ones.

30-seed means confirm these aren't seed luck: honest 94.1, copying 90.0 (gain 1.13x),
Sybil 42.0 (8.46x), colluding 75.7 (1.81x), lazy 92.6 (0.60x).

**Robustness score** (transparent, in code): `100 · fidelity^1.2 · exp(-0.35 · max(0, ln(gain)))`,
where fidelity = `1 − L1(incentive, quality-ideal)/2` and gain is the attacker's share divided
by the same actor's share in the honest counterfactual on the identical subnet (same seed).

## Live subnet health pulse

Real data from the free public API **https://api.metagraph.sh** (`GET /api/v1/subnets`, no auth,
read-only). Verified live during development; `data/live_snapshot.json` is a real capture
(fetched 2026-12-25T12:23:05Z, API snapshot generated 2026-12-24T14:54:01Z, network `finney`,
**144 subnets**). Running `pulse` re-fetches and refreshes that file.

Per-subnet health flags (documented penalties in code): no website, no source repo, no contact,
GitHub unreachable, no official surfaces, high gap count, low participants, stale GitHub (>90d),
lifecycle not active. At capture: mean health **86.2/100**; 48/144 subnets list no contact,
48 expose no official surfaces, 18 have gap_count ≥ 4, 16 have stale GitHub, 13 have no source
repo, 9 have no website. Lowest-health subnet: netuid 143 (30/100, six flags).

Offline, `pulse` falls back to `data/sample_snapshot.json` — a trimmed 24-subnet subset of the
same real response, **clearly labelled** as a sample in the file and in every output.

## Architecture

```mermaid
flowchart LR
    subgraph Sim["Simulator (deterministic seeds)"]
        A[Synthetic subnet<br/>miner quality · validator stake] --> B[Honest weight matrix<br/>quality² · lognormal noise]
        B --> C[Attack transforms<br/>copy · sybil · collude · lazy]
        C --> D[Yuma-like consensus<br/>stake-weighted median κ=0.5<br/>clipping · incentive · dividends]
        D --> E[Robustness 0–100<br/>fidelity · attacker gain<br/>Gini · HHI]
    end
    subgraph Pulse["Live pulse"]
        F[api.metagraph.sh<br/>/api/v1/subnets · no auth] --> G[Health flags<br/>lifecycle · surfaces · gaps]
        H[Bundled sample snapshot<br/>labelled, offline fallback] -.-> G
    end
    E --> I[report.html<br/>inline SVG, no CDN]
    G --> I
    E --> J[index.html<br/>interactive JS port]
```

## Honest scope

- The simulator is a **Yuma-like model, not subtensor**: stake-weighted median clipping,
  incentive normalisation and dividends are modelled; bonds, commit-reveal, liquid alpha,
  weight-setting rate limits and registration/burn costs are **out of scope**. Sybil gain
  therefore excludes the real cost of registering UIDs — treat 8.13x as an upper bound that
  shrinks as registration gets expensive, not as a live exploit claim.
- Miner quality / validator stake distributions are synthetic (Beta / lognormal), chosen to be
  plausible, not fitted to a specific subnet. Parameters are CLI flags; bring your own.
- Pulse health flags measure **public-surface hygiene** (website, repo, contact, surfaces,
  freshness), not mechanism quality or emissions. The API is a third-party public source;
  its fields are used as-is.
- No chain writes, no wallet, no stake, no keys, no paid services anywhere in this repo.

## AI-assistance disclosure

Built with AI assistance (Muse) for the Bittensor Global Hackathon, Track 2
(Tools/Infrastructure): code, tests, landing page, report generator and demo video
(English TTS voice + burned-in subtitles, `docs/demo.mp4`, 84.5s) were AI-generated and then
verified by running them — 17/17 tests pass, live API fetch verified, every number above is
reproducible from the commands shown. Original artwork/CSS only; no third-party assets.

## License

MIT — see [LICENSE](LICENSE).
