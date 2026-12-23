"""Frozen, task-local #178 reference fitness for bounded research episodes."""

from __future__ import annotations

import random
from collections import Counter
from fractions import Fraction
from itertools import product
from pathlib import Path

import core.price_volume_agents as m1
from core.price_volume_episodes import (
    P0_HASH, EpisodeSpec, _compare, _measurement_bindings, _measurements, _record_once,
)
from core.price_volume_evaluation import EPISODE_DISCOVERY, M1_PAIRED, SCENARIOS, _number
from core.price_volume_research import PolicySpec

VERSION = "researcher-fitness/reference-win-v1"
GRID_VERSION = "price-volume-reference-grid/v1"
REFERENCE_SEED = 172
BANK_SIZE = 8192


def _policy_space():
    return {
        m1.policy_hash(policy): policy
        for values in product(*m1.STRATEGY_GRAMMAR.values())
        for policy in [PolicySpec(**dict(zip(m1.STRATEGY_GRAMMAR, values, strict=True)))]
    }


def measure_grid(output: Path, data_root: Path, spec: EpisodeSpec) -> dict:
    """Measure the existing grammar once per task. Keep oracle receipts in the assessor."""
    output, data_root = output.resolve(), data_root.resolve()
    if output.is_relative_to(data_root) or data_root.is_relative_to(output):
        raise ValueError("reference output must be separate from market inputs")
    data, scope = _measurements(data_root, spec)
    identity = {
        "version": GRID_VERSION, "scope": scope, "strategy_profile": M1_PAIRED.pin(),
        "grammar": m1.STRATEGY_GRAMMAR,
    }
    rows = {}
    scope_hash = m1.content_hash(scope)
    with m1.campaign_lock(output):
        journal = (
            m1.CampaignJournal(output) if (output / "events.sqlite3").is_file()
            else m1.CampaignJournal(output, create_identity=identity)
        )
        if m1.content_hash(journal.read("campaign_started")[0]["payload"]["identity"]) != m1.content_hash(identity):
            raise m1.CampaignBlocked("reference grid input or profile changed")
        policies = _policy_space()
        for key in [P0_HASH, *sorted(policies.keys() - {P0_HASH})]:
            policy = policies[key]
            raw = m1._policy_receipts(
                journal, data=data, policy=policy, start=spec.start, end=spec.end,
                receipt_prefix=key, receipt_scope_sha256=scope_hash,
            )
            binding = _measurement_bindings(journal, key, raw)
            evaluated = {"policy": policy, "bindings": binding}
            if key == P0_HASH:
                baseline = evaluated
            score = _compare(M1_PAIRED, scope, baseline, evaluated)
            if not score["comparable"]:
                raise m1.CampaignBlocked(f"reference policy {key} has incomplete or incompatible measurements")
            rows[key] = _record_once(journal, "reference_score", key, {
                "key": score["search_key"], "m1_gain": score["legacy_m1_utility"],
                "receipt_sha256": {scenario: row["result_sha256"] for scenario, row in binding.items()},
            })
    return {**identity, "rows": rows, "scenario_backtests": len(policies) * len(SCENARIOS)}


def _neighbors(policies):
    settings = {key: tuple(m1.policy_primitive(policy).values()) for key, policy in policies.items()}
    return {
        key: {other for other in settings if sum(a != b for a, b in zip(row, settings[other], strict=True)) == 1}
        for key, row in settings.items()
    }


def _next(neighbors, seen, mode):
    reachable = neighbors[P0_HASH].copy()
    if mode == "multi-step":
        for key in seen:
            reachable.update(neighbors[key])
    return sorted(reachable - seen - {P0_HASH})


def _distribution(grid, spec, *, seed, draws):
    rows = grid["rows"]
    neighbors = _neighbors(_policy_space())
    outcomes = Counter()

    def add(path, mass):
        best = max(tuple(rows[key]["key"]) for key in path)
        gain = max(rows[key]["m1_gain"] for key in path)
        outcomes[best, gain] += mass

    def enumerate_paths(seen, mass):
        if len(seen) == spec.slots:
            add(seen, mass)
            return
        choices = _next(neighbors, seen, spec.mode)
        for key in choices:
            enumerate_paths(seen | {key}, mass / len(choices))

    if draws is None:
        if spec.slots > 3:
            raise ValueError("exact reference enumeration is bounded to three slots")
        enumerate_paths(set(), Fraction(1))
    else:
        if type(draws) is not int or draws < 1:
            raise ValueError("the seeded reference requires a positive draw count")
        for draw in range(draws):
            seen = set()
            for slot in range(1, spec.slots + 1):
                rng = random.Random(f"{seed + draw}:{slot}")
                seen.add(rng.choice(_next(neighbors, seen, spec.mode)))
            add(seen, 1)
        outcomes = {item: Fraction(count, draws) for item, count in outcomes.items()}
    return [
        {"key": list(key), "m1_gain": gain, "weight": [mass.numerator, mass.denominator]}
        for (key, gain), mass in sorted(outcomes.items())
    ]


def freeze_reference(grid, spec: EpisodeSpec, *, seed=REFERENCE_SEED, draws=None) -> dict:
    scope = grid["scope"]
    if (
        grid["version"] != GRID_VERSION or grid["strategy_profile"] != M1_PAIRED.pin()
        or set(grid["rows"]) != set(_policy_space())
        or (scope["panel"]["start"], scope["panel"]["end"], scope["panel"]["evidence_scope"])
        != (spec.start, spec.end, spec.role)
    ):
        raise ValueError("reference grid does not match the authorized task and strategy profile")
    body = {
        "version": VERSION, "measurement_scope_sha256": m1.content_hash(scope),
        "grid_sha256": m1.content_hash(grid), "strategy_profile": M1_PAIRED.pin(),
        "researcher_profile": EPISODE_DISCOVERY.pin(), "mode": spec.mode, "slots": spec.slots,
        "reference_policy": "uniform over distinct untested policies reachable by one authorized edit",
        "method": "exact" if draws is None else "seeded", "seed": None if draws is None else seed,
        "draws": draws, "scenario_backtests_per_trajectory": 2 * (1 + spec.slots),
        "distribution": _distribution(grid, spec, seed=seed, draws=draws),
    }
    return {**body, "reference_sha256": m1.content_hash(body)}


def _rank_key(key):
    return (
        isinstance(key, list) and len(key) == 3 and type(key[0]) is int and key[0] in (0, 1, 2)
        and all(_number(value) for value in key[1:])
    )


def load_distribution(reference):
    if reference.get("version") != VERSION or reference.get("reference_sha256") != m1.content_hash({
        key: value for key, value in reference.items() if key != "reference_sha256"
    }):
        raise ValueError("reference identity changed")
    distribution = Counter()
    for row in reference["distribution"]:
        if not _rank_key(row["key"]):
            raise ValueError("reference strategy key is invalid")
        weight = Fraction(*row["weight"])
        if weight <= 0:
            raise ValueError("reference outcome weights must be positive")
        distribution[tuple(row["key"])] += weight
    if sum(distribution.values()) != 1:
        raise ValueError("reference probabilities must sum to one")
    return distribution


def _probabilities(key, distribution):
    own = tuple(key)
    win = sum(mass for other, mass in distribution.items() if own > other)
    tie = distribution.get(own, Fraction(0))
    return {"fitness": float(win + tie / 2), "win_probability": float(win), "tie_probability": float(tie)}


def score_episode(report, reference):
    identity = report["identity"]
    spec = identity["spec"]
    if (
        reference["measurement_scope_sha256"] != m1.content_hash(identity["measurement_scope"])
        or reference["strategy_profile"] != identity["strategy_profile"]
        or reference["researcher_profile"] != identity["researcher_profile"]
        or (reference["mode"], reference["slots"]) != (spec["mode"], spec["slots"])
    ):
        raise ValueError("researcher fitness requires the same task, profiles, parent access and slot budget")
    distribution = load_distribution(reference)
    result = report["researcher_evaluation"]
    key = result["best_observed_shadow_key"]
    base = {
        "reference_sha256": reference["reference_sha256"], "best_observed_key": key,
        "best_eligible_m1_gain": result["best_eligible_m1_gain"],
    }
    if report["status"] != "complete" or result["unsettled_slots"] or result["noncomparable_measurements"]:
        return {**base, "status": "missing", "fitness": None, "win_probability": None, "tie_probability": None}
    if key is None:
        return {
            **base, "status": "settled_no_rankable_proposal",
            "fitness": 0.0, "win_probability": 0.0, "tie_probability": 0.0,
        }
    if not _rank_key(key) or not result["comparable"]:
        raise ValueError("invalid completed episode ranking")
    return {**base, "status": "scored", **_probabilities(key, distribution)}


def reference_discovery(reference):
    mean_m1, zero_mass = Fraction(0), Fraction(0)
    for row in reference["distribution"]:
        mass = Fraction(*row["weight"])
        mean_m1 += Fraction(str(row["m1_gain"])) * mass
        if row["m1_gain"] == 0:
            zero_mass += mass
    return {"m1_zero_probability": float(zero_mass), "mean_best_m1_gain": float(mean_m1)}


def qualify(reference, sensitivity):
    """Report resolution and saturation on conventional trajectories with the M1 floor."""
    distribution, alternative = load_distribution(reference), load_distribution(sensitivity)
    if any(reference[key] != sensitivity[key] for key in (
        "measurement_scope_sha256", "grid_sha256", "mode", "slots", "strategy_profile", "researcher_profile",
    )):
        raise ValueError("reference sensitivity requires matched task and budget")
    floor = Counter()
    for row in reference["distribution"]:
        mass = Fraction(*row["weight"])
        if row["m1_gain"] == 0:
            floor[tuple(row["key"])] += mass
    floor_mass = sum(floor.values())
    scores = {key: _probabilities(key, distribution)["fitness"] for key in set(distribution) | set(alternative)}
    return {
        **reference_discovery(reference),
        "shadow_keys": len(distribution), "m1_zero_shadow_keys": len(floor),
        "shadow_tie_probability": float(sum(mass ** 2 for mass in distribution.values())),
        "shadow_tie_given_two_m1_zeros": (
            float(sum((mass / floor_mass) ** 2 for mass in floor.values())) if floor_mass else None
        ),
        "m1_zero_fitness_range": [min(scores[key] for key in floor), max(scores[key] for key in floor)] if floor else None,
        "probability_fitness_at_or_beyond_005_095": float(sum(
            mass for key, mass in distribution.items() if scores[key] <= .05 or scores[key] >= .95
        )),
        "max_delta_vs_alternate_bank": max(
            abs(score - _probabilities(key, alternative)["fitness"]) for key, score in scores.items()
        ),
    }
