"""Sync upstream polarkac/MTG-Stories sources without downloading PDFs."""

from __future__ import annotations

import subprocess
from pathlib import Path

UPSTREAM_URL = "https://github.com/polarkac/MTG-Stories.git"
DEFAULT_BRANCH = "master"


def _run_git(args: list[str], cwd: Path | None = None) -> None:
    cmd = ["git", *args]
    subprocess.run(cmd, cwd=cwd, check=True)


def sync_upstream(
    target_dir: Path,
    *,
    repo_url: str = UPSTREAM_URL,
    branch: str = DEFAULT_BRANCH,
    include_images: bool = True,
) -> Path:
    """Clone or update polarkac/MTG-Stories into target_dir, skipping *.pdf blobs."""
    target_dir = target_dir.resolve()
    patterns = ["/*", "!*.pdf"]
    if not include_images:
        patterns.extend(["!*.jpg", "!*.jpeg", "!*.png", "!*.webp", "!*.gif"])

    if not (target_dir / ".git").exists():
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        print(f"Cloning {repo_url} (shallow, blobless, excluding PDFs) into {target_dir} ...")
        _run_git(
            [
                "clone",
                "--depth",
                "1",
                "--filter=blob:none",
                "--no-checkout",
                "--branch",
                branch,
                repo_url,
                str(target_dir),
            ]
        )
        _run_git(["sparse-checkout", "set", "--no-cone", *patterns], cwd=target_dir)
        _run_git(["checkout"], cwd=target_dir)
    else:
        print(f"Updating upstream checkout in {target_dir} ...")
        _run_git(["sparse-checkout", "set", "--no-cone", *patterns], cwd=target_dir)
        _run_git(
            ["fetch", "--depth", "1", "--filter=blob:none", "origin", branch],
            cwd=target_dir,
        )
        _run_git(["reset", "--hard", f"origin/{branch}"], cwd=target_dir)

    rev = subprocess.check_output(
        ["git", "rev-parse", "--short", "HEAD"], cwd=target_dir, text=True
    ).strip()
    print(f"Upstream synced at commit {rev}")
    return target_dir
