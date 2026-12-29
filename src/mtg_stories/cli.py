"""Command-line interface for mtg-stories."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from mtg_stories.audio import DEFAULT_RSS_URL, VALID_AUDIO_FORMATS, publish_audiobooks
from mtg_stories.epub import build_guide_epub, build_set_epub
from mtg_stories.parser import discover_guides, discover_sets
from mtg_stories.publish import publish_changed
from mtg_stories.sync import sync_upstream


def _match_filter(index: int, name: str, filters: list[str]) -> bool:
    for f in filters:
        f_stripped = f.strip()
        if f_stripped.isdigit():
            if int(f_stripped) == index:
                return True
        elif f_stripped.lower() in name.lower():
            return True
    return False


def _cmd_sync(args: argparse.Namespace) -> int:
    sync_upstream(Path(args.upstream), include_images=not args.no_images)
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    upstream = Path(args.upstream)
    sets = discover_sets(upstream)
    guides = discover_guides(upstream)
    if not sets and not guides:
        print(f"No stories found in {upstream}. Run `mtg-stories sync` first.", file=sys.stderr)
        return 1

    print(f"Story Sets ({len(sets)}):")
    for s in sets:
        print(f"  {s.index:03d}  {s.name} ({len(s.episode_paths)} episodes)")

    if guides:
        print(f"\nPlaneswalker's Guides ({len(guides)}):")
        for g in guides:
            print(f"  {g.index:03d}  {g.name}")
    return 0


def _cmd_build(args: argparse.Namespace) -> int:
    upstream = Path(args.upstream)
    out_root = Path(args.output)
    include_images = not args.no_images

    sets = discover_sets(upstream)
    guides = discover_guides(upstream)
    if not sets and not guides:
        print(f"No stories found in {upstream}. Run `mtg-stories sync` first.", file=sys.stderr)
        return 1

    built = 0

    if not args.guides_only:
        selected_sets = (
            [s for s in sets if _match_filter(s.index, s.name, args.set)]
            if args.set
            else sets
        )
        stories_out = out_root / "stories"
        for s in selected_sets:
            epub_path = build_set_epub(s, stories_out, include_images=include_images)
            size_kb = epub_path.stat().st_size / 1024
            print(f"[set {s.index:03d}] {epub_path.name} ({len(s.episode_paths)} ch, {size_kb:.0f} KB)")
            built += 1

    if not args.no_guides and (args.guides_only or not args.set):
        guides_out = out_root / "guides"
        for g in guides:
            epub_path = build_guide_epub(g, guides_out, include_images=include_images)
            size_kb = epub_path.stat().st_size / 1024
            print(f"[guide {g.index:03d}] {epub_path.name} ({size_kb:.0f} KB)")
            built += 1

    print(f"\nBuilt {built} EPUB(s) in {out_root.resolve()}")
    return 0


def _cmd_publish(args: argparse.Namespace) -> int:
    upstream = Path(args.upstream)
    if args.sync:
        sync_upstream(upstream, include_images=not args.no_images)

    publish_changed(
        upstream_dir=upstream,
        dest_dir=Path(args.dest),
        state_path=Path(args.state),
        include_images=not args.no_images,
        include_guides=not args.no_guides,
        force=args.force,
        dry_run=args.dry_run,
    )
    return 0


def _cmd_audiobooks(args: argparse.Namespace) -> int:
    upstream = Path(args.upstream)
    publish_audiobooks(
        dest_dir=Path(args.dest),
        state_path=Path(args.state),
        upstream_dir=upstream if upstream.exists() else None,
        rss_url=args.rss_url,
        include_extras=args.include_extras,
        set_filters=args.set,
        audio_format=args.format,
        bitrate=args.bitrate,
        force=args.force,
        dry_run=args.dry_run,
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mtg-stories",
        description="Sync polarkac/MTG-Stories (without PDFs) and build Calibre-ready EPUBs.",
    )
    parser.add_argument(
        "--upstream",
        default="upstream",
        help="Path to local polarkac/MTG-Stories checkout (default: ./upstream)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_sync = sub.add_parser("sync", help="Clone or update upstream .typ sources and artwork (skips *.pdf)")
    p_sync.add_argument(
        "--no-images",
        action="store_true",
        help="Skip downloading image files too (text-only sync)",
    )
    p_sync.set_defaults(func=_cmd_sync)

    p_list = sub.add_parser("list", help="List available story sets and Planeswalker's Guides")
    p_list.set_defaults(func=_cmd_list)

    p_build = sub.add_parser("build", help="Generate Calibre-ready EPUB files")
    p_build.add_argument(
        "--set",
        action="append",
        help="Filter sets by chronological number or name substring (repeatable)",
    )
    p_build.add_argument(
        "--no-images",
        action="store_true",
        help="Omit embedded artwork and covers for lightweight text-only EPUBs",
    )
    p_build.add_argument(
        "--no-guides",
        action="store_true",
        help="Skip building Planeswalker's Guides",
    )
    p_build.add_argument(
        "--guides-only",
        action="store_true",
        help="Only build Planeswalker's Guides",
    )
    p_build.add_argument(
        "-o",
        "--output",
        default="dist",
        help="Output directory for generated EPUBs (default: ./dist)",
    )
    p_build.set_defaults(func=_cmd_build)

    p_pub = sub.add_parser(
        "publish",
        help="Build and atomically drop only new/changed EPUBs into a Calibre ingest folder",
    )
    p_pub.add_argument(
        "--dest",
        required=True,
        help="Destination ingest directory (e.g. /ingest or /path/to/calibre-ingest)",
    )
    p_pub.add_argument(
        "--state",
        default="state.json",
        help="Path to JSON state file tracking published hashes (default: ./state.json)",
    )
    p_pub.add_argument(
        "--sync",
        action="store_true",
        help="Sync upstream polarkac/MTG-Stories before checking for changes",
    )
    p_pub.add_argument(
        "--no-images",
        action="store_true",
        help="Omit embedded artwork and covers",
    )
    p_pub.add_argument(
        "--no-guides",
        action="store_true",
        help="Skip Planeswalker's Guides",
    )
    p_pub.add_argument(
        "--force",
        action="store_true",
        help="Republish all sets/guides regardless of state.json",
    )
    p_pub.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be published without writing EPUBs or updating state",
    )
    p_pub.set_defaults(func=_cmd_publish)

    p_aud = sub.add_parser(
        "audiobooks",
        help="Fetch official WotC Magic Story Podcast RSS and build audiobooks per set (mp3 folder or m4b)",
    )
    p_aud.add_argument(
        "--dest",
        required=True,
        help="Destination Audiobookshelf library root (e.g. /audiobooks)",
    )
    p_aud.add_argument(
        "--state",
        default="state.json",
        help="Path to JSON state file tracking published hashes (default: ./state.json)",
    )
    p_aud.add_argument(
        "--format",
        choices=VALID_AUDIO_FORMATS,
        default=os.environ.get("MTG_STORIES_AUDIO_FORMAT", "mp3").lower(),
        help="Output format: 'mp3' (fast stream-copy folder per set, default) or 'm4b' (single AAC file). Also configurable via MTG_STORIES_AUDIO_FORMAT.",
    )
    p_aud.add_argument(
        "--rss-url",
        default=DEFAULT_RSS_URL,
        help="Podcast RSS feed URL (default: official WotC Magic Story Podcast)",
    )
    p_aud.add_argument(
        "--set",
        action="append",
        help="Filter sets by chronological number or name substring (repeatable)",
    )
    p_aud.add_argument(
        "--include-extras",
        action="store_true",
        help="Include recap episodes, MagicCon panels, and non-story specials",
    )
    p_aud.add_argument(
        "--bitrate",
        default="96k",
        help="AAC bitrate for generated .m4b files (default: 96k)",
    )
    p_aud.add_argument(
        "--force",
        action="store_true",
        help="Rebuild all matching sets regardless of state.json",
    )
    p_aud.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be built without downloading or encoding",
    )
    p_aud.set_defaults(func=_cmd_audiobooks)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
