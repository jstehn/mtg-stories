"""Incremental, hash-tracked publisher for Calibre-Web Automated ingest folders."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from mtg_stories.epub import build_guide_epub, build_set_epub
from mtg_stories.parser import PlaneswalkersGuide, StorySet, discover_guides, discover_sets

# Bump this if EPUB layout/metadata changes and you want all books rebuilt on next publish.
FORMAT_VERSION = "1"


def _hash_file_into(h: hashlib._Hash, path: Path) -> None:
    h.update(path.name.encode("utf-8"))
    h.update(b"\0")
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    h.update(b"\0")


def _fingerprint_typ_files(typ_paths: list[Path], *, include_images: bool) -> str:
    """Compute a deterministic SHA-256 over .typ files and (optionally) referenced images."""
    h = hashlib.sha256()
    h.update(f"v={FORMAT_VERSION};images={include_images}\n".encode("utf-8"))

    for typ_path in typ_paths:
        _hash_file_into(h, typ_path)
        if include_images:
            raw = typ_path.read_text(encoding="utf-8", errors="replace")
            for m in re.finditer(r'image\(\s*"((?:[^"\\]|\\.)*)"', raw):
                rel = m.group(1).replace(r"\"", '"').replace(r"\\", "\\")
                img_path = (typ_path.parent / rel).resolve()
                if img_path.exists() and img_path.is_file():
                    _hash_file_into(h, img_path)

    return h.hexdigest()


def _load_state(state_path: Path) -> dict[str, dict[str, str]]:
    if not state_path.exists():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (json.JSONDecodeError, OSError):
        pass
    return {}


def _save_state(state_path: Path, state: dict[str, dict[str, str]]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = state_path.with_suffix(state_path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp_path, state_path)


def _atomic_build_into(build_fn, dest_dir: Path) -> Path:
    """Build EPUB in a hidden temp dir on the same filesystem, then atomically rename into dest_dir."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".mtg-stories-", dir=dest_dir) as tmp:
        built_path = build_fn(Path(tmp))
        final_path = dest_dir / built_path.name
        os.replace(built_path, final_path)
        return final_path


def publish_changed(
    *,
    upstream_dir: Path,
    dest_dir: Path,
    state_path: Path,
    include_images: bool = True,
    include_guides: bool = True,
    force: bool = False,
    dry_run: bool = False,
) -> tuple[int, int]:
    """Build and atomically drop only new/changed EPUBs into dest_dir.

    Returns (published_count, skipped_count).
    """
    state = _load_state(state_path)
    sets: list[StorySet] = discover_sets(upstream_dir)
    guides: list[PlaneswalkersGuide] = discover_guides(upstream_dir) if include_guides else []

    published = 0
    skipped = 0
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    for s in sets:
        key = f"set:{s.index:03d}"
        fp = _fingerprint_typ_files([s.source_path, *s.episode_paths], include_images=include_images)
        if not force and state.get(key, {}).get("hash") == fp:
            skipped += 1
            continue

        if dry_run:
            print(f"[dry-run] would publish {key} ({s.name})")
            published += 1
            continue

        final_path = _atomic_build_into(
            lambda tmp_dir, _s=s: build_set_epub(_s, tmp_dir, include_images=include_images),
            dest_dir,
        )
        size_kb = final_path.stat().st_size / 1024
        print(f"[published] {final_path.name} ({len(s.episode_paths)} ch, {size_kb:.0f} KB)")
        state[key] = {"name": s.name, "hash": fp, "file": final_path.name, "published_at": now_iso}
        _save_state(state_path, state)
        published += 1

    for g in guides:
        key = f"guide:{g.index:03d}"
        fp = _fingerprint_typ_files([g.source_path], include_images=include_images)
        if not force and state.get(key, {}).get("hash") == fp:
            skipped += 1
            continue

        if dry_run:
            print(f"[dry-run] would publish {key} ({g.name})")
            published += 1
            continue

        final_path = _atomic_build_into(
            lambda tmp_dir, _g=g: build_guide_epub(_g, tmp_dir, include_images=include_images),
            dest_dir,
        )
        size_kb = final_path.stat().st_size / 1024
        print(f"[published] {final_path.name} ({size_kb:.0f} KB)")
        state[key] = {"name": g.name, "hash": fp, "file": final_path.name, "published_at": now_iso}
        _save_state(state_path, state)
        published += 1

    print(f"Publish complete: {published} published, {skipped} unchanged.")
    return published, skipped
