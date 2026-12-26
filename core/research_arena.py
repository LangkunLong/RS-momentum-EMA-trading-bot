"""Offline chronological policy-selection prototype; not a portfolio simulator."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from random import Random
from re import fullmatch

from core.price_volume_agents import CampaignJournal, campaign_lock, content_hash

SCHEMA = "research-arena-synthetic/v1"
SCENARIOS = ("base", "stress")
ARMS = ("shown", "masked", "fixed", "seeded", "cash")


def _is_digest(value: object) -> bool:
    return isinstance(value, str) and fullmatch(r"[0-9a-f]{64}", value) is not None


@dataclass(frozen=True)
class Block:
    """Assessor schedule on a simulated clock; receipt digest is not decision input."""

    open_tick: int
    close_tick: int
    release_tick: int
    receipt_sha256: str

    def __post_init__(self) -> None:
        ticks = (self.open_tick, self.close_tick, self.release_tick)
        if any(type(tick) is not int for tick in ticks) or not 1 <= self.open_tick < self.close_tick:
            raise ValueError("invalid block open/close ticks")
        if self.release_tick < self.close_tick:
            raise ValueError("receipt release precedes block close")
        if not _is_digest(self.receipt_sha256):
            raise ValueError("invalid expected receipt digest")


@dataclass(frozen=True)
class ArenaPlan:
    policies: tuple[str, ...]
    blocks: tuple[Block, ...]
    fixed: str = "p0"
    lookback: int = 2
    seed: int = 172

    def __post_init__(self) -> None:
        if (
            type(self.policies) is not tuple
            or any(not isinstance(key, str) or not key for key in self.policies)
            or len(set(self.policies)) != len(self.policies)
            or self.fixed not in self.policies
            or self.fixed == "cash"
            or "cash" not in self.policies
        ):
            raise ValueError("use distinct frozen policy IDs including cash and one fixed risky policy")
        if type(self.lookback) is not int or self.lookback < 1 or type(self.seed) is not int:
            raise ValueError("invalid lookback or seed")
        if type(self.blocks) is not tuple or not self.blocks or any(type(b) is not Block for b in self.blocks):
            raise ValueError("invalid frozen block schedule")
        if any(left.close_tick >= right.open_tick for left, right in zip(self.blocks, self.blocks[1:], strict=False)):
            raise ValueError("blocks overlap or are out of order")


def _validated_receipt(value: object, i: int, plan: ArenaPlan) -> dict:
    if (
        not isinstance(value, dict)
        or set(value) != {"block", "net_bps", "assessor_sha256"}
        or type(value["block"]) is not int
        or value["block"] != i
        or not _is_digest(value["assessor_sha256"])
        or not isinstance(value["net_bps"], dict)
        or set(value["net_bps"]) != set(SCENARIOS)
    ):
        raise ValueError("missing or malformed block receipt")
    for values in value["net_bps"].values():
        if (
            not isinstance(values, dict)
            or set(values) != set(plan.policies)
            or any(type(bps) is not int or bps < -10_000 for bps in values.values())
            or values["cash"] != 0
        ):
            raise ValueError("receipt does not cover the frozen policies and cash")
    if content_hash(value) != plan.blocks[i].receipt_sha256:
        raise ValueError("receipt does not match the frozen block digest")
    return {
        "block": i, "assessor_sha256": value["assessor_sha256"],
        "net_bps": {scenario: values.copy() for scenario, values in value["net_bps"].items()},
    }


def decision_view(
    i: int, policies: tuple[str, ...], prior_stress: dict[int, dict[str, int]], lookback: int, *, show: bool,
) -> dict:
    """Projection for the pure chooser, never a journal/plan/receipt object."""
    history = (
        {block: values.copy() for block, values in sorted(prior_stress.items())[-lookback:]}
        if show else {}
    )
    return {"block": i, "policies": policies, "prior_stress_bps": history}


def _rolling_choice(view: dict) -> str:
    scores = {policy: sum(row[policy] for row in view["prior_stress_bps"].values()) for policy in view["policies"]}
    best = max(scores, key=scores.__getitem__)
    return best if scores[best] > 0 else "cash"


def _commit(i: int, tick: int, plan: ArenaPlan, settled: dict[int, dict]) -> dict:
    prior = {j: receipt["net_bps"]["stress"] for j, receipt in settled.items()}
    masked = decision_view(i, plan.policies, prior, plan.lookback, show=False)
    shown = decision_view(i, plan.policies, prior, plan.lookback, show=True)
    controls = {
        "fixed": plan.fixed,
        "seeded": Random(f"{plan.seed}:{i}").choice(plan.policies),
        "cash": "cash",
    }
    choices = {"shown": _rolling_choice(shown), "masked": _rolling_choice(masked), **controls}
    return {
        "block": i, "decision_tick": tick,
        "arms": {
            arm: {
                "policy": policy,
                "prediction": "positive_net_stress" if policy != "cash" else "abstain",
                "evidence_blocks": list((shown if arm == "shown" else masked)["prior_stress_bps"]),
                "decision_view_sha256": content_hash(shown if arm == "shown" else masked),
            }
            for arm, policy in choices.items()
        },
    }


def run_arena(output: Path, plan: ArenaPlan, reveal: Callable[[int], object]) -> dict:
    """Commit all arms before revealing receipts; resume without reusing slots.

    The assessor-only loader receives a block number only when it is due. It
    must be local and pure. This is an offline protocol, not security isolation
    for arbitrary Python callbacks or a wall-clock timestamp attestation.
    """
    schedule = sorted(
        (tick, phase, i)
        for i, b in enumerate(plan.blocks)
        for tick, phase in ((b.open_tick - 1, 0), (b.release_tick, 1))
    )
    identity = {"schema": SCHEMA, "plan_sha256": content_hash(asdict(plan))}
    commits: dict[int, dict] = {}
    settled: dict[int, dict] = {}
    with campaign_lock(output):
        journal = (
            CampaignJournal(output) if (output / "events.sqlite3").is_file()
            else CampaignJournal(output, create_identity=identity)
        )
        events = journal.read()
        if events[0]["payload"].get("identity") != identity:
            raise ValueError("arena journal identity changed")
        if len(events) - 1 > len(schedule):
            raise ValueError("unexpected extra arena journal events")
        for at, (tick, phase, i) in enumerate(schedule, 1):
            existing = events[at] if at < len(events) else None
            kind = "arena_commit" if phase == 0 else "arena_settle"
            if existing is not None and (existing["event_type"] != kind or existing["sequence"] != at + 1):
                raise ValueError("arena journal event order conflicts with the schedule")
            if phase == 0:
                payload = commits[i] = _commit(i, tick, plan, settled)
            else:
                if i not in commits:
                    raise ValueError("cannot settle without a decision")
                raw = existing["payload"].get("receipt") if existing is not None else reveal(i)
                receipt = settled[i] = _validated_receipt(raw, i, plan)
                payload = {"block": i, "release_tick": tick, "receipt": receipt}
            if existing is None:
                journal.append(kind, payload)
            elif content_hash(existing["payload"]) != content_hash(payload):
                raise ValueError("arena journal event conflicts with the frozen replay")

    rows = [commits[i] for i in range(len(plan.blocks))]
    arms = {}
    for arm in ARMS:
        choices = [row["arms"][arm]["policy"] for row in rows]
        scores = {
            f"sum_net_{scenario}_bps": sum(settled[i]["net_bps"][scenario][policy] for i, policy in enumerate(choices))
            for scenario in SCENARIOS
        }
        arms[arm] = {
            "choices": choices, **scores,
            "switches": sum(a != b for a, b in zip(choices, choices[1:], strict=False)),
            "stress_positive_predictions_missed": sum(
                settled[i]["net_bps"]["stress"][policy] <= 0
                for i, policy in enumerate(choices) if policy != "cash"
            ),
        }
    return {
        "scope": "synthetic-capability-only",
        "plan_sha256": identity["plan_sha256"],
        "decisions": rows,
        "arms": arms,
    }
