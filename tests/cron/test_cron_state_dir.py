"""Cron runtime state must be separable from the managed Hermes home."""

import json
import os
from pathlib import Path
import subprocess
import sys


def test_hermes_cron_dir_routes_all_mutable_cron_files(tmp_path):
    repo_root = Path(__file__).resolve().parents[2]
    managed_home = tmp_path / "managed" / ".hermes"
    state_dir = tmp_path / "state" / "cron"
    env = os.environ.copy()
    env.update(
        {
            "HERMES_HOME": str(managed_home),
            "HERMES_CRON_DIR": str(state_dir),
            "PYTHONPATH": str(repo_root),
        }
    )
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import json; from cron import jobs; "
                "print(json.dumps([str(jobs.CRON_DIR), str(jobs.JOBS_FILE), "
                "str(jobs.OUTPUT_DIR), str(jobs.TICKER_HEARTBEAT_FILE), "
                "str(jobs.TICKER_SUCCESS_FILE)]))"
            ),
        ],
        cwd=repo_root,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )

    paths = json.loads(probe.stdout)
    assert paths == [
        str(state_dir),
        str(state_dir / "jobs.json"),
        str(state_dir / "output"),
        str(state_dir / "ticker_heartbeat"),
        str(state_dir / "ticker_last_success"),
    ]
