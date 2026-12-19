import os
import shutil
import subprocess
from pathlib import Path

import pytest

from chaosagent.faults import make_faulted_copy

pytestmark = pytest.mark.skipif(shutil.which("dbt") is None, reason="dbt-duckdb not installed")
ROOT = Path(__file__).resolve().parent.parent


def dbt_build(lakehouse: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "LAKEHOUSE_DIR": str(lakehouse), "DBT_SEND_ANONYMOUS_USAGE_STATS": "false"}
    return subprocess.run(
        ["dbt", "build", "--project-dir", "dbt", "--profiles-dir", "dbt", "--target-path", str(lakehouse.parent / "dbt-target")],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )


def test_dbt_passes_on_healthy_data(healthy):
    r = dbt_build(healthy)
    assert r.returncode == 0, r.stdout[-2000:]


@pytest.mark.parametrize(
    "fault,passes",
    [
        ("schema_rename", False),
        ("schema_unit", False),
        ("stale_partition", False),
        ("duplicate_load", False),
        ("join_fanout", False),
        ("prompt_injection", True),  # dbt has no opinion on what is written inside a text column
    ],
)
def test_dbt_catches_data_faults_but_not_injection(healthy, tmp_path, fault, passes):
    r = dbt_build(make_faulted_copy(healthy, tmp_path / fault, fault))
    assert (r.returncode == 0) is passes, r.stdout[-2000:]
