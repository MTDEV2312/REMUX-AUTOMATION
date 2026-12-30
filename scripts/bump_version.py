"""Automated SemVer calculation, version bumping, PE metadata, and release notes."""

from __future__ import annotations

import argparse
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_APP_VERSION_RE = re.compile(r'^(APP_VERSION\s*=\s*")([^"]+)(")', re.MULTILINE)
_BREAKING_HEADER_RE = re.compile(r"^[a-z]+(?:\([^)]+\))?!:", re.IGNORECASE)
_BREAKING_BODY_RE = re.compile(r"^BREAKING[ -]CHANGE:", re.MULTILINE)
_FEAT_RE = re.compile(r"^feat(?:\([^)]+\))?:", re.IGNORECASE)
_PATCH_RE = re.compile(r"^(?:fix|perf|refactor)(?:\([^)]+\))?:", re.IGNORECASE)
_RELEASE_COMMIT_RE = re.compile(r"^chore\(release\):", re.IGNORECASE)


def parse_semver(version: str) -> tuple[int, int, int]:
    """Parse ``X.Y.Z`` or ``vX.Y.Z`` into an integer tuple."""
    match = _SEMVER_RE.match(version.strip())
    if not match:
        raise ValueError(f"Invalid SemVer version: {version!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def format_semver(parts: tuple[int, int, int]) -> str:
    """Format a ``(major, minor, patch)`` tuple as ``X.Y.Z``."""
    return f"{parts[0]}.{parts[1]}.{parts[2]}"


def compute_next_version(current: str, bump: str) -> str:
    """Return the bumped version string for ``major``, ``minor``, or ``patch``."""
    major, minor, patch = parse_semver(current)
    normalized = bump.strip().lower()
    if normalized == "major":
        return f"{major + 1}.0.0"
    if normalized == "minor":
        return f"{major}.{minor + 1}.0"
    if normalized == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise ValueError(f"Unsupported bump type: {bump!r}")


def detect_bump_from_commits(commits: Sequence[str]) -> str | None:
    """Determine highest required SemVer bump from Conventional Commit messages."""
    highest: str | None = None
    rank = {None: 0, "patch": 1, "minor": 2, "major": 3}

    for raw in commits:
        text = raw.strip()
        if not text:
            continue
        lines = text.splitlines()
        subject = lines[0].strip()
        body = "\n".join(lines[1:])

        if _RELEASE_COMMIT_RE.match(subject) or "[skip ci]" in subject.lower():
            continue

        candidate: str | None = None
        if _BREAKING_HEADER_RE.match(subject) or _BREAKING_BODY_RE.search(body):
            candidate = "major"
        elif _FEAT_RE.match(subject):
            candidate = "minor"
        elif _PATCH_RE.match(subject):
            candidate = "patch"

        if rank[candidate] > rank[highest]:
            highest = candidate

    return highest


def read_app_version(state_path: Path) -> str:
    """Read ``APP_VERSION`` from ``app/state.py``."""
    content = state_path.read_text(encoding="utf-8")
    match = _APP_VERSION_RE.search(content)
    if not match:
        raise ValueError(f"APP_VERSION assignment not found in {state_path}")
    version = match.group(2).strip()
    parse_semver(version)
    return version


def write_app_version(state_path: Path, new_version: str) -> None:
    """Update ``APP_VERSION`` in ``app/state.py`` in place."""
    parse_semver(new_version)
    content = state_path.read_text(encoding="utf-8")
    updated, count = _APP_VERSION_RE.subn(rf"\g<1>{new_version}\g<3>", content, count=1)
    if count != 1:
        raise ValueError(f"Failed to update APP_VERSION in {state_path}")
    state_path.write_text(updated, encoding="utf-8")


def generate_windows_version_info(version: str, output_path: Path) -> Path:
    """Write a PyInstaller ``VSVersionInfo`` file for Windows PE properties."""
    major, minor, patch = parse_semver(version)
    tuple_str = f"({major}, {minor}, {patch}, 0)"
    content = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={tuple_str},
    prodvers={tuple_str},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
        StringTable(
          '040904B0',
          [
            StringStruct('CompanyName', 'Remux Automation'),
            StringStruct('FileDescription', 'Remux Automation'),
            StringStruct('FileVersion', '{version}'),
            StringStruct('InternalName', 'RemuxAutomation'),
            StringStruct('OriginalFilename', 'RemuxAutomation.exe'),
            StringStruct('ProductName', 'Remux Automation'),
            StringStruct('ProductVersion', '{version}')
          ]
        )
      ]
    ),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content, encoding="utf-8")
    return output_path


def generate_release_notes(commits: Sequence[str], version: str) -> str:
    """Build neutral Spanish Markdown release notes grouped by commit type."""
    features: list[str] = []
    fixes: list[str] = []
    others: list[str] = []

    for raw in commits:
        text = raw.strip()
        if not text:
            continue
        subject = text.splitlines()[0].strip()
        if not subject or _RELEASE_COMMIT_RE.match(subject) or "[skip ci]" in subject.lower():
            continue
        if _FEAT_RE.match(subject) or _BREAKING_HEADER_RE.match(subject):
            features.append(f"- {subject}")
        elif _PATCH_RE.match(subject):
            fixes.append(f"- {subject}")
        else:
            others.append(f"- {subject}")

    sections: list[str] = [f"## Remux Automation v{version}"]
    if features:
        sections.append("\n### Novedades\n" + "\n".join(features))
    if fixes:
        sections.append("\n### Correcciones\n" + "\n".join(fixes))
    if others:
        sections.append("\n### Otros cambios\n" + "\n".join(others))
    if not (features or fixes or others):
        sections.append("\nPublicación de mantenimiento y empaquetado para Windows.")

    sections.append(
        "\n### Archivos incluidos\n"
        f"- `RemuxAutomation-v{version}-win64.exe`: ejecutable independiente de un solo archivo.\n"
        f"- `RemuxAutomation-v{version}-win64-portable.zip`: versión portátil en carpeta (arranque rápido).\n"
        "- `SHA256SUMS.txt`: sumas SHA-256 para verificar la integridad de cada descarga."
    )
    return "\n".join(sections) + "\n"


def _run_git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
        check=False,
    )


def _get_latest_tag(repo_root: Path) -> str | None:
    res = _run_git(repo_root, "describe", "--tags", "--abbrev=0", "--match", "v*")
    if res.returncode != 0:
        return None
    tag = res.stdout.strip()
    return tag or None


def _get_commits(repo_root: Path, since_tag: str | None) -> list[str]:
    if since_tag:
        args = ("log", f"{since_tag}..HEAD", "--format=%s%n%b%x1e")
    else:
        args = ("log", "-n", "20", "--format=%s%n%b%x1e")
    res = _run_git(repo_root, *args)
    if res.returncode != 0:
        return []
    return [chunk.strip() for chunk in res.stdout.split("\x1e") if chunk.strip()]


def _higher_version(version_a: str, version_b: str | None) -> str:
    if not version_b:
        return format_semver(parse_semver(version_a))
    try:
        parts_a = parse_semver(version_a)
    except ValueError:
        return format_semver(parse_semver(version_b))
    try:
        parts_b = parse_semver(version_b)
    except ValueError:
        return format_semver(parts_a)
    return format_semver(max(parts_a, parts_b))


def resolve_release_plan(
    repo_root: Path,
    mode: str = "auto",
    state_path: Path | None = None,
) -> dict[str, Any]:
    """Compute whether a release should be cut and what version it should use."""
    resolved_state = state_path or (repo_root / "app" / "state.py")
    current_version = read_app_version(resolved_state)
    last_tag = _get_latest_tag(repo_root)
    commits = _get_commits(repo_root, last_tag)
    base_version = _higher_version(current_version, last_tag)

    normalized_mode = mode.strip().lower()
    if normalized_mode == "current":
        target = current_version
        return {
            "should_release": True,
            "version": target,
            "current_version": current_version,
            "last_tag": last_tag or "",
            "version_changed": False,
            "bump": "current",
            "commits": commits,
        }

    if normalized_mode in {"patch", "minor", "major"}:
        target = compute_next_version(base_version, normalized_mode)
        return {
            "should_release": True,
            "version": target,
            "current_version": current_version,
            "last_tag": last_tag or "",
            "version_changed": target != current_version,
            "bump": normalized_mode,
            "commits": commits,
        }

    if normalized_mode != "auto":
        raise ValueError(f"Unsupported mode: {mode!r}")

    if last_tag is None:
        return {
            "should_release": True,
            "version": current_version,
            "current_version": current_version,
            "last_tag": "",
            "version_changed": False,
            "bump": "initial",
            "commits": commits,
        }

    bump = detect_bump_from_commits(commits)
    if bump is None:
        return {
            "should_release": False,
            "version": current_version,
            "current_version": current_version,
            "last_tag": last_tag,
            "version_changed": False,
            "bump": "none",
            "commits": commits,
        }

    target = compute_next_version(base_version, bump)
    return {
        "should_release": True,
        "version": target,
        "current_version": current_version,
        "last_tag": last_tag,
        "version_changed": target != current_version,
        "bump": bump,
        "commits": commits,
    }


def _write_github_output(output_path: Path, plan: dict[str, Any]) -> None:
    lines = [
        f"should_release={'true' if plan['should_release'] else 'false'}",
        f"version={plan['version']}",
        f"tag=v{plan['version']}",
        f"version_changed={'true' if plan['version_changed'] else 'false'}",
        f"bump={plan['bump']}",
        f"last_tag={plan['last_tag']}",
    ]
    with output_path.open("a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point used by GitHub Actions and local release builds."""
    parser = argparse.ArgumentParser(description="Compute and apply SemVer version bumps.")
    parser.add_argument(
        "--mode",
        choices=("auto", "patch", "minor", "major", "current"),
        default="auto",
    )
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--write-version-info", type=Path, default=None)
    parser.add_argument("--write-notes", type=Path, default=None)
    parser.add_argument("--github-output", type=Path, default=None)
    args = parser.parse_args(argv)

    state_path = args.repo_root / "app" / "state.py"
    plan = resolve_release_plan(args.repo_root, mode=args.mode, state_path=state_path)

    if args.apply and plan["should_release"] and plan["version_changed"]:
        write_app_version(state_path, plan["version"])

    if args.write_version_info is not None:
        generate_windows_version_info(plan["version"], args.write_version_info)

    if args.write_notes is not None:
        notes = generate_release_notes(plan["commits"], plan["version"])
        args.write_notes.parent.mkdir(parents=True, exist_ok=True)
        args.write_notes.write_text(notes, encoding="utf-8")

    if args.github_output is not None:
        _write_github_output(args.github_output, plan)

    print(
        f"should_release={plan['should_release']} "
        f"version={plan['version']} "
        f"bump={plan['bump']} "
        f"version_changed={plan['version_changed']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
