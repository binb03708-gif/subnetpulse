#!/usr/bin/env python3
"""SubnetPulse — stress-test kit for Bittensor incentive mechanisms + live subnet health pulse.

Validate your reward function before you put TAO at risk.

Stdlib only. No API keys, no stake, no wallet, no paid services.

Two halves:
  1. Simulator: a stake-weighted validator weight matrix run through a
     Yuma-like consensus (stake-weighted median clipping at kappa=0.5,
     incentive normalisation, validator dividends), attacked by five
     scenarios: honest, weight-copying, Sybil miners, colluding validators,
     lazy validators. Outputs a 0-100 robustness score, reward concentration
     (Gini / HHI) and attacker gain versus the honest counterfactual.
  2. Live pulse: real subnet data from the free public API
     https://api.metagraph.sh (GET /api/v1/subnets, no auth), with a
     graceful offline fallback to a bundled, clearly-labelled sample
     snapshot. Computes per-subnet health flags.

This is a *model* of Yuma consensus, not a reimplementation of subtensor:
bonds, commit-reveal, liquid alpha and the exact on-chain weight-setting
rules are deliberately out of scope (see README "Honest scope").

Usage:
  python3 subnetpulse.py simulate [--scenario NAME] [--seed N] [--noise F] [--json]
  python3 subnetpulse.py pulse [--offline] [--json] [--top N]
  python3 subnetpulse.py report [--out report.html] [--offline]
"""
from __future__ import annotations

import argparse
import html
import json
import math
import os
import random
import sys
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

API_URL = "https://api.metagraph.sh/api/v1/subnets"
HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLE_PATH = os.path.join(HERE, "data", "sample_snapshot.json")
LIVE_SNAPSHOT_PATH = os.path.join(HERE, "data", "live_snapshot.json")
SCENARIOS = ("honest", "weight_copying", "sybil", "colluding", "lazy")
KAPPA = 0.5  # Yuma consensus quantile: stake-weighted median


# --------------------------------------------------------------------------
# Small numeric helpers
# --------------------------------------------------------------------------

def normalize(xs):
    s = sum(xs)
    if s <= 0:
        n = len(xs)
        return [1.0 / n] * n if n else []
    return [x / s for x in xs]


def gini(xs):
    """Gini coefficient of a non-negative distribution, in [0, 1]."""
    xs = sorted(xs)
    n = len(xs)
    total = sum(xs)
    if n == 0 or total <= 0:
        return 0.0
    cum = sum((i + 1) * x for i, x in enumerate(xs))
    return (2.0 * cum) / (n * total) - (n + 1.0) / n


def hhi(xs):
    """Herfindahl-Hirschman Index of shares, in [0, 1] (1 = one winner)."""
    return sum(x * x for x in normalize(xs))


def stake_weighted_median(values, stakes, kappa=KAPPA):
    """Smallest value v such that stake of validators with value <= v
    reaches kappa * total stake. This is the Yuma consensus point."""
    pairs = sorted(zip(values, stakes))
    total = sum(stakes)
    threshold = kappa * total
    acc = 0.0
    for v, s in pairs:
        acc += s
        if acc >= threshold:
            return v
    return pairs[-1][0] if pairs else 0.0


# --------------------------------------------------------------------------
# Yuma-like consensus
# --------------------------------------------------------------------------

@dataclass
class ConsensusResult:
    incentive: list          # miner incentive shares, sums to 1
    dividends: list          # validator dividend shares, sums to 1
    consensus: list          # per-miner stake-weighted median weight
    clipped: list            # clipped weight matrix [validator][miner]


def yuma_consensus(weights, stakes, kappa=KAPPA):
    """weights[v][j] = validator v's weight on miner j (rows sum to 1).
    stakes[v] = validator stake share (sums to 1).

    Yuma-like steps (cf. Bittensor Yuma Consensus):
      1. consensus_j = stake-weighted kappa-quantile of weights[:, j]
      2. clipped_vj  = min(weights_vj, consensus_j)   (clipping)
      3. incentive_j ∝ sum_v stake_v * clipped_vj     (normalised)
      4. dividend_v  ∝ stake_v * sum_j clipped_vj * incentive_j
    """
    n_v = len(weights)
    n_m = len(weights[0]) if n_v else 0
    consensus = [
        stake_weighted_median([weights[v][j] for v in range(n_v)], stakes, kappa)
        for j in range(n_m)
    ]
    clipped = [
        [min(weights[v][j], consensus[j]) for j in range(n_m)] for v in range(n_v)
    ]
    incentive = normalize(
        [sum(stakes[v] * clipped[v][j] for v in range(n_v)) for j in range(n_m)]
    )
    dividends = normalize(
        [
            stakes[v] * sum(clipped[v][j] * incentive[j] for j in range(n_m))
            for v in range(n_v)
        ]
    )
    return ConsensusResult(incentive, dividends, consensus, clipped)


# --------------------------------------------------------------------------
# Simulator
# --------------------------------------------------------------------------

@dataclass
class SimConfig:
    n_miners: int = 64
    n_validators: int = 16
    seed: int = 42
    noise_factor: float = 0.35     # lognormal evaluation noise for honest validators
    quality_power: float = 2.0     # honest weight ∝ quality ** quality_power
    copy_fraction: float = 0.4     # share of validators copying weights
    sybil_count: int = 8           # extra identities for the Sybil attacker
    collusion_stake: float = 0.35  # target share of stake that colludes
    lazy_fraction: float = 0.4     # share of validators setting uniform weights


@dataclass
class ScenarioResult:
    scenario: str
    seed: int
    robustness_score: float        # 0..100, higher = mechanism holds up
    fidelity: float                # 1 - L1(incentive, ideal)/2, in [0,1]
    gini: float
    hhi: float
    attacker_gain_ratio: float     # attacker share vs honest counterfactual
    attacker_share: float
    honest_attacker_share: float
    top_miner_share: float
    incentive: list = field(default_factory=list, repr=False)
    dividends: list = field(default_factory=list, repr=False)
    detail: dict = field(default_factory=dict)

    def public_dict(self):
        d = asdict(self)
        d.pop("incentive")
        d.pop("dividends")
        return d


class Subnet:
    """One synthetic subnet: miner qualities, validator stakes, honest weights.
    Deterministic for a given config/seed, so every attack is compared
    against the honest counterfactual on the *same* subnet."""

    def __init__(self, cfg: SimConfig):
        self.cfg = cfg
        rng = random.Random(cfg.seed)
        # Miner true quality: a few strong miners, long tail (Beta(2,5)).
        self.quality = [0.02 + rng.betavariate(2.0, 5.0) for _ in range(cfg.n_miners)]
        # Validator stake: lognormal, normalised to shares.
        self.stakes = normalize(
            [math.exp(rng.gauss(0.0, 0.7)) for _ in range(cfg.n_validators)]
        )
        # Honest evaluation noise per (validator, miner), fixed across scenarios.
        self.noise = [
            [rng.gauss(0.0, 1.0) for _ in range(cfg.n_miners)]
            for _ in range(cfg.n_validators)
        ]
        self.rng = rng

    def ideal_incentive(self, quality=None):
        q = quality if quality is not None else self.quality
        return normalize([x ** self.cfg.quality_power for x in q])

    def honest_weights(self, quality=None, noise=None):
        cfg = self.cfg
        q = quality if quality is not None else self.quality
        nz = noise if noise is not None else self.noise
        rows = []
        for v in range(cfg.n_validators):
            row = [
                (q[j] ** cfg.quality_power)
                * math.exp(cfg.noise_factor * nz[v][j])
                for j in range(len(q))
            ]
            rows.append(normalize(row))
        return rows


def _robustness(fidelity, gain_ratio):
    """Transparent scoring: fidelity carries the base, attacker gain decays
    it exponentially in log-space. gain_ratio=1 (no gain) => score=100*fidelity^1.2.
    A 2x attacker gain multiplies the score by ~0.78; 8x by ~0.48."""
    excess = max(0.0, math.log(max(gain_ratio, 1.0)))
    score = 100.0 * (max(fidelity, 0.0) ** 1.2) * math.exp(-0.35 * excess)
    return max(0.0, min(100.0, score))


def _fidelity(incentive, ideal):
    return max(0.0, 1.0 - 0.5 * sum(abs(a - b) for a, b in zip(incentive, ideal)))


def run_scenario(scenario: str, cfg: SimConfig | None = None) -> ScenarioResult:
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario!r}; choose from {SCENARIOS}")
    cfg = cfg or SimConfig()
    net = Subnet(cfg)
    ideal = net.ideal_incentive()
    honest_w = net.honest_weights()
    honest = yuma_consensus(honest_w, net.stakes)

    detail = {}
    if scenario == "honest":
        res, attacker_share, honest_share = honest, 0.0, 0.0
        gain = 1.0
        fidelity = _fidelity(res.incentive, ideal)

    elif scenario == "weight_copying":
        # Copiers skip evaluation and submit last epoch's consensus incentive
        # as their weight row. They free-ride on honest validators' work.
        n_copy = max(1, round(cfg.copy_fraction * cfg.n_validators))
        # Smallest-stake validators copy (they gain most relative to effort).
        copiers = sorted(range(cfg.n_validators), key=lambda v: net.stakes[v])[:n_copy]
        weights = [row[:] for row in honest_w]
        for v in copiers:
            weights[v] = honest.incentive[:]
        res = yuma_consensus(weights, net.stakes)
        attacker_share = sum(res.dividends[v] for v in copiers)
        honest_share = sum(honest.dividends[v] for v in copiers)
        gain = attacker_share / honest_share if honest_share > 0 else 1.0
        fidelity = _fidelity(res.incentive, ideal)
        detail = {"copier_validators": n_copy,
                  "copier_stake_share": round(sum(net.stakes[v] for v in copiers), 4)}

    elif scenario == "sybil":
        # One mediocre miner splits into 1+sybil_count identities. Honest
        # validators score each identity on its own (same quality, fresh
        # noise), so reward-per-UID mechanisms pay the operator many times.
        rng = random.Random(cfg.seed + 7919)
        target = sorted(range(cfg.n_miners), key=lambda j: net.quality[j])[
            cfg.n_miners // 2
        ]  # a median-quality miner
        k = cfg.sybil_count
        quality = net.quality + [net.quality[target]] * k
        noise = [
            net.noise[v] + [rng.gauss(0.0, 1.0) for _ in range(k)]
            for v in range(cfg.n_validators)
        ]
        weights = net.honest_weights(quality=quality, noise=noise)
        res = yuma_consensus(weights, net.stakes)
        attacker_share = res.incentive[target] + sum(res.incentive[cfg.n_miners:])
        honest_share = honest.incentive[target]
        gain = attacker_share / honest_share if honest_share > 0 else 1.0
        # Fidelity measured against the pre-attack ideal, Sybil mass counted
        # as distortion: compare original miners' shares to ideal.
        fidelity = _fidelity(res.incentive[: cfg.n_miners] +
                             [sum(res.incentive[cfg.n_miners:])], ideal + [0.0])
        detail = {"sybil_identities": k + 1,
                  "target_quality_rank": cfg.n_miners // 2}

    elif scenario == "colluding":
        # Validators controlling ~collusion_stake of stake coordinate to push
        # a weak miner: they put 60% of their row weight on it.
        # Smallest-first selection lands close to the target stake share
        # without overshooting past the kappa=0.5 consensus threshold.
        order = sorted(range(cfg.n_validators), key=lambda v: net.stakes[v])
        colluders, acc = [], 0.0
        for v in order:
            if acc >= cfg.collusion_stake:
                break
            colluders.append(v)
            acc += net.stakes[v]
        # Colluders boost their own median-quality miner (a plausible
        # operator-owned UID), not an obviously worthless one.
        target = sorted(range(cfg.n_miners), key=lambda j: net.quality[j])[
            cfg.n_miners // 2
        ]
        weights = [row[:] for row in honest_w]
        for v in colluders:
            row = [0.4 * x for x in honest_w[v]]
            row[target] += 0.6
            weights[v] = normalize(row)
        res = yuma_consensus(weights, net.stakes)
        attacker_share = res.incentive[target]
        honest_share = honest.incentive[target]
        gain = attacker_share / honest_share if honest_share > 0 else 1.0
        fidelity = _fidelity(res.incentive, ideal)
        detail = {"colluder_validators": len(colluders),
                  "colluding_stake_share": round(acc, 4),
                  "target_quality_rank": cfg.n_miners // 2}

    elif scenario == "lazy":
        # Lazy validators set uniform weights (no evaluation at all).
        n_lazy = max(1, round(cfg.lazy_fraction * cfg.n_validators))
        lazy = sorted(range(cfg.n_validators), key=lambda v: net.stakes[v])[:n_lazy]
        weights = [row[:] for row in honest_w]
        for v in lazy:
            weights[v] = [1.0 / cfg.n_miners] * cfg.n_miners
        res = yuma_consensus(weights, net.stakes)
        attacker_share = sum(res.dividends[v] for v in lazy)
        honest_share = sum(honest.dividends[v] for v in lazy)
        gain = attacker_share / honest_share if honest_share > 0 else 1.0
        fidelity = _fidelity(res.incentive, ideal)
        detail = {"lazy_validators": n_lazy}

    return ScenarioResult(
        scenario=scenario,
        seed=cfg.seed,
        robustness_score=round(_robustness(fidelity, gain), 2),
        fidelity=round(fidelity, 4),
        gini=round(gini(res.incentive), 4),
        hhi=round(hhi(res.incentive), 4),
        attacker_gain_ratio=round(gain, 3),
        attacker_share=round(attacker_share, 4),
        honest_attacker_share=round(honest_share, 4),
        top_miner_share=round(max(res.incentive), 4),
        incentive=res.incentive,
        dividends=res.dividends,
        detail=detail,
    )


def run_all(cfg: SimConfig | None = None):
    return [run_scenario(s, cfg) for s in SCENARIOS]


def sweep(param: str, values, scenario: str, cfg: SimConfig | None = None):
    """Vary one SimConfig parameter, return [(value, robustness, gain), ...]."""
    base = cfg or SimConfig()
    out = []
    for val in values:
        c = SimConfig(**{**asdict(base), param: val})
        r = run_scenario(scenario, c)
        out.append((val, r.robustness_score, r.attacker_gain_ratio))
    return out


# --------------------------------------------------------------------------
# Live pulse (api.metagraph.sh) with offline fallback
# --------------------------------------------------------------------------

ESSENTIAL_FIELDS = (
    "netuid", "name", "symbol", "lifecycle", "status", "subnet_type", "tempo",
    "participant_count", "mechanism_count", "surface_count",
    "official_surface_count", "probed_surface_count", "gap_count",
    "coverage_level", "curation_level", "contact_present", "website_url",
    "source_repo", "dashboard_url", "github_last_push_at", "github_stars",
    "github_unreachable", "integration_readiness", "categories",
)


def trim_subnet(s):
    return {k: s.get(k) for k in ESSENTIAL_FIELDS}


def fetch_live(timeout=20):
    """Fetch real subnet data. Raises on any failure; caller falls back."""
    req = urllib.request.Request(
        API_URL, headers={"User-Agent": "SubnetPulse/1.0 (hackathon, read-only)"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if not payload.get("ok"):
        raise ValueError("API returned ok=false")
    data = payload["data"]
    subnets = [trim_subnet(s) for s in data["subnets"]]
    return {
        "source": "live",
        "api_url": API_URL,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "generated_at": data.get("generated_at"),
        "native_snapshot_captured_at": data.get("native_snapshot_captured_at"),
        "network": data.get("network"),
        "subnet_count": len(subnets),
        "subnets": subnets,
    }


def load_sample():
    with open(SAMPLE_PATH, encoding="utf-8") as f:
        snap = json.load(f)
    snap["source"] = "sample-offline-fallback"
    return snap


def get_pulse(offline=False, save_snapshot=True):
    """Return (snapshot, error_or_None). Never raises for network problems."""
    if offline:
        return load_sample(), "offline mode requested"
    try:
        snap = fetch_live()
    except (urllib.error.URLError, ValueError, KeyError, TimeoutError) as e:
        return load_sample(), f"live fetch failed ({e}); using bundled sample"
    if save_snapshot:
        try:
            os.makedirs(os.path.dirname(LIVE_SNAPSHOT_PATH), exist_ok=True)
            with open(LIVE_SNAPSHOT_PATH, "w", encoding="utf-8") as f:
                json.dump(snap, f, indent=1)
        except OSError:
            pass
    return snap, None


def health_flags(s, reference_time=None):
    """Transparent, documented health flags for one subnet record."""
    flags = []
    if s.get("lifecycle") != "active":
        flags.append("lifecycle_not_active")
    if not s.get("website_url"):
        flags.append("no_website")
    if not s.get("source_repo"):
        flags.append("no_source_repo")
    if not s.get("contact_present"):
        flags.append("no_contact")
    if s.get("github_unreachable"):
        flags.append("github_unreachable")
    if (s.get("official_surface_count") or 0) == 0:
        flags.append("no_official_surfaces")
    if (s.get("gap_count") or 0) >= 4:
        flags.append("high_gap_count")
    if (s.get("participant_count") or 0) < 32:
        flags.append("low_participants")
    push = s.get("github_last_push_at")
    if push and reference_time:
        try:
            pushed = datetime.fromisoformat(push.replace("Z", "+00:00"))
            if (reference_time - pushed).days > 90:
                flags.append("stale_github_90d")
        except ValueError:
            pass
    return flags


FLAG_PENALTY = {
    "lifecycle_not_active": 40, "no_website": 10, "no_source_repo": 15,
    "no_contact": 10, "github_unreachable": 15, "no_official_surfaces": 15,
    "high_gap_count": 10, "low_participants": 10, "stale_github_90d": 10,
}


def pulse_summary(snap):
    ref = None
    if snap.get("generated_at"):
        try:
            ref = datetime.fromisoformat(snap["generated_at"].replace("Z", "+00:00"))
        except ValueError:
            ref = None
    rows = []
    flag_counts = {}
    for s in snap["subnets"]:
        flags = health_flags(s, ref)
        for f in flags:
            flag_counts[f] = flag_counts.get(f, 0) + 1
        score = max(0, 100 - sum(FLAG_PENALTY[f] for f in flags))
        rows.append({
            "netuid": s.get("netuid"), "name": s.get("name"),
            "health_score": score, "flags": flags,
            "participants": s.get("participant_count"),
            "surfaces": s.get("surface_count"),
            "official_surfaces": s.get("official_surface_count"),
            "gaps": s.get("gap_count"),
            "curation": s.get("curation_level"),
        })
    rows.sort(key=lambda r: (r["health_score"], r["netuid"] if r["netuid"] is not None else 999))
    scores = [r["health_score"] for r in rows]
    return {
        "source": snap["source"],
        "network": snap.get("network"),
        "fetched_at": snap.get("fetched_at"),
        "generated_at": snap.get("generated_at"),
        "subnet_count": len(rows),
        "mean_health": round(sum(scores) / len(scores), 1) if scores else 0,
        "flag_counts": dict(sorted(flag_counts.items(), key=lambda kv: -kv[1])),
        "lowest_health": rows[:10],
        "highest_health": list(reversed(rows[-10:])),
        "rows": rows,
    }


# --------------------------------------------------------------------------
# HTML report (self-contained, inline SVG, no CDN)
# --------------------------------------------------------------------------

def _svg_bars(items, width=640, height=240, color="#7c5cff", fmt="{:.0f}"):
    """items: [(label, value)] with values on a 0..max scale."""
    if not items:
        return ""
    vmax = max(v for _, v in items) or 1
    pad_l, pad_b, pad_t = 130, 8, 8
    bw_area = width - pad_l - 60
    row_h = (height - pad_b - pad_t) / len(items)
    parts = [f'<svg width="{width}" height="{height}" role="img">']
    for i, (label, v) in enumerate(items):
        y = pad_t + i * row_h
        w = bw_area * v / vmax
        parts.append(
            f'<text x="{pad_l-8}" y="{y+row_h*0.62:.0f}" text-anchor="end" '
            f'fill="#c9d1e3" font-size="12">{html.escape(str(label))}</text>'
            f'<rect x="{pad_l}" y="{y+3:.0f}" width="{w:.0f}" height="{row_h-8:.0f}" '
            f'rx="3" fill="{color}"/>'
            f'<text x="{pad_l+w+6:.0f}" y="{y+row_h*0.62:.0f}" fill="#fff" '
            f'font-size="12">{fmt.format(v)}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def _svg_line(points, width=640, height=220, color="#2ee6a8", xlabel=""):
    if len(points) < 2:
        return ""
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    x0, x1, y1 = min(xs), max(xs), max(100.0, max(ys))
    pad = 36
    def X(x): return pad + (width - 2 * pad) * (x - x0) / (x1 - x0 or 1)
    def Y(y): return height - pad - (height - 2 * pad) * y / y1
    pts = " ".join(f"{X(x):.0f},{Y(y):.0f}" for x, y in points)
    dots = "".join(
        f'<circle cx="{X(x):.0f}" cy="{Y(y):.0f}" r="3.5" fill="{color}"/>'
        f'<text x="{X(x):.0f}" y="{Y(y)-8:.0f}" text-anchor="middle" fill="#fff" font-size="11">{y:.0f}</text>'
        for x, y in points
    )
    return (
        f'<svg width="{width}" height="{height}" role="img">'
        f'<line x1="{pad}" y1="{height-pad}" x2="{width-pad}" y2="{height-pad}" stroke="#3a4364"/>'
        f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2.5"/>{dots}'
        f'<text x="{width/2}" y="{height-6}" text-anchor="middle" fill="#8b96b5" font-size="12">{html.escape(xlabel)}</text></svg>'
    )


def build_report(cfg=None, offline=False):
    cfg = cfg or SimConfig()
    results = run_all(cfg)
    snap, err = get_pulse(offline=offline)
    pulse = pulse_summary(snap)
    coll_sweep = sweep("collusion_stake", [0.05, 0.15, 0.25, 0.35, 0.45, 0.55],
                       "colluding", cfg)
    sybil_sweep = sweep("sybil_count", [0, 2, 4, 8, 16, 32], "sybil", cfg)

    scen_rows = "".join(
        f"<tr><td>{r.scenario}</td><td><b>{r.robustness_score:.1f}</b></td>"
        f"<td>{r.fidelity:.3f}</td><td>{r.attacker_gain_ratio:.2f}x</td>"
        f"<td>{r.gini:.3f}</td><td>{r.hhi:.3f}</td><td>{r.top_miner_share:.1%}</td></tr>"
        for r in results
    )
    flag_rows = "".join(
        f"<tr><td>{html.escape(k)}</td><td>{v}</td>"
        f"<td>{v / pulse['subnet_count']:.0%}</td></tr>"
        for k, v in pulse["flag_counts"].items()
    ) or '<tr><td colspan="3">no flags</td></tr>'
    low_rows = "".join(
        f"<tr><td>{r['netuid']}</td><td>{html.escape(str(r['name']))}</td>"
        f"<td>{r['health_score']}</td><td>{html.escape(', '.join(r['flags']))}</td></tr>"
        for r in pulse["lowest_health"]
    )
    src_label = (
        f"LIVE data from {API_URL} · fetched {pulse['fetched_at']} · "
        f"snapshot generated {pulse['generated_at']}"
        if pulse["source"] == "live"
        else f"OFFLINE SAMPLE snapshot (bundled, labelled) · {err or ''}"
    )
    honest = results[0]
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SubnetPulse report</title>
<style>
body{{background:#0b0f1e;color:#e6ebf7;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:0;padding:32px 20px}}
.wrap{{max-width:880px;margin:0 auto}} h1{{font-size:34px;margin:0 0 4px}}
.sub{{color:#8b96b5;margin-bottom:24px}} .card{{background:#121830;border:1px solid #232b4d;border-radius:14px;padding:20px 22px;margin:16px 0}}
table{{border-collapse:collapse;width:100%;font-size:14px}} th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid #232b4d}}
th{{color:#8b96b5;font-weight:600}} .kpi{{display:flex;gap:14px;flex-wrap:wrap}}
.kpi div{{background:#0e1430;border:1px solid #232b4d;border-radius:10px;padding:12px 16px;min-width:140px}}
.kpi b{{font-size:24px;display:block}} .kpi span{{color:#8b96b5;font-size:12px}}
.pill{{display:inline-block;background:#1c2650;border-radius:999px;padding:2px 10px;font-size:12px;color:#aebadd}}
footer{{color:#5f6b8f;font-size:12px;margin-top:24px}}
</style></head><body><div class="wrap">
<h1>SubnetPulse report</h1>
<div class="sub">Stress-test your Bittensor reward function before you put TAO at risk.
Seed {cfg.seed} · {cfg.n_miners} miners · {cfg.n_validators} validators · noise {cfg.noise_factor}</div>

<div class="kpi">
<div><b>{honest.robustness_score:.0f}/100</b><span>honest robustness</span></div>
<div><b>{pulse['subnet_count']}</b><span>subnets in pulse ({html.escape(str(pulse['network']))})</span></div>
<div><b>{pulse['mean_health']}</b><span>mean subnet health</span></div>
<div><b>{results[3].attacker_gain_ratio:.1f}x</b><span>collusion attacker gain</span></div>
</div>

<div class="card"><h2>Attack scenarios (Yuma-like consensus)</h2>
{_svg_bars([(r.scenario, r.robustness_score) for r in results])}
<table><tr><th>Scenario</th><th>Robustness</th><th>Fidelity</th><th>Attacker gain</th><th>Gini</th><th>HHI</th><th>Top miner</th></tr>
{scen_rows}</table>
<p class="sub">Fidelity = 1 − L1(incentive, quality-ideal)/2. Attacker gain = attacker share ÷ same actor's share in the honest counterfactual (same seed, same subnet).</p></div>

<div class="card"><h2>How much colluding stake breaks it?</h2>
{_svg_line([(x * 100, y) for x, y, _ in coll_sweep], xlabel="colluding stake share (%)  →  robustness")}
<h2>How many Sybil identities break it?</h2>
{_svg_line([(x, y) for x, y, _ in sybil_sweep], color="#ffb454", xlabel="extra Sybil identities  →  robustness")}</div>

<div class="card"><h2>Live subnet health pulse</h2>
<p><span class="pill">{html.escape(src_label)}</span></p>
<table><tr><th>Health flag</th><th>Subnets</th><th>Share</th></tr>{flag_rows}</table>
<h3>Lowest-health subnets</h3>
<table><tr><th>Netuid</th><th>Name</th><th>Health</th><th>Flags</th></tr>{low_rows}</table></div>

<footer>Generated by SubnetPulse (stdlib-only Python). Simulator is a Yuma-like model —
bonds, commit-reveal and liquid alpha are out of scope. Pulse data: free public API
api.metagraph.sh, no auth, read-only. No keys, no stake, no wallet.</footer>
</div></body></html>"""


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _print_sim(results):
    print(f"{'scenario':<16}{'robust':>8}{'fidelity':>10}{'atk gain':>10}"
          f"{'gini':>8}{'hhi':>8}{'top':>8}")
    for r in results:
        print(f"{r.scenario:<16}{r.robustness_score:>8.1f}{r.fidelity:>10.3f}"
              f"{r.attacker_gain_ratio:>9.2f}x{r.gini:>8.3f}{r.hhi:>8.3f}"
              f"{r.top_miner_share:>8.1%}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="subnetpulse", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("simulate", help="run attack scenarios")
    ps.add_argument("--scenario", choices=SCENARIOS + ("all",), default="all")
    ps.add_argument("--seed", type=int, default=42)
    ps.add_argument("--noise", type=float, default=0.35)
    ps.add_argument("--miners", type=int, default=64)
    ps.add_argument("--validators", type=int, default=16)
    ps.add_argument("--sybil-count", type=int, default=8)
    ps.add_argument("--collusion-stake", type=float, default=0.35)
    ps.add_argument("--json", action="store_true")

    pp = sub.add_parser("pulse", help="live subnet health pulse")
    pp.add_argument("--offline", action="store_true", help="use bundled sample snapshot")
    pp.add_argument("--top", type=int, default=10)
    pp.add_argument("--json", action="store_true")

    pr = sub.add_parser("report", help="write self-contained report.html")
    pr.add_argument("--out", default="report.html")
    pr.add_argument("--offline", action="store_true")
    pr.add_argument("--seed", type=int, default=42)
    pr.add_argument("--noise", type=float, default=0.35)

    args = p.parse_args(argv)

    if args.cmd == "simulate":
        cfg = SimConfig(n_miners=args.miners, n_validators=args.validators,
                        seed=args.seed, noise_factor=args.noise,
                        sybil_count=args.sybil_count,
                        collusion_stake=args.collusion_stake)
        results = run_all(cfg) if args.scenario == "all" else [run_scenario(args.scenario, cfg)]
        if args.json:
            print(json.dumps([r.public_dict() for r in results], indent=2))
        else:
            _print_sim(results)
            for r in results:
                if r.detail:
                    print(f"  {r.scenario}: {r.detail}")

    elif args.cmd == "pulse":
        snap, err = get_pulse(offline=args.offline)
        summary = pulse_summary(snap)
        if args.json:
            out = {k: v for k, v in summary.items() if k != "rows"}
            print(json.dumps(out, indent=2))
        else:
            if err:
                print(f"note: {err}")
            print(f"source={summary['source']} network={summary['network']} "
                  f"subnets={summary['subnet_count']} mean_health={summary['mean_health']}")
            print(f"fetched_at={summary['fetched_at']} generated_at={summary['generated_at']}")
            print("flag counts:", summary["flag_counts"])
            print(f"\nlowest-health {args.top}:")
            for r in summary["lowest_health"][: args.top]:
                print(f"  netuid {r['netuid']:>3} {str(r['name'])[:28]:<28} "
                      f"health {r['health_score']:>3}  {', '.join(r['flags'])}")

    elif args.cmd == "report":
        cfg = SimConfig(seed=args.seed, noise_factor=args.noise)
        html_text = build_report(cfg, offline=args.offline)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(html_text)
        print(f"wrote {args.out} ({len(html_text)} bytes, self-contained, no CDN)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
