"""Exercise the display checker's release selection through its command line."""
import csv
import gzip
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
CANONICAL = ROOT / "evidence/phase-b"


@pytest.fixture
def release(tmp_path):
    alternate = tmp_path / "alternate release"
    for relative in ("cycle/tables/cells.csv", "cycle/tables/paired.csv", "common/cells.csv.gz"):
        target = alternate / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(CANONICAL / relative, target)
    return alternate


def run_checker(output, *options):
    return subprocess.run(
        [sys.executable, "-B", "-m", "scripts.phase_b_verify_display", output, *options],
        cwd=ROOT, capture_output=True, text=True,
    )


def test_default_and_identical_alternate_release(tmp_path, release):
    default = tmp_path / "default.json"
    alternate = tmp_path / "alternate.json"
    run_checker(default).check_returncode()
    run_checker(alternate, "--evidence-root", release).check_returncode()
    assert alternate.read_bytes() == default.read_bytes()


@pytest.mark.parametrize(("table", "key", "opener"), [
    ("cycle/tables/cells.csv", {"cell": "n8-m2-t10-bg0-p0.5-s1-load0.1",
                                "arm": "balancing", "metric": "core.satisfaction"}, open),
    ("common/cells.csv.gz", {"cell": "standard-chain-m2-p0.5-t10", "class": "all",
                             "arm": "balancing", "metric": "throughput"}, gzip.open),
])
def test_changed_alternate_metric_fails_only_for_that_release(tmp_path, release, table, key, opener):
    path = release / table
    with opener(path, "rt", encoding="utf-8", newline="") as src:
        reader = csv.DictReader(src)
        fields = reader.fieldnames
        rows = list(reader)
    row, = [row for row in rows if all(row[k] == v for k, v in key.items())]
    assert float(row["mean"]) == 0
    row["mean"] = "0.75"
    with opener(path, "wt", encoding="utf-8", newline="") as dst:
        writer = csv.DictWriter(dst, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

    output = tmp_path / "altered.json"
    result = run_checker(output, "--evidence-root", release)
    assert result.returncode != 0
    assert "printed 0, source " in result.stderr
    assert not output.exists()
    run_checker(tmp_path / "canonical.json").check_returncode()
