"""Create frozen journal from the trusted project's fixture and evaluator."""
from argparse import ArgumentParser
from pathlib import Path

import core.price_volume_shadow as shadow
from core.price_volume_agents import content_hash
from scripts.research_replay.project import SOURCE_HASHES_SHA256
from tests.conftest import price_volume_market_factory
from tests.test_price_volume_shadow import _at, _inputs, _observation


def generate(directory: Path, *, gap=False, retry_gap=False, open_lot=False):
    if content_hash(shadow._source_hashes()) != SOURCE_HASHES_SHA256:
        raise ValueError("Use the frozen evaluator source for this replay.")
    directory.mkdir(parents=True, exist_ok=False)
    closes = {("AAA", 203): 23.0, ("AAA", 207): 16.0}
    volume = {("AAA", 203): 3200.0}
    if open_lot:
        closes["AAA", 222] = 25.0
        volume["AAA", 222] = 3200.0
    fixture = price_volume_market_factory.__wrapped__()
    data = fixture(tickers=("AAA",), close_overrides=closes, volume_overrides=volume)
    warmup, plan = _inputs(data, 204, 224)
    days = data["sessions"][204:224]
    shadow.register_trial(directory, plan=plan, warmup=warmup, now=_at(data["sessions"][203]))
    for index, day in enumerate(days):
        observation = _observation(data, day)
        if (gap or retry_gap) and index == 7:
            missing = observation | {"bars": [r for r in observation["bars"] if r["ticker"] != "AAA"]}
            report = shadow.record_observation(directory, observation=missing, now=_at(day))
            if report["status"] != "awaiting_observations":
                raise RuntimeError("Synthetic gap was not recorded.")
            if gap:
                break
        shadow.record_observation(directory, observation=observation, now=_at(day))
    if not gap and shadow.settle_trial(directory)["status"] != "settled":
        raise RuntimeError("Synthetic trial did not settle.")
    return directory / "events.sqlite3"


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="Fresh directory, outside the checkout.")
    parser.add_argument("--open-lot", action="store_true", help="Generate the open-position test control.")
    args = parser.parse_args()
    print(generate(args.output.resolve(), open_lot=args.open_lot))
