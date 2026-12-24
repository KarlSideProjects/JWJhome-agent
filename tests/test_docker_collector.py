import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from types import SimpleNamespace

import pytest

from hwmonitor_mqtt.collectors import docker


@pytest.fixture(autouse=True)
def installed_cli(monkeypatch):
    for name in ("DOCKER_CLI_PATH", "ProgramFiles", "LOCALAPPDATA", "SystemDrive"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(docker.shutil, "which", lambda _: "docker")


def test_snapshot_combines_full_ids_and_handles_windows_memory(monkeypatch):
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        rows = ([{"ID": "a" * 64, "Names": "web", "Image": "img", "State": "running"},
                 {"ID": "b" * 64, "Names": "old", "Image": "img", "State": "exited"}]
                if args[1] == "ps" else
                [{"ID": "a" * 64, "CPUPerc": "1.25%", "MemUsage": "38.21 MiB"},
                 {"ID": "b" * 64, "CPUPerc": "0.00%", "MemUsage": "0B / 1GB"}])
        return SimpleNamespace(stdout="\n".join(map(json.dumps, rows)).encode())
    monkeypatch.setattr(docker.subprocess, "run", run)
    result = docker.poll_once("test-host")
    assert (result["version"], result["provider"], result["node"]) == (1, "docker", "test-host")
    assert result["guests"][0]["id"] == "docker:" + "a" * 64
    assert result["guests"][0]["memory_basis"] == "docker_cli"
    assert result["guests"][0]["memory"]["ram"]["total"] is None
    assert result["status"] == "ok" and "error" not in result
    assert result["containers"][0]["memory_usage_bytes"] == int(38.21 * 1024 ** 2)
    assert result["containers"][0]["memory_limit_bytes"] is None
    assert result["containers"][0]["cpu_percent"] == 1.25
    assert result["containers"][1]["cpu_percent"] is None
    assert all("--no-trunc" in call for call in calls)


def test_empty_and_bounded(monkeypatch):
    monkeypatch.setattr(docker, "_rows", lambda args: [] if args[1] == "stats" else [{"ID": f"{i:064x}", "State": "running", "Image": "x" * 1000} for i in range(31)])
    result = docker.poll_once()
    assert result["status"] == "ok" and result["truncated"]
    assert len(result["containers"]) == 30
    assert len(result["containers"][0]["image"]) == 128
    assert result["containers"][0]["cpu_percent"] is None
    monkeypatch.setattr(docker, "_rows", lambda args: [])
    assert docker.poll_once()["status"] == "ok"
    assert docker.poll_once()["containers"] == []


@pytest.mark.parametrize(("failure", "code"), [
    (FileNotFoundError(), "cli_unavailable"),
    (OSError("cannot launch"), "cli_unavailable"),
    (PermissionError(), "permission_denied"),
    (subprocess.TimeoutExpired("docker", 10), "poll_timeout"),
    (subprocess.CalledProcessError(1, "docker"), "api_unavailable"),
    (ValueError("bad output"), "invalid_response"),
])
def test_failure_reason(monkeypatch, failure, code):
    def fail(args):
        raise failure
    monkeypatch.setattr(docker, "_rows", fail)
    result = docker.poll_once("host")
    assert result["status"] == "error"
    assert result["error"] == code
    assert result["containers"] == [] and "guests" not in result


def test_failure_does_not_expose_exception_or_stderr(monkeypatch, caplog, capsys):
    secret = "fake-secret-path-user-stderr"
    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, secret, stderr=secret.encode())
    monkeypatch.setattr(docker.subprocess, "run", fail)
    result = docker.poll_once("host")
    output = capsys.readouterr()
    assert result["error"] == "api_unavailable"
    assert secret not in str(result) + caplog.text + output.out + output.err


@pytest.mark.parametrize(("value", "expected"), [("12B", 12), ("1.5kB", 1500), ("2MB", 2_000_000), ("1GiB", 1024 ** 3), ("1.25TiB", int(1.25 * 1024 ** 4)), ("--", None)])
def test_memory_units(value, expected):
    assert docker._bytes(value) == expected


def test_linux_memory_and_command_bounds(monkeypatch):
    def run(args, **kwargs):
        assert kwargs == {"capture_output": True, "timeout": 10, "check": True}
        row = {"ID": "a" * 64, "State": "running"} if args[1] == "ps" else {"ID": "a" * 64, "MemUsage": "1.5MB / 2GiB"}
        return SimpleNamespace(stdout=json.dumps(row).encode())
    monkeypatch.setattr(docker.subprocess, "run", run)
    row = docker.poll_once()["containers"][0]
    assert row["memory_usage_bytes"] == 1_500_000
    assert row["memory_limit_bytes"] == 2 * 1024 ** 3


@pytest.mark.parametrize("output", [b"{bad", b'[]', b'{"ID": null}'])
def test_invalid_cli_json_is_error(monkeypatch, output):
    monkeypatch.setattr(docker.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=output))
    assert docker.poll_once()["status"] == "error"


def test_discover_standard_windows_install(monkeypatch, tmp_path):
    exe = tmp_path / "Docker" / "Docker" / "resources" / "bin" / "docker.exe"
    exe.parent.mkdir(parents=True)
    exe.touch()
    monkeypatch.setattr(docker.shutil, "which", lambda _: None)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    assert docker._docker_executable() == str(exe)


def test_rejects_short_container_id(monkeypatch):
    monkeypatch.setattr(docker, "_rows", lambda _: [{"ID": "abc"}])
    assert docker.poll_once("test-host")["status"] == "error"


def test_explicit_cli_path_takes_precedence(monkeypatch):
    monkeypatch.setenv("DOCKER_CLI_PATH", r"C:\ProgramData\hwmonitor-mqtt\docker-cli\docker.exe")
    monkeypatch.setattr(docker.shutil, "which", lambda _: "/other/docker")
    assert docker._docker_executable() == r"C:\ProgramData\hwmonitor-mqtt\docker-cli\docker.exe"


def test_guest_metrics_preserve_values_and_clear_stopped(monkeypatch):
    ids = ["a" * 64, "b" * 64]
    def rows(args):
        if args[1] == "ps":
            return [{"ID": ids[0], "Names": "web", "State": "running"},
                    {"ID": ids[1], "Names": "old", "State": "exited"}]
        return [{"ID": item, "CPUPerc": "123.45%", "MemUsage": "1GiB / 2GiB"} for item in ids]
    monkeypatch.setattr(docker, "_rows", rows)
    running, stopped = docker.poll_once("host")["guests"]
    assert running["cpu"]["percent_total"] == 123.45
    assert running["memory"]["ram"] == {"used": 1024 ** 3, "total": 2 * 1024 ** 3, "percent": 50.0}
    assert stopped["cpu"]["percent_total"] is None
    assert stopped["memory"]["ram"] == {"used": None, "total": None, "percent": None}
    assert running["network_io"]["total"]["rate"] == {"rx_bytes_per_s": None, "tx_bytes_per_s": None}


def test_initial_snapshot_has_no_claimed_inventory():
    result = docker.initial_snapshot("host")
    assert result == {"version": 1, "provider": "docker", "node": "host", "status": "error",
                      "observed_at": None, "containers": [], "truncated": False}


def test_missing_docker_is_not_an_error(monkeypatch):
    monkeypatch.setattr(docker.shutil, "which", lambda _: None)
    monkeypatch.setattr(docker, "_rows", lambda _: pytest.fail("no CLI to run"))
    assert docker.poll_once("host") is None


def test_configured_but_missing_cli_stays_an_error(monkeypatch, tmp_path):
    monkeypatch.setattr(docker.shutil, "which", lambda _: None)
    monkeypatch.setenv("DOCKER_CLI_PATH", str(tmp_path / "docker.exe"))
    assert docker.poll_once("host")["error"] == "cli_unavailable"


def test_cli_in_another_users_profile_stays_an_error(monkeypatch, tmp_path):
    exe = tmp_path / "Users" / "someone" / "AppData" / "Local" / "Programs" / "DockerDesktop" / "resources" / "bin" / "docker.exe"
    exe.parent.mkdir(parents=True)
    exe.touch()
    monkeypatch.setattr(docker.shutil, "which", lambda _: None)
    monkeypatch.setattr(docker, "_rows", lambda _: pytest.fail("must not run a CLI from another user's profile"))
    monkeypatch.setenv("SystemDrive", str(tmp_path))
    assert docker.poll_once("host")["error"] == "cli_unavailable"
