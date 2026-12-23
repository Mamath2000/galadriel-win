"""Outils de release : version (tools/release-lib.sh), compose d'exemple et mise à jour d'un serveur."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="tools/release-lib.sh : vérifié sur dev-hub")

ROOT = Path(__file__).resolve().parents[2]


def bash(script: str, cwd: Path = ROOT) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", script], cwd=cwd, capture_output=True, text=True, check=False)


@pytest.mark.parametrize(
    ("action", "expected"),
    [("release", "1.2.4"), ("release-minor", "1.3.0"), ("release-major", "2.0.0")],
)
def test_next_version(action, expected):
    r = bash(f". tools/release-lib.sh && next_version 1.2.3 {action}")
    assert r.stdout.strip() == expected


def test_current_version_matches_pyproject():
    r = bash(". tools/release-lib.sh && current_version")
    assert r.stdout.strip().count(".") == 2
    assert f'version = "{r.stdout.strip()}"' in (ROOT / "server/pyproject.toml").read_text()


def test_set_pyproject_version_changes_only_the_project_version(tmp_path):
    f = tmp_path / "pyproject.toml"
    f.write_text(
        '[project]\nname = "x"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n[tool.ruff]\ntarget-version = "py311"\n'
    )
    r = bash(f". tools/release-lib.sh && set_pyproject_version 0.2.0 {f} && current_version {f}")
    assert r.returncode == 0 and r.stdout.strip() == "0.2.0"
    text = f.read_text()
    assert 'requires-python = ">=3.11"' in text and 'target-version = "py311"' in text


@pytest.mark.parametrize("bad", ["1.2", "x.y.z", "1.2.3; rm", ""])
def test_set_pyproject_version_rejects_bad_versions(tmp_path, bad):
    f = tmp_path / "pyproject.toml"
    f.write_text('[project]\nversion = "0.1.0"\n')
    r = bash(f'. tools/release-lib.sh && set_pyproject_version "{bad}" {f}')
    assert r.returncode != 0 and 'version = "0.1.0"' in f.read_text()


def test_the_sample_compose_is_hardened_and_mounts_the_four_places():
    text = (ROOT / "compose.sample.yml").read_text()
    assert 'user: "${PUID:-1000}:${PGID:-1000}"' in text
    assert "read_only: true" in text and "cap_drop: [ALL]" in text and "no-new-privileges:true" in text
    env = (ROOT / ".env.example").read_text()
    image = (ROOT / "Dockerfile").read_text()
    for name, default, inside in (
        ("GALADRIEL_CONSOLE_DATA", "./data", "/data"),
        ("GALADRIEL_INSTANCES", "./instances", "/instances"),
        ("GALADRIEL_INBOX", "./inbox", "/inbox"),
        ("GALADRIEL_ARCHIVES", "./archives", "/archives"),
    ):
        assert f"- ${{{name}:-{default}}}:{inside} " in text
        assert text.count(f"- ${{{name}:-{default}}}:{inside}") == 2  # galadriel et la console
        assert f"\n{name}={default}\n" in env and f"{name}={inside} " in image


def test_only_the_console_mounts_the_secrets():
    text = (ROOT / "compose.sample.yml").read_text()
    galadriel, rest = text.split("\n  console:\n")
    console, syncthing = rest.split("\n  syncthing:\n")
    mount = "- ${GALADRIEL_CONSOLE_SECRETS:-./secrets}:/secrets"
    assert mount in console and "/secrets" not in galadriel.split("services:")[1] and "/secrets" not in syncthing
    assert "GALADRIEL_CONSOLE_SECRETS=/secrets " in (ROOT / "Dockerfile").read_text()


@pytest.mark.skipif(shutil.which("make") is None, reason="make absent")
def test_make_publish_builds_the_ssh_commands():
    r = subprocess.run(
        ["make", "-n", "publish", "YES=1", "DEPLOY_SSH=tour", "DEPLOY_DIR=/srv/galadriel"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0, r.stderr
    assert "ssh tour" in r.stdout and "cd /srv/galadriel" in r.stdout
    assert "docker compose -f docker-compose.yml pull galadriel" in r.stdout
    assert "docker compose -f docker-compose.yml up -d" in r.stdout


@pytest.mark.skipif(shutil.which("make") is None, reason="make absent")
def test_make_publish_refuses_without_a_server():
    r = subprocess.run(
        ["make", "publish", "YES=1", "DEPLOY_SSH=", "DEPLOY_DIR="],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode != 0 and "DEPLOY_SSH et DEPLOY_DIR" in r.stdout and "Stack :" not in r.stdout
