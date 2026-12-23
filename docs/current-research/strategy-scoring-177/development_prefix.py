"""Project only the authorized #177 development rows from the supplied archives."""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

from core.price_volume_agents import file_hash
from core.price_volume_research import IDENTITY_COLUMNS, _known_identities

CUTOFF = "2022-12-30"
SOURCE_PINS = {
    "bundle_manifest.json": "0444e4f64dcffe1e74d0d8c18ce4a36ad0edd905ca63370399071558f93c93dc",
    "pit_bundle.sqlite3": "8f93b9047ba99bce190b8c9a7746828db54d5d175f0f8887f38daf2db2a87f0d",
    "pit_price_identity_map.csv": "74549a183868eb15c927933d89d7c50c04b2eb4df6f5f5ee707e1cadbe8a6d35",
    "prices_provenance.json": "3bdb14b3ec1ff74ca9ef5ad50788f2a4ef4243a30460963be9eea264f167905e",
}
SELECTIONS = {
    "price": (
        "CREATE TABLE price AS SELECT trade_date, ticker, open, high, low, close, volume "
        "FROM saved.price WHERE trade_date <= ? ORDER BY trade_date, ticker"
    ),
    "membership": (
        "CREATE TABLE membership AS SELECT effective_date, ticker, member "
        "FROM saved.membership WHERE effective_date <= ? ORDER BY effective_date, ticker"
    ),
}


def checked_member(archive, name):
    payload = archive.read(name)
    if hashlib.sha256(payload).hexdigest() != SOURCE_PINS[name]:
        raise ValueError(f"{name} does not match the published source digest")
    return payload


def write_json(path, value):
    path.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")


def export_prefix(manifest_path, database_archive, metadata_archive, output):
    if file_hash(manifest_path) != SOURCE_PINS["bundle_manifest.json"]:
        raise ValueError("the manifest does not match the published complete-bar v2 source")
    source_manifest = json.loads(manifest_path.read_bytes())
    if source_manifest["bundle_sha256"] != SOURCE_PINS["pit_bundle.sqlite3"]:
        raise ValueError("manifest database digest differs from the source pin")
    output = output.resolve()
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix=".issue177-prefix-", dir=output.parent) as stage:
        staging = Path(stage)
        published = staging / "development"
        published.mkdir()
        database_name = "pit_bundle.sqlite3"
        private_db = staging / database_name
        with ZipFile(database_archive) as archive, archive.open(database_name) as source, private_db.open("xb") as dest:
            shutil.copyfileobj(source, dest)
        if file_hash(private_db) != SOURCE_PINS[database_name]:
            raise ValueError("the archived SQLite file does not match the published digest")
        # Attach the full binary only here. Project fixed columns with explicit bounds in SQLite.
        with closing(sqlite3.connect((published / database_name).as_uri(), uri=True)) as con:
            con.execute("ATTACH DATABASE ? AS saved", (private_db.as_uri() + "?mode=ro&immutable=1",))
            for statement in SELECTIONS.values():
                con.execute(statement, (CUTOFF,))
            con.execute("CREATE TABLE dataset_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            con.executemany("INSERT INTO dataset_metadata VALUES (?, ?)", (
                ("bundle_kind", "price_volume_chronological_prefix_v1"),
                ("data_cutoff", CUTOFF),
                ("universe_selection", "full_period_coverage"),
            ))
            con.commit()
        private_db.unlink()

        with ZipFile(metadata_archive) as archive:
            identities = checked_member(archive, "pit_price_identity_map.csv")
            provenance = json.loads(checked_member(archive, "prices_provenance.json"))
        reader = csv.DictReader(io.StringIO(identities.decode("utf-8-sig"), newline=""))
        if tuple(reader.fieldnames or ()) != IDENTITY_COLUMNS:
            raise ValueError("unexpected identity map header")
        with (published / "pit_price_identity_map.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=IDENTITY_COLUMNS)
            writer.writeheader()
            writer.writerows(_known_identities(list(reader), CUTOFF))
        write_json(published / "prices_provenance.json", {
            key: provenance[key] for key in ("alpaca_feed", "alpaca_adjustment") if key in provenance
        })
        manifest = {
            "bundle_sha256": file_hash(published / database_name),
            "data_cutoff": CUTOFF,
            "non_tradable_reference_symbols": source_manifest["non_tradable_reference_symbols"],
            "metadata": {
                "prices_provenance_sha256": file_hash(published / "prices_provenance.json"),
                "price_identity_map_sha256": file_hash(published / "pit_price_identity_map.csv"),
            },
        }
        write_json(published / "bundle_manifest.json", manifest)
        published.rename(output)
    print(file_hash(output / "bundle_manifest.json"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "database-archive", "metadata-archive", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    export_prefix(args.manifest, args.database_archive, args.metadata_archive, args.output)


if __name__ == "__main__":
    main()
