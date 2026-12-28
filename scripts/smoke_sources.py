"""Exercise installed CLI source plugins in a disposable venv, outside the checkout."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import venv


ROOT = Path(__file__).resolve().parents[1]
TARGETS = {"compshare": "cpod-abc", "colab": "test-session", "slurm": "test-login"}

# Installed commands in this test only inspect local metadata. Fail even when a
# transport wrapper catches a failed attempt and would otherwise report offline.
OFFLINE_GUARD = """
import os
import sys

def offline(event, args):
    if event == "socket.connect" and args[1][0] in ("127.0.0.1", "::1"):
        return  # Windows asyncio may create its socket pair over loopback.
    if event in ("socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.system"):
        os._exit(97)

sys.addaudithook(offline)
"""


def smoke(tmp):
    # Stage only package inputs, so building wheels leaves no files in the checkout.
    build = tmp / "build"
    build.mkdir()
    for filename in ("README.md", "LICENSE", "pyproject.toml"):
        shutil.copy2(ROOT / filename, build)
    for package in ("octopus", "sources"):
        shutil.copytree(ROOT / package, build / package,
                        ignore=shutil.ignore_patterns("build", "*.egg-info", "__pycache__"))

    env = tmp / "venv"
    # Relocatable CPython builds need the original executable to resolve the stdlib.
    venv.create(env, with_pip=True, symlinks=os.name != "nt")
    bin_dir = env / ("Scripts" if os.name == "nt" else "bin")
    suffix = ".exe" if os.name == "nt" else ""
    python = bin_dir / ("python" + suffix)
    cli = bin_dir / ("octopus-cli" + suffix)

    # Ignore user-level pip settings that could redirect installs outside the venv.
    pip_env = dict(os.environ, PIP_CONFIG_FILE=os.devnull)
    for key in ("PIP_TARGET", "PIP_PREFIX", "PIP_USER", "PIP_ROOT", "PIP_PYTHON"):
        pip_env.pop(key, None)

    def pip(*args):
        subprocess.run([python, "-I", "-m", "pip", "--disable-pip-version-check", *args],
                       cwd=build, env=pip_env, check=True)

    runtime = tmp / "runtime"
    runtime.mkdir()
    (runtime / "sitecustomize.py").write_text(OFFLINE_GUARD, encoding="utf-8")
    child = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ}
    child.update(HOME=str(runtime), USERPROFILE=str(runtime), PATH=str(bin_dir),
                 PYTHONPATH=str(runtime), TEMP=str(runtime), TMP=str(runtime))

    def run(*args, success=True):
        result = subprocess.run([cli, "--json", "--data-dir", "data", *args],
                                cwd=runtime, env=child, capture_output=True, text=True, timeout=30)
        if result.returncode != (0 if success else 1):
            raise AssertionError(f"{args} exited {result.returncode}: {result.stdout} {result.stderr}")
        payload = json.loads(result.stdout)
        if payload["ok"] is not success:
            raise AssertionError(f"{args} returned {payload}")
        return payload["data"] if success else payload["error"]

    def check_sources(active=None):
        rows = run("source", "list")["sources"]
        installed = {row["name"]: row["installed"] for row in rows}
        for name in ("ssh", *TARGETS):
            if installed.get(name) is not (name in ("ssh", active)):
                raise AssertionError(f"Incorrect source status with {active=}: {rows}")

    pip("install", ".")
    check_sources()
    run("source", "check", "ssh")
    for name, target in TARGETS.items():
        pip("install", f"./sources/{name}")
        check_sources(name)
        if run("source", "check", name)["compatible"] is not True:
            raise AssertionError(f"Incompatible plugin: {name}")
        alias = f"smoke-{name}"
        run("node", "add", alias, name, target)
        pip("uninstall", "-y", f"octopus-source-{name}")
        check_sources()
        nodes = run("node", "list")["nodes"]
        if not any(n["node_id"] == alias and n["provider"] == name for n in nodes):
            raise AssertionError(f"Uninstall lost {alias}: {nodes}")
        error = run("gpu", alias, success=False)
        if f"octopus-source-{name}" not in error.lower():
            raise AssertionError(f"Missing plugin not explained: {error}")
        print(f"Verified isolated installation and removal of {name}", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="octopus-smoke-") as temp:
        smoke(Path(temp))
