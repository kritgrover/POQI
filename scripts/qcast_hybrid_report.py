"""Package or verify the portable results of the matched routing experiment."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import gzip
import hashlib
import json
from pathlib import Path
import shutil

from scripts.qcast_hybrid_study import Cell, summarize


TABLES = ("cells.csv.gz", "paired.csv.gz")


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_raw(directory, raw_directory, workers=4):
    """Verify every retained uncompressed event stream against its seed's digest."""
    with gzip.open(directory/"runs.jsonl.gz", "rt", encoding="utf-8") as stream:
        runs = [json.loads(line) for line in stream]
    expected = {f"{row['cell']}-{row['seed']}-{row['arm']}.json.gz": row["raw_sha256"] for row in runs}
    if len(expected) != len(runs) or {p.name for p in raw_directory.glob("*.json.gz")} != expected.keys():
        raise ValueError("unexpected, missing or duplicate raw trajectory")

    def check(item):
        name, digest = item
        with gzip.open(raw_directory/name, "rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError(f"raw event stream hash mismatch for {name}")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for _ in pool.map(check, expected.items()):
            pass
    return len(expected)


def verify_tables(directory):
    protocol = json.loads((directory/"protocol.json").read_bytes())
    with gzip.open(directory/"runs.jsonl.gz", "rt", encoding="utf-8") as stream:
        observations = [json.loads(line) for line in stream]
    cells = [Cell(**row) for row in protocol["cells"]]
    summaries = summarize(cells, protocol["seeds"], observations)
    for name, rows in zip(TABLES, summaries):
        with gzip.open(directory/name, "rt", encoding="utf-8", newline="") as stream:
            reader = csv.DictReader(stream)
            for actual, expected in zip(reader, rows, strict=True):
                if any(actual[k] != ("" if value is None else str(value)) for k, value in expected.items()):
                    raise ValueError(f"calculated table differs in {name} at {expected['cell']}")
    return {"trajectories": len(observations), "slots": len(observations)*protocol["horizon"],
            "seeds": len(protocol["seeds"]), "cells": len(cells),
            "summary_rows": len(summaries[0]), "paired_rows": len(summaries[1])}


def package(source, destination):
    source = source.resolve()
    metrics = verify_tables(source)
    files = ["protocol.json", "runs.jsonl.gz", *TABLES]
    if (source/"service.png").exists():
        files.append("service.png")
    destination.mkdir(parents=True, exist_ok=False)
    for name in files:
        shutil.copyfile(source/name, destination/name)
    manifest = {"measurement": metrics, "sha256": {name: sha256(destination/name) for name in files}}
    (destination/"release.json").write_text(json.dumps(manifest, indent=2)+"\n", encoding="utf-8")
    return manifest


def verify(directory):
    manifest = json.loads((directory/"release.json").read_bytes())
    for name, expected in manifest["sha256"].items():
        if sha256(directory/name) != expected:
            raise ValueError(f"release hash mismatch for {name}")
    if manifest["measurement"] != verify_tables(directory):
        raise ValueError("release measurement disagrees with observations")
    return manifest["measurement"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--package", type=Path, help="write a new portable evidence directory")
    parser.add_argument("--raw", type=Path, help="also validate all retained raw trajectory hashes")
    args = parser.parse_args()
    report = package(args.directory, args.package)["measurement"] if args.package else verify(args.directory)
    if args.raw:
        report["raw_hashes_verified"] = verify_raw(args.directory, args.raw)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
