#!/usr/bin/python3
"""Receive one tested exact-orb release through a restricted staging SSH key."""

from __future__ import annotations

from contextlib import contextmanager
import gzip
import hashlib
import http.client
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time


UPSTREAM = "https://github.com/ksenia-baranova/exact-orb-demo.git"
UNIT = "exact-orb-stage.service"
LISTENER = "127.0.0.1:8000"
MAX_BUNDLE_BYTES = 384 * 1024**2
FILE_LIMITS = {
    "REVISION": 41,
    "SHA256SUMS": 64 * 1024,
    "requirements-runtime.txt": 32 * 1024,
    "data/places.sqlite": 32 * 1024**2,
    "ephe/seas_18.se1": 8 * 1024**2,
    "ephe/semo_18.se1": 8 * 1024**2,
    "ephe/sepl_18.se1": 8 * 1024**2,
}
WHEEL = re.compile(r"wheelhouse/[A-Za-z0-9_.+\-]+\.whl")
PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9_.-]*)==[0-9][A-Za-z0-9_.+!\-]*")
CHECKSUM = re.compile(r"([0-9a-f]{64})  (.+)")


class DeployError(Exception):
    pass


class LimitedReader:
    """Limit the bytes consumed even by the gzip reader and tar metadata parser."""

    def __init__(self, source):
        self.source = source
        self.budget = MAX_BUNDLE_BYTES

    def read(self, size=-1):
        if size < 0:
            size = self.budget + 1
        data = self.source.read(min(size, self.budget + 1))
        self.budget -= len(data)
        if self.budget < 0:
            raise DeployError("Bundle exceeds the size limit")
        return data


def receive_bundle(source, destination: Path, revision: str) -> Path:
    files: set[str] = set()
    with gzip.GzipFile(fileobj=LimitedReader(source)) as compressed:
        stream = LimitedReader(compressed)
        with tarfile.open(fileobj=stream, mode="r|") as archive:
            for member in archive:
                name = member.name
                limit = FILE_LIMITS.get(name)
                if limit is None and WHEEL.fullmatch(name):
                    limit = 192 * 1024**2
                if (
                    limit is None or name in files or len(files) >= 160
                    or member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE)
                    or member.issparse() or not 0 < member.size <= limit
                ):
                    raise DeployError("Unexpected, repeated or oversized bundle entry")
                output = destination / name
                output.parent.mkdir(exist_ok=True)
                payload = archive.extractfile(member)
                if payload is None:
                    raise DeployError("Bundle member has no content")
                with payload, output.open("xb") as dest:
                    shutil.copyfileobj(payload, dest)
                files.add(name)
        # Consume the gzip trailer and validate its checksum after the tar end marker.
        while stream.read(1024**2):
            pass

    if not FILE_LIMITS.keys() <= files:
        raise DeployError("Bundle is missing files")
    if (destination / "REVISION").read_bytes() != (revision + "\n").encode("ascii"):
        raise DeployError("Bundle revision does not match the requested commit")

    recorded: dict[str, str] = {}
    for line in (destination / "SHA256SUMS").read_text(encoding="ascii").splitlines():
        match = CHECKSUM.fullmatch(line)
        if not match or match[2] in recorded:
            raise DeployError("Invalid bundle checksum manifest")
        recorded[match[2]] = match[1]
    if recorded.keys() != files - {"SHA256SUMS"}:
        raise DeployError("Bundle checksum manifest does not cover exactly the payload")
    for name, expected in recorded.items():
        with (destination / name).open("rb") as payload:
            if hashlib.file_digest(payload, "sha256").hexdigest() != expected:
                raise DeployError("Bundle checksum mismatch")

    wheels = [destination / name for name in files if name.startswith("wheelhouse/exact_orb-")]
    if len(wheels) != 1:
        raise DeployError("Bundle must contain exactly one exact-orb wheel")
    pins: set[str] = set()
    for line in (destination / "requirements-runtime.txt").read_text(encoding="ascii").splitlines():
        match = PIN.fullmatch(line)
        if not match:
            raise DeployError("Runtime requirements must be exact package pins")
        package = re.sub(r"[-_.]+", "-", match[1]).lower()
        if package == "exact-orb" or package in pins:
            raise DeployError("Unexpected or repeated package in runtime pins")
        pins.add(package)
    return wheels[0]


def run(*args, timeout=60, capture=False, env=None):
    return subprocess.run(
        args, check=True, timeout=timeout, text=True, env=env,
        stdout=subprocess.PIPE if capture else None,
        stdin=subprocess.DEVNULL,
    ).stdout


def require_main(revision: str) -> None:
    ref = run(
        "git", "ls-remote", "--exit-code", UPSTREAM, "refs/heads/main",
        timeout=25, capture=True,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    if ref.strip() != f"{revision}\trefs/heads/main":
        raise DeployError("Requested commit is not the current upstream main; rerun from main")


def install_release(root: Path, release: Path, project_wheel: Path) -> None:
    interpreter = root / "venv/bin/python"
    if run(interpreter, "-I", "-c", "import sys; print(sys.version_info[:2] == (3, 13))",
           capture=True).strip() != "True":
        raise DeployError("The baseline staging interpreter must be Python 3.13")
    uv = (root / "bin/uv", "--no-config", "--offline", "--no-progress")
    env = {**os.environ, "UV_CACHE_DIR": str(root / "cache"), "UV_NO_PYTHON_DOWNLOADS": "1"}
    venv = release / "venv"
    run(*uv, "venv", "--python", interpreter, venv, env=env)
    run(
        *uv, "pip", "install", "--python", venv / "bin/python", "--no-index", "--no-deps",
        "--only-binary", ":all:", "--find-links", release / "wheelhouse",
        "--requirements", release / "requirements-runtime.txt", project_wheel, timeout=180, env=env,
    )
    run(*uv, "pip", "check", "--python", venv / "bin/python", env=env)


def systemctl(operation: str, *flags: str, capture=False):
    return run("systemctl", "--user", operation, *flags, UNIT, capture=capture)


def unit_state() -> tuple[str, int]:
    info = dict(line.split("=", 1) for line in systemctl(
        "show", "-p", "ActiveState", "-p", "MainPID", capture=True,
    ).splitlines())
    return info["ActiveState"], int(info["MainPID"])


def wait_ready() -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        state, pid = unit_state()
        if state not in {"active", "activating"}:
            raise DeployError(f"New service entered {state} state")
        if pid:
            listeners = run("ss", "-Hlnpt", "sport = :8000", capture=True).splitlines()
            if len(listeners) == 1 and listeners[0].split()[3] == LISTENER and f"pid={pid}," in listeners[0]:
                connection = http.client.HTTPConnection("127.0.0.1", 8000, timeout=2)
                try:
                    connection.request("GET", "/health/ready")
                    if connection.getresponse().status == 200 and unit_state() == ("active", pid):
                        return
                except (OSError, http.client.HTTPException):
                    pass
                finally:
                    connection.close()
        time.sleep(0.25)
    raise DeployError("Local readiness timed out")


def select_release(current: Path, target: Path | None) -> None:
    if target is None:
        current.unlink(missing_ok=True)
        return
    with tempfile.TemporaryDirectory(prefix=".switch-", dir=current.parent) as workdir:
        next_link = Path(workdir) / "current"
        next_link.symlink_to(target, target_is_directory=True)
        next_link.replace(current)


_STOP_SIGNALS = (
    (signal.SIGHUP, signal.SIGTERM, signal.SIGINT, signal.SIGALRM)
    if sys.platform == "linux" else ()
)


@contextmanager
def finish_rollback():
    # A second SSH hangup or termination must not interrupt the restoration.
    previous = {sig: signal.signal(sig, signal.SIG_IGN) for sig in _STOP_SIGNALS}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def activate(root: Path, release: Path) -> None:
    current = root / "current"
    previous = None
    if current.is_symlink():
        previous = current.resolve(strict=True)
        if previous.parent != release.parent or not previous.is_dir():
            raise DeployError("The current release link points outside the release directory")
    elif current.exists():
        raise DeployError("The current release path must be a symlink")
    previous_state, _ = unit_state()
    if previous_state not in {"active", "inactive"}:
        raise DeployError(f"Service is {previous_state}; leave the running release untouched")

    try:
        if previous_state == "active":
            systemctl("stop")
        select_release(current, release)
        systemctl("start")
        wait_ready()
    except Exception as original:
        try:
            with finish_rollback():
                systemctl("stop")
                select_release(current, previous)
                if unit_state()[0] == "failed":
                    systemctl("reset-failed")
                if previous_state == "active":
                    systemctl("start")
                    wait_ready()
        except Exception as rollback_error:
            raise DeployError(f"Activation failed ({original}); rollback needs attention ({rollback_error})") from rollback_error
        raise DeployError(f"Activation failed ({original}); previous release and service state restored") from original


def deploy(root: Path, revision: str) -> None:
    import fcntl

    with (root / ".deploy.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise DeployError("Another staging deployment is running") from error
        linger = run("loginctl", "show-user", str(os.getuid()), "-p", "Linger", "--value", capture=True)
        if linger.strip() != "yes":
            raise DeployError("Enable lingering for deploy before starting a persistent rollout")
        require_main(revision)
        releases = (root / "releases").resolve(strict=True)
        if releases.parent != root:
            raise DeployError("Release directory must be inside the staging root")
        release = Path(tempfile.mkdtemp(prefix=f"{revision}.", dir=releases))
        try:
            project_wheel = receive_bundle(sys.stdin.buffer, release, revision)
            install_release(root, release, project_wheel)
            require_main(revision)
        except Exception:
            shutil.rmtree(release)
            raise
        activate(root, release)
        print(f"Staging ready on loopback, release {revision}")


def interrupted(signum, _frame):
    raise DeployError(f"Deployment interrupted by signal {signum}")


def main() -> int:
    command = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    if command == "probe":
        print("exact-orb staging SSH ready")
        return 0
    match = re.fullmatch(r"deploy ([0-9a-f]{40})", command)
    if not match:
        print("Staging SSH key permits only probe or deploy <sha>", file=sys.stderr)
        return 2
    if sys.platform != "linux" or os.geteuid() == 0:
        print("Staging deployment requires an unprivileged Linux user", file=sys.stderr)
        return 2
    os.umask(0o077)
    for sig in _STOP_SIGNALS:
        signal.signal(sig, interrupted)
    signal.alarm(600)
    try:
        deploy(Path(__file__).resolve().parent.parent, match[1])
    except (DeployError, OSError, EOFError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        print(f"Staging deploy failed: {error}", file=sys.stderr)
        return 1
    finally:
        signal.alarm(0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
