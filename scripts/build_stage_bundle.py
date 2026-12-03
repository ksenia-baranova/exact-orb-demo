"""Package a checked Linux revision and its installed runtime versions for staging."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RUNTIME_DATA = (
    Path("data/places.sqlite"),
    Path("ephe/seas_18.se1"),
    Path("ephe/semo_18.se1"),
    Path("ephe/sepl_18.se1"),
)


def pip(*arguments: str | Path) -> None:
    subprocess.run([sys.executable, "-m", "pip", *arguments], check=True, cwd=ROOT)


def runtime_versions(report: Path) -> dict[str, str]:
    packages = {}
    for item in json.loads(report.read_text(encoding="utf-8"))["install"]:
        metadata = item["metadata"]
        name = re.sub(r"[-_.]+", "-", metadata["name"]).lower()
        if name != "exact-orb":
            packages[name] = metadata["version"]
    return packages


def build_bundle(revision: str, output: Path) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise SystemExit("A full commit SHA is required.")
    if (sys.platform, platform.machine(), sys.version_info[:2]) != ("linux", "x86_64", (3, 13)):
        raise SystemExit("Build staging bundles on Linux x86-64 with Python 3.13.")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if revision != head:
        raise SystemExit("The requested revision must equal the checked-out revision.")
    subprocess.run(["git", "diff", "--exit-code", "HEAD", "--"], cwd=ROOT, check=True)

    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as workspace:
        temporary = Path(workspace)
        bundle = temporary / "release"
        wheelhouse = bundle / "wheelhouse"
        wheelhouse.mkdir(parents=True)
        pip("wheel", "--no-deps", "--no-build-isolation", "--no-index", "--wheel-dir", wheelhouse, ".")
        wheel, = wheelhouse.glob("exact_orb-*.whl")

        installed = json.loads(subprocess.check_output(
            [sys.executable, "-m", "pip", "list", "--format=json"], cwd=ROOT,
        ))
        tested_versions = {
            re.sub(r"[-_.]+", "-", package["name"]).lower(): package["version"]
            for package in installed
        }
        constraints = temporary / "tested-versions.txt"
        constraints.write_text(
            "".join(f"{name}=={version}\n" for name, version in sorted(tested_versions.items())),
            encoding="utf-8",
        )
        online_report = temporary / "resolution.json"
        pip(
            "install", "--dry-run", "--ignore-installed", "--only-binary=:all:",
            "--constraint", constraints, "--report", online_report, wheel,
        )
        runtime = runtime_versions(online_report)
        if any(tested_versions.get(name) != version for name, version in runtime.items()):
            raise SystemExit("A resolved runtime version differs from the checked environment.")
        requirements = bundle / "requirements-runtime.txt"
        requirements.write_text(
            "".join(f"{name}=={version}\n" for name, version in sorted(runtime.items())),
            encoding="utf-8",
        )
        pip(
            "download", "--only-binary=:all:", "--no-deps", "--dest", wheelhouse,
            "--requirement", requirements,
        )
        offline_report = temporary / "offline-resolution.json"
        pip(
            "install", "--dry-run", "--ignore-installed", "--no-index", "--only-binary=:all:",
            "--find-links", wheelhouse, "--constraint", requirements, "--report", offline_report, wheel,
        )
        if runtime_versions(offline_report) != runtime:
            raise SystemExit("The offline wheelhouse does not reproduce the checked runtime.")

        for relative in RUNTIME_DATA:
            source = ROOT / relative
            if source.is_symlink() or not source.is_file():
                raise SystemExit(f"Missing regular deployment file: {relative}")
            destination = bundle / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
        (bundle / "REVISION").write_text(f"{revision}\n", encoding="ascii")
        entries = sorted(path for path in bundle.rglob("*") if path.is_file())
        manifest = bundle / "SHA256SUMS"
        with manifest.open("w", encoding="ascii") as stream:
            for path in entries:
                with path.open("rb") as content:
                    digest = hashlib.file_digest(content, "sha256").hexdigest()
                stream.write(f"{digest}  {path.relative_to(bundle).as_posix()}\n")
        archive = temporary / "bundle.tar.gz"
        with tarfile.open(archive, "w:gz", compresslevel=3) as package:
            for path in [*entries, manifest]:
                package.add(path, arcname=path.relative_to(bundle).as_posix(), recursive=False)
        archive.replace(output)
    print(f"Staging bundle for {revision}: {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    build_bundle(args.revision, args.output.resolve())
