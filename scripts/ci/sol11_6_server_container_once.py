"""Run the reviewed SOL-11 CLI inside the disposable server container."""

import os
from pathlib import Path
import subprocess
import sys

from sol11_6_trial import check_catalogue, load, report, save


ROOT = Path("/work")
REVIEWED = Path("/trial/reviewed")
MODELS = ("kimi-k3", "grok-4.7")
DESCRIPTION = (
    "Во дворе Илья смотрит на часы 08:15. Затем спешит к автомобилю, спотыкается, "
    "восстанавливает равновесие и спокойно говорит: «Успел»."
)


def quiet_run(command, *, timeout):
    return subprocess.run(command, cwd=REVIEWED, check=False, timeout=timeout,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode


def finish(code, outcome):
    os.environ["SOL11_TRIAL_OUTCOME"] = outcome
    status_path = ROOT / "live-status.json"
    report(ROOT, MODELS)
    diagnostic = load(status_path)
    diagnostic["server_trial_status"] = code
    save(status_path, diagnostic)
    return 0 if outcome == "success" else 1


def main():
    os.umask(0o077)
    try:
        installed = quiet_run(
            [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir",
             "--no-index", "--find-links", "/trial/wheels", "--target", "/work/deps",
             "pymorphy3==2.0.3", "pymorphy3-dicts-ru==2.4.417150.4580142"],
            timeout=120,
        )
        if installed or quiet_run(["node", "--version"], timeout=10):
            return finish("runtime_preflight_failed", "skipped")
        # A fresh interpreter sees the dependencies installed at /work/deps.
        if quiet_run([sys.executable, str(Path(__file__)), "catalogue"], timeout=30):
            return finish("catalogue_preflight_failed", "skipped")
    except (OSError, subprocess.TimeoutExpired):
        return finish("runtime_preflight_failed", "skipped")

    outcome = "cli_failed"
    try:
        result = quiet_run(
            [sys.executable, "-m", "scripts.sol11.live", "--description", DESCRIPTION,
             "--max-calls", "80", "--source-analysis-timeout", "120", "--state", str(ROOT / "private"),
             "--out", str(ROOT / "internal")],
            timeout=1500,
        )
        if result == 0:
            return finish("cli_exited", "success")
    except subprocess.TimeoutExpired:
        outcome = "cli_timeout"
    except OSError:
        pass
    return finish(outcome, "failure")


if __name__ == "__main__":
    if sys.argv[1:] == ["catalogue"]:
        # Imports and the one catalogue GET complete before any model dispatch.
        from scripts.sol11 import live  # noqa: F401

        sys.exit(0 if check_catalogue(ROOT, MODELS) else 1)
    sys.exit(main())
