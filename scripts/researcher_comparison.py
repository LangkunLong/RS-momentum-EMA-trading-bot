"""Qualify and compare frozen A0, M1 and GEPA researchers using #179 episodes."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import core.price_volume_agents as m1
from core.price_volume_episodes import MODES, P0_HASH, EpisodeSpec, worker_response
from core.price_volume_fitness import BANK_SIZE, REFERENCE_SEED, freeze_reference, measure_grid, qualify
from core.price_volume_gepa import SearchBudget
from core.price_volume_model import load_model_approval
from core.price_volume_optimization import Task, comparison_plan, load_frozen_search, load_gepa_recovery, run_comparison
from core.price_volume_research import prepare_research_prefix
from scripts.price_volume_episode_demo import prepare_fixture, scripted_worker


def qualify_task(output, data_root, spec, *, manifest_sha256):
    if m1.file_hash(data_root / "bundle_manifest.json") != manifest_sha256:
        raise ValueError("reference preparation requires the expected market manifest digest")
    if output.resolve().is_relative_to(data_root.resolve()) or data_root.resolve().is_relative_to(output.resolve()):
        raise ValueError("reference and market data directories must be separate")
    grid = measure_grid(output / "grid", data_root, spec)
    return qualify_grid(output, grid, spec)


def qualify_grid(output, grid, spec):
    output.mkdir(parents=True, exist_ok=True)
    rows = []
    for mode in MODES:
        for slots in (3, 5):
            base = EpisodeSpec(spec.start, spec.end, mode, slots, role=spec.role)
            reference = freeze_reference(grid, base, draws=None if slots == 3 else BANK_SIZE)
            sensitivity = freeze_reference(grid, base, draws=BANK_SIZE, seed=REFERENCE_SEED + BANK_SIZE)
            (output / f"reference-{mode}-{slots}.json").write_bytes(m1.canonical_json_bytes(reference))
            rows.append({
                "mode": mode, "slots": slots, "method": reference["method"],
                "reference_sha256": reference["reference_sha256"], **qualify(reference, sensitivity),
            })
    result = {
        "version": "price-volume-reference-qualification/v1", "task": grid["scope"],
        "strategy_profile": grid["strategy_profile"], "grid_sha256": m1.content_hash(grid),
        "assessor_executed_scenarios": grid["scenario_backtests"], "provider_calls": 0,
        "seeded_bank_draws": BANK_SIZE, "primary_seed_start": REFERENCE_SEED,
        "sensitivity_seed_start": REFERENCE_SEED + BANK_SIZE, "comparisons": rows,
    }
    (output / "qualification.json").write_bytes(m1.canonical_json_bytes(result))
    return result


def fixture_worker(agent, request, *, runtime, worker_dir):
    if request["phase"] == "self_revision":
        generation = request["generation"]
        return {
            "status": "complete", "usage": {"input_tokens": 1, "output_tokens": 1, "cached_input_tokens": 0},
            "provider_cost_usd": "0", "elapsed_seconds": 0,
            "response": {
                "instruction": f"Fixture revision {generation}.",
                "research_notes": f"Deterministic test of successive revision {generation}.",
                "parent_agent_hash": m1.agent_hash(agent), "evidence_ids": request["evidence_ids"][:1],
                "rationale": "Use the fixture's next predeclared experiment sequence.",
            },
        }
    if agent["instruction"] == "Fixture revision 2.":
        return scripted_worker(agent, request, runtime=runtime, worker_dir=worker_dir)
    choices = (
        ({"volume_multiplier": 1.75}, {"breakout_sessions": 30}, {"exit_sessions": 5})
        if agent["instruction"] == "Fixture revision 1."
        else ({"breakout_sessions": 60}, {"volume_multiplier": 2.0}, {"exit_sessions": 5})
    )
    change = choices[(request["proposal_index"] - 1) % len(choices)]
    return worker_response(request, P0_HASH, change, "Predeclared deterministic proposal.")


def demonstrate(output):
    output = output.resolve()
    prefix = prepare_fixture(output / "fixture")
    tasks = []
    for name, role, start, end in (
        ("fixture-dev", "development", "2021-07-01", "2021-12-31"),
        ("fixture-sel", "selection", "2022-01-03", "2022-12-30"),
    ):
        data = output / "inputs" / name
        if not data.exists():
            prepare_research_prefix(prefix, data, end=end)
        reference_output = output / "assessor" / name
        manifest = m1.file_hash(data / "bundle_manifest.json")
        spec = EpisodeSpec(start, end, "multi-step", role=role)
        grid = measure_grid(reference_output / "grid", data, spec)
        reference = freeze_reference(grid, spec)
        reference_file = reference_output / "reference-multi-step-3.json"
        reference_file.write_bytes(m1.canonical_json_bytes(reference))
        tasks.append(Task(
            name, role, start, end, str(data), manifest, str(reference_file), "#179 chained synthetic market fixture",
        ))
    plan, references = comparison_plan(
        output / "comparison", tasks, slots=3, budget=SearchBudget(2, 1), draws=1,
    )
    report = run_comparison(plan, references, worker=fixture_worker)
    if report["status"] != "complete":
        raise m1.CampaignBlocked(report["interruption"])
    lineage = report["arms"]["gepa"]["gepa"]
    if lineage["parents"] != [[None], [0], [1]] or lineage["best_index"] != 2:
        raise m1.CampaignBlocked("fixture did not demonstrate two successive selected revisions")
    return report


def _plan_options(command, *, independent):
    command.add_argument("--output", type=Path, required=True)
    command.add_argument("--tasks", type=Path, required=True)
    command.add_argument("--approval", type=Path, required=True)
    command.add_argument("--slots", type=int, choices=(3, 5), required=True)
    command.add_argument("--draws", type=int, default=2 if independent else 1)
    if independent:
        command.add_argument("--search", type=Path, required=True)
    else:
        command.add_argument("--generations", type=int, default=2)
        command.add_argument("--mutations", type=int, default=1)
        command.add_argument("--reflection-tokens", type=int, default=8192)
        command.add_argument("--seed", type=int, default=172)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    reference = commands.add_parser("reference")
    reference.add_argument("--output", type=Path, required=True)
    reference.add_argument("--data-root", type=Path, required=True)
    reference.add_argument("--start", required=True)
    reference.add_argument("--end", required=True)
    reference.add_argument("--role", choices=("development", "selection", "independent"), required=True)
    reference.add_argument("--manifest-sha256", required=True)
    synthetic = commands.add_parser("synthetic")
    synthetic.add_argument("--output", type=Path, required=True)
    for name in ("plan", "run", "independent-plan", "independent-run"):
        command = commands.add_parser(name)
        _plan_options(command, independent=name.startswith("independent"))
        if name.endswith("run"):
            command.add_argument("--approved-plan-sha256", required=True)
    for name in ("gepa-recovery-plan", "gepa-recovery-run"):
        command = commands.add_parser(name)
        command.add_argument("--search", type=Path, required=True)
        command.add_argument("--output", type=Path, required=True)
        command.add_argument("--approval", type=Path, required=True)
        if name.endswith("run"):
            command.add_argument("--approved-plan-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "reference":
            result = qualify_task(
                args.output, args.data_root, EpisodeSpec(args.start, args.end, "multi-step", role=args.role),
                manifest_sha256=args.manifest_sha256,
            )
        elif args.command == "synthetic":
            result = demonstrate(args.output)
        else:
            approval = load_model_approval(args.approval, comparison=True)
            if args.command.startswith("gepa-recovery"):
                recovery = load_gepa_recovery(args.search)
                tasks = [Task(**{key: row[key] for key in Task.__dataclass_fields__}) for row in recovery["tasks"].values()]
                plan, references = comparison_plan(
                    args.output, tasks, slots=recovery["slots"], draws=1, budget=SearchBudget(),
                    approval=approval, recovery=recovery,
                )
            else:
                tasks = [Task(**row) for row in json.loads(args.tasks.read_bytes())]
                frozen = load_frozen_search(args.search) if args.command.startswith("independent") else None
                plan, references = comparison_plan(
                    args.output, tasks, slots=args.slots, draws=args.draws, approval=approval, frozen=frozen,
                    budget=SearchBudget(2, 1) if frozen else SearchBudget(args.generations, args.mutations),
                    reflection_tokens=8192 if frozen else args.reflection_tokens, seed=172 if frozen else args.seed,
                )
            result = (
                run_comparison(plan, references, approved_sha256=args.approved_plan_sha256)
                if args.command.endswith("run") else plan
            )
    except (m1.CampaignError, ValueError, OSError, TypeError, KeyError) as exc:
        parser.exit(2, f"{exc}\n")
    print(m1.canonical_json_bytes(result).decode())
    return 2 if result.get("status") == "interrupted" else 0


if __name__ == "__main__":
    raise SystemExit(main())
