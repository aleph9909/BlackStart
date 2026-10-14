import subprocess
import sys

import pytest


def test_cli_displays_independent_commands_and_engineering_units() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "services.simulator",
            "--duration-s",
            "2",
            "--dt-s",
            "0.5",
            "--pump-command",
            "0.5",
            "--chiller-command",
            "0.2",
            "--print-every",
            "4",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    lines = result.stdout.splitlines()
    assert lines[0].split() == [
        "time_s",
        "heat_kw",
        "pump_u",
        "chiller_u",
        "flow_kg_s",
        "head_m",
        "dp_kpa",
        "supply_c",
        "return_c",
        "requested_kw",
        "cooling_kw",
    ]
    final = [float(value) for value in lines[-1].split()]
    assert final[:7] == pytest.approx([2, 300, 0.5, 0.2, 10, 5, 49.05])
    assert final[-2:] == pytest.approx([100, 100])


@pytest.mark.parametrize(
    "arguments",
    [
        ["--pump-command", "1.1"],
        ["--chiller-command", "nan"],
        ["--heat-load-kw", "-1"],
        ["--dt-s", "100"],
        ["--duration-s", "1.5"],
        ["--scenario", "acceptance", "--demo-proportional"],
    ],
)
def test_cli_reports_invalid_experiments_as_argument_errors(arguments: list[str]) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "services.simulator", *arguments],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "error:" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize(
    ("mode", "steps", "expected_times"),
    [
        (["--demo-proportional"], 30, [1, 30]),
        (["--scenario", "acceptance"], 240, [1, 61, 121, 181, 240]),
    ],
)
def test_cli_prints_script_changes_but_respects_sampling_for_demo_controller(
    mode: list[str],
    steps: int,
    expected_times: list[float],
) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "services.simulator",
            *mode,
            "--steps",
            str(steps),
            "--print-every",
            str(steps),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    times = [float(line.split()[0]) for line in result.stdout.splitlines()[1:]]
    assert times == expected_times


@pytest.mark.parametrize(
    "flag,value",
    [
        ("--heat-load-kw", "300"),
        ("--pump-command", "0.8"),
        ("--chiller-command", "0.6"),
        ("--heat-load-kw", "400"),
        ("--pump-command", "0"),
        ("--chiller-command", "1"),
    ],
)
def test_controls_scenario_rejects_explicit_ignored_inputs(flag: str, value: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "services.simulator", "--scenario", "controls", f"{flag}={value}"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "controls scenario owns its scripted load/control inputs" in result.stderr
    assert flag in result.stderr
    assert "Traceback" not in result.stderr
