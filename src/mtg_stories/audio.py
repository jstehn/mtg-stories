"""Fetch official WotC Magic Story Podcast episodes and build chaptered .m4b audiobooks."""

from __future__ import annotations

import datetime as dt
import email.utils
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from mtg_stories.cover import generate_audiobook_cover
from mtg_stories.epub import _sanitize_filename
from mtg_stories.parser import StorySet, discover_sets, parse_story_file

DEFAULT_RSS_URL = "https://feeds.transistor.fm/the-magic-the-gathering-story-podcast"
AUDIO_FORMAT_VERSION = "4"
VALID_AUDIO_FORMATS = ("mp3", "m4b")
ITUNES_NS = {"itunes": "http://www.itunes.com/dtds/podcast-1.0.dtd"}

# Non-story podcast extras (recaps, MagicCon panels, promo behind-the-scenes)
EXTRA_TITLE_RE = re.compile(
    r"\b("
    r"recap|magiccon|story so far|making a promo|best of the|"
    r"history of innistrad|meet the multiverse|dive into|"
    r"storytelling in|the tale of|the story of "
    r")\b",
    re.IGNORECASE,
)

EXCLUDED_PREFIXES = {
    "Meet Harless and Natalie at MagicCon: Las Vegas",
    "The Magic Story Podcast Live",
    "The Magic Story Podcast",
}

PREFIX_ALIASES = {
    "Magic: Presents: Pride": "Magic Presents: Pride",
}


@dataclass
class AudioEpisode:
    """A single episode from the official Magic Story Podcast RSS feed."""

    guid: str
    raw_title: str
    chapter_title: str
    audio_url: str
    pub_date: dt.date | None
    image_url: str | None
    summary: str = ""


@dataclass
class AudiobookSet:
    """A grouped set of audio episodes ready to be compiled into a single .m4b."""

    name: str
    series_index: int | None
    authors: list[str]
    episodes: list[AudioEpisode] = field(default_factory=list)
    cover_url: str | None = None
    story_artwork_path: Path | None = None


def _normalize_set_key(name: str) -> str:
    """Normalize set names so 'The Lost Caverns of Ixalan' matches 'Lost Caverns of Ixalan'."""
    s = name.lower().strip()
    s = re.sub(r"^the\s+", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return s


def _clean_chapter_title(rest: str) -> str:
    """Strip '#51: ' prefix and ' Full Audio Story' suffix for clean audiobook chapters."""
    cleaned = re.sub(r"^#\d+\s*:\s*", "", rest).strip()
    cleaned = re.sub(r"\s+Full Audio Story$", "", cleaned, flags=re.IGNORECASE).strip()
    return cleaned or rest.strip()


def _clean_episode_summary(raw_desc: str | None) -> str:
    """Strip HTML tags and podcast boilerplate ('Read the Story:', 'Edited by ...') from RSS description."""
    if not raw_desc:
        return ""
    text = re.sub(r"<[^>]+>", " ", raw_desc)
    text = html.unescape(text).replace("\xa0", " ")
    # Drop trailing boilerplate added to podcast show notes
    text = re.split(
        r"\b(?:Read the Story|Edited by|Sound Design|Produced by|Music by|Follow us|Subscribe)\b",
        text,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    text = re.sub(r"\s+", " ", text).strip(" \t\r\n-–—•")
    return text


def _parse_pub_date(raw: str | None) -> dt.date | None:
    if not raw:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(raw)
        return parsed.date()
    except (TypeError, ValueError):
        return None


def _build_upstream_index(
    upstream_dir: Path | None,
) -> dict[str, tuple[int, str, list[str], Path | None]]:
    """Map normalized set name -> (series_index, canonical_name, authors, lead_artwork_path)."""
    if not upstream_dir or not upstream_dir.exists():
        return {}
    mapping: dict[str, tuple[int, str, list[str], Path | None]] = {}
    sets: list[StorySet] = discover_sets(upstream_dir)
    for s in sets:
        authors: list[str] = []
        lead_art: Path | None = None
        for ep_path in s.episode_paths:
            doc = parse_story_file(ep_path, include_images=(lead_art is None))
            if doc.author:
                a = doc.author.strip()
                if a and a not in authors:
                    authors.append(a)
            if lead_art is None and doc.images:
                lead_art = doc.images[0].source_path
        mapping[_normalize_set_key(s.name)] = (s.index, s.name, authors, lead_art)
    return mapping


def parse_rss_audiobooks(
    xml_bytes: bytes,
    *,
    upstream_dir: Path | None = None,
    include_extras: bool = False,
) -> list[AudiobookSet]:
    """Parse Transistor RSS XML into chronological AudiobookSets, enriched with upstream metadata."""
    root = ET.fromstring(xml_bytes)
    channel = root.find("channel")
    if channel is None:
        return []

    channel_img_el = channel.find("itunes:image", namespaces=ITUNES_NS)
    channel_img = channel_img_el.attrib.get("href") if channel_img_el is not None else None

    upstream_map = _build_upstream_index(upstream_dir)

    grouped: dict[str, list[AudioEpisode]] = defaultdict(list)
    order: list[str] = []

    # RSS items are newest-first; iterate reversed so episodes are chronological
    for item in reversed(channel.findall("item")):
        title = (item.findtext("title") or "").strip()
        enc = item.find("enclosure")
        if enc is None or not enc.attrib.get("url"):
            continue

        if "|" in title:
            prefix, rest = [p.strip() for p in title.split("|", 1)]
        else:
            prefix, rest = "The Magic Story Podcast", title

        prefix = PREFIX_ALIASES.get(prefix, prefix)

        if not include_extras:
            if prefix in EXCLUDED_PREFIXES:
                continue
            if EXTRA_TITLE_RE.search(rest):
                continue

        guid = (item.findtext("guid") or enc.attrib["url"]).strip()
        img_el = item.find("itunes:image", namespaces=ITUNES_NS)
        img_url = img_el.attrib.get("href") if img_el is not None else channel_img

        ep = AudioEpisode(
            guid=guid,
            raw_title=title,
            chapter_title=_clean_chapter_title(rest),
            audio_url=enc.attrib["url"].strip(),
            pub_date=_parse_pub_date(item.findtext("pubDate")),
            image_url=img_url,
            summary=_clean_episode_summary(item.findtext("description")),
        )
        if prefix not in grouped:
            order.append(prefix)
        grouped[prefix].append(ep)

    result: list[AudiobookSet] = []
    for prefix in order:
        eps = grouped[prefix]
        norm = _normalize_set_key(prefix)
        if norm in upstream_map:
            series_index, canonical_name, authors, lead_art = upstream_map[norm]
        else:
            series_index = None
            canonical_name = prefix
            authors = []
            lead_art = None
        if not authors:
            authors = ["Wizards of the Coast"]

        cover_url = next((e.image_url for e in eps if e.image_url), channel_img)
        result.append(
            AudiobookSet(
                name=canonical_name,
                series_index=series_index,
                authors=authors,
                episodes=eps,
                cover_url=cover_url,
                story_artwork_path=lead_art,
            )
        )

    return result


def fetch_rss(rss_url: str = DEFAULT_RSS_URL) -> bytes:
    req = urllib.request.Request(rss_url, headers={"User-Agent": "mtg-stories/0.1"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def _download_file(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "mtg-stories/0.1"})
    with urllib.request.urlopen(req, timeout=120) as resp, dest.open("wb") as out:
        while chunk := resp.read(65536):
            out.write(chunk)


def _probe_duration_ms(audio_path: Path) -> int:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(audio_path),
        ],
        text=True,
    ).strip()
    return max(1, int(round(float(out) * 1000)))


def _escape_ffmeta(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("=", "\\=")
        .replace(";", "\\;")
        .replace("#", "\\#")
        .replace("\n", "\\\n")
    )


def _build_audiobook_description(book: AudiobookSet) -> str:
    """Build a readable audiobook summary from set metadata and episode synopses."""
    dates = [e.pub_date for e in book.episodes if e.pub_date is not None]
    date_span = ""
    if dates:
        d_min, d_max = min(dates), max(dates)
        if d_min.strftime("%B %Y") == d_max.strftime("%B %Y"):
            date_span = d_min.strftime("%B %Y")
        else:
            date_span = f"{d_min.strftime('%B %Y')} – {d_max.strftime('%B %Y')}"

    lead = f"Official Magic: The Gathering audio fiction for {book.name}"
    if date_span:
        lead += f" ({date_span})"
    lead += f", narrated across {len(book.episodes)} chapters."

    parts = [lead]
    # Include the first episode's cleaned blurb as a hook if available
    first_blurb = next((e.summary for e in book.episodes if e.summary), "")
    if first_blurb:
        parts.append(first_blurb)

    ch_list = " • ".join(f"{i}. {e.chapter_title}" for i, e in enumerate(book.episodes, start=1))
    parts.append(f"Chapters: {ch_list}")
    return "\n\n".join(parts)


def _write_ffmetadata(
    meta_path: Path,
    *,
    book: AudiobookSet,
    series_name: str,
    chapters: list[tuple[str, int, int]],
) -> None:
    dates = [e.pub_date for e in book.episodes if e.pub_date is not None]
    year = str(min(dates).year) if dates else str(dt.date.today().year)
    authors_str = ", ".join(book.authors)
    description = _build_audiobook_description(book)

    lines = [
        ";FFMETADATA1",
        f"title={_escape_ffmeta(book.name)}",
        f"album={_escape_ffmeta(book.name)}",
        f"artist={_escape_ffmeta(authors_str)}",
        f"album_artist={_escape_ffmeta(authors_str)}",
        "publisher=Wizards of the Coast",
        f"date={year}",
        "genre=Fantasy",
        f"grouping={_escape_ffmeta(series_name)}",
        f"description={_escape_ffmeta(description)}",
        f"comment={_escape_ffmeta(description)}",
    ]
    for ch_title, start_ms, end_ms in chapters:
        lines.extend(
            [
                "[CHAPTER]",
                "TIMEBASE=1/1000",
                f"START={start_ms}",
                f"END={end_ms}",
                f"title={_escape_ffmeta(ch_title)}",
            ]
        )
    meta_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_abs_metadata_json(
    dest_path: Path,
    *,
    book: AudiobookSet,
    series_display_name: str = "Magic: The Gathering Story",
) -> None:
    """Write Audiobookshelf-native metadata.json sidecar alongside the .m4b."""
    dates = [e.pub_date for e in book.episodes if e.pub_date is not None]
    year = str(min(dates).year) if dates else str(dt.date.today().year)
    series_entry = (
        f"{series_display_name} #{book.series_index}"
        if book.series_index is not None
        else series_display_name
    )
    payload = {
        "tags": ["Magic: The Gathering", "Fantasy", book.name],
        "genres": ["Fantasy"],
        "title": book.name,
        "authors": book.authors,
        "narrators": ["Wizards of the Coast"],
        "series": [series_entry],
        "publisher": "Wizards of the Coast",
        "publishedYear": year,
        "language": "en",
        "description": _build_audiobook_description(book),
    }
    tmp = dest_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, dest_path)


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _fingerprint_audiobook(
    book: AudiobookSet,
    *,
    include_extras: bool,
    audio_format: str = "mp3",
) -> str:
    """Hash everything that affects the output audiobook (episodes, upstream index/authors, cover, format).

    If the podcast publishes a set before polarkac/MTG-Stories adds it, the fingerprint changes
    automatically once GitHub catches up with series_index, real authors, and story artwork.
    """
    h = hashlib.sha256()
    h.update(
        f"audio_v={AUDIO_FORMAT_VERSION};fmt={audio_format};extras={include_extras}\n".encode("utf-8")
    )
    h.update(f"name={book.name};idx={book.series_index};authors={book.authors}\n".encode("utf-8"))
    if book.story_artwork_path and book.story_artwork_path.exists():
        h.update(f"art={_file_sha256(book.story_artwork_path)}\n".encode("utf-8"))
    else:
        h.update(f"rss_cover={book.cover_url or ''}\n".encode("utf-8"))
    for ep in book.episodes:
        h.update(f"{ep.guid}|{ep.chapter_title}|{ep.audio_url}\n".encode("utf-8"))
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
    tmp = state_path.with_suffix(state_path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, state_path)


def _atomic_copy(src: Path, dst: Path) -> None:
    """Copy src to dst on a potentially different filesystem via a hidden temp file + rename."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_dst = dst.parent / f".{dst.name}.tmp"
    shutil.copyfile(src, tmp_dst)
    os.replace(tmp_dst, dst)


def _prepare_cover(book: AudiobookSet, tmp_dir: Path) -> Path | None:
    if book.story_artwork_path and book.story_artwork_path.exists():
        return generate_audiobook_cover(
            source_image=book.story_artwork_path,
            output_path=tmp_dir / "cover.jpg",
            title=book.name,
            authors=book.authors,
            series_index=book.series_index,
        )
    if book.cover_url:
        try:
            cand = tmp_dir / "cover.jpg"
            _download_file(book.cover_url, cand)
            if cand.stat().st_size > 0:
                return cand
        except OSError:
            return None
    return None


def build_mp3_folder_for_set(
    book: AudiobookSet,
    dest_root: Path,
    *,
    series_name: str = "Magic The Gathering Story",
) -> Path:
    """Download episode MP3s, stream-copy ID3 tags + cover (no re-encoding), and write metadata.json."""
    safe_name = _sanitize_filename(book.name)
    folder_label = (
        f"{book.series_index:03d} - {safe_name}" if book.series_index is not None else safe_name
    )
    book_dir = dest_root / "Wizards of the Coast" / series_name / folder_label
    book_dir.mkdir(parents=True, exist_ok=True)

    dates = [e.pub_date for e in book.episodes if e.pub_date is not None]
    year = str(min(dates).year) if dates else str(dt.date.today().year)
    authors_str = ", ".join(book.authors)
    description = _build_audiobook_description(book)
    total = len(book.episodes)

    with tempfile.TemporaryDirectory(prefix="mtg-audio-") as tmp_str:
        tmp_dir = Path(tmp_str)
        cover_file = _prepare_cover(book, tmp_dir)

        expected_files: set[str] = set()
        for i, ep in enumerate(book.episodes, start=1):
            ch_safe = _sanitize_filename(ep.chapter_title)
            mp3_name = f"{i:02d} - {ch_safe}.mp3"
            expected_files.add(mp3_name)
            final_mp3 = book_dir / mp3_name

            raw_mp3 = tmp_dir / f"raw_{i:03d}.mp3"
            _download_file(ep.audio_url, raw_mp3)

            tagged_mp3 = tmp_dir / f"tagged_{i:03d}.mp3"
            cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw_mp3)]
            if cover_file is not None:
                cmd.extend(["-i", str(cover_file), "-map", "0:a", "-map", "1:v", "-c:v", "copy", "-disposition:v:0", "attached_pic"])
            else:
                cmd.extend(["-map", "0:a"])

            cmd.extend(
                [
                    "-c:a",
                    "copy",
                    "-id3v2_version",
                    "3",
                    "-metadata",
                    f"title={ep.chapter_title}",
                    "-metadata",
                    f"album={book.name}",
                    "-metadata",
                    f"artist={authors_str}",
                    "-metadata",
                    f"album_artist={authors_str}",
                    "-metadata",
                    "publisher=Wizards of the Coast",
                    "-metadata",
                    f"track={i}/{total}",
                    "-metadata",
                    f"date={year}",
                    "-metadata",
                    "genre=Fantasy",
                    "-metadata",
                    f"comment={description}",
                    str(tagged_mp3),
                ]
            )
            subprocess.run(cmd, check=True)
            _atomic_copy(tagged_mp3, final_mp3)

        # Clean up any leftover .m4b or renamed .mp3 files from prior format/versions
        for existing in book_dir.iterdir():
            if existing.suffix.lower() == ".m4b":
                existing.unlink(missing_ok=True)
            elif existing.suffix.lower() == ".mp3" and existing.name not in expected_files:
                existing.unlink(missing_ok=True)

        if cover_file is not None:
            _atomic_copy(cover_file, book_dir / "cover.jpg")
        _write_abs_metadata_json(book_dir / "metadata.json", book=book)

    return book_dir


def build_m4b_for_set(
    book: AudiobookSet,
    dest_root: Path,
    *,
    series_name: str = "Magic The Gathering Story",
    bitrate: str = "96k",
) -> Path:
    """Download episodes, generate story-artwork cover, encode .m4b in /tmp, and place atomically."""
    safe_name = _sanitize_filename(book.name)
    folder_label = (
        f"{book.series_index:03d} - {safe_name}" if book.series_index is not None else safe_name
    )
    book_dir = dest_root / "Wizards of the Coast" / series_name / folder_label
    book_dir.mkdir(parents=True, exist_ok=True)
    final_m4b = book_dir / f"{folder_label}.m4b"

    # Work in local /tmp so downloads and ffmpeg encoding avoid NAS network I/O
    with tempfile.TemporaryDirectory(prefix="mtg-audio-") as tmp_str:
        tmp_dir = Path(tmp_str)
        concat_lines: list[str] = []
        chapters: list[tuple[str, int, int]] = []
        cursor_ms = 0

        for i, ep in enumerate(book.episodes, start=1):
            ep_file = tmp_dir / f"ep_{i:03d}.mp3"
            _download_file(ep.audio_url, ep_file)
            dur_ms = _probe_duration_ms(ep_file)
            chapters.append((ep.chapter_title, cursor_ms, cursor_ms + dur_ms))
            cursor_ms += dur_ms
            concat_lines.append(f"file '{ep_file.as_posix()}'")

        concat_list = tmp_dir / "concat.txt"
        concat_list.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")

        meta_file = tmp_dir / "ffmetadata.txt"
        _write_ffmetadata(meta_file, book=book, series_name=series_name, chapters=chapters)

        cover_file = _prepare_cover(book, tmp_dir)

        tmp_m4b = tmp_dir / f"{folder_label}.m4b"
        cmd = [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list),
            "-i",
            str(meta_file),
        ]
        if cover_file is not None:
            cmd.extend(["-i", str(cover_file)])

        cmd.extend(["-map", "0:a", "-map_metadata", "1", "-map_chapters", "1"])
        if cover_file is not None:
            cmd.extend(["-map", "2:v", "-c:v", "copy", "-disposition:v:0", "attached_pic"])

        cmd.extend(
            [
                "-c:a",
                "aac",
                "-b:a",
                bitrate,
                "-movflags",
                "+faststart",
                "-f",
                "ipod",
                str(tmp_m4b),
            ]
        )
        subprocess.run(cmd, check=True)

        _atomic_copy(tmp_m4b, final_m4b)
        # Clean up any leftover .mp3 files if switching from mp3 -> m4b
        for existing in book_dir.glob("*.mp3"):
            existing.unlink(missing_ok=True)
        if cover_file is not None:
            _atomic_copy(cover_file, book_dir / "cover.jpg")
        _write_abs_metadata_json(book_dir / "metadata.json", book=book)

    return final_m4b


def publish_audiobooks(
    *,
    dest_dir: Path,
    state_path: Path,
    upstream_dir: Path | None = None,
    rss_url: str = DEFAULT_RSS_URL,
    include_extras: bool = False,
    set_filters: list[str] | None = None,
    audio_format: str = "mp3",
    bitrate: str = "96k",
    force: bool = False,
    dry_run: bool = False,
) -> tuple[int, int]:
    """Fetch RSS and build only new/changed audiobooks (mp3 folder or m4b) into dest_dir."""
    if audio_format not in VALID_AUDIO_FORMATS:
        raise ValueError(f"Unsupported audio_format {audio_format!r}; expected one of {VALID_AUDIO_FORMATS}")

    xml_bytes = fetch_rss(rss_url)
    books = parse_rss_audiobooks(
        xml_bytes,
        upstream_dir=upstream_dir,
        include_extras=include_extras,
    )

    if set_filters:
        filtered: list[AudiobookSet] = []
        for b in books:
            for f in set_filters:
                fs = f.strip()
                if fs.isdigit() and b.series_index is not None and int(fs) == b.series_index:
                    filtered.append(b)
                    break
                if not fs.isdigit() and fs.lower() in b.name.lower():
                    filtered.append(b)
                    break
        books = filtered

    state = _load_state(state_path)
    published = 0
    skipped = 0
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    for book in books:
        # Stable key based on normalized set name so state survives when upstream later assigns a series_index
        key = f"audio:{_normalize_set_key(book.name)}"
        fp = _fingerprint_audiobook(
            book, include_extras=include_extras, audio_format=audio_format
        )
        prev = state.get(key, {})
        if not force and prev.get("hash") == fp:
            skipped += 1
            continue

        if dry_run:
            art_src = "story-art" if book.story_artwork_path else "rss-fallback"
            print(
                f"[dry-run] would build {key} ({audio_format}, idx={book.series_index}, {len(book.episodes)} ch, {art_src}, authors: {', '.join(book.authors)})"
            )
            published += 1
            continue

        print(f"[building] {book.name} ({len(book.episodes)} episodes, {audio_format}) ...")
        if audio_format == "m4b":
            out_path = build_m4b_for_set(book, dest_dir, bitrate=bitrate)
            book_dir = out_path.parent
            total_bytes = out_path.stat().st_size
            label = out_path.name
        else:
            book_dir = build_mp3_folder_for_set(book, dest_dir)
            total_bytes = sum(p.stat().st_size for p in book_dir.glob("*.mp3"))
            label = f"{book_dir.name}/"

        new_book_dir_rel = book_dir.relative_to(dest_dir).as_posix()

        # If folder moved (e.g. unnumbered -> numbered after upstream caught up), remove old folder
        old_book_dir_rel = prev.get("book_dir")
        if old_book_dir_rel and old_book_dir_rel != new_book_dir_rel:
            old_dir = (dest_dir / old_book_dir_rel).resolve()
            if old_dir.exists() and dest_dir.resolve() in old_dir.parents:
                shutil.rmtree(old_dir, ignore_errors=True)
                print(f"[cleanup] removed superseded folder {old_book_dir_rel}")

        # Remove any legacy numeric-keyed state entry (v1 format) for this set
        if book.series_index is not None:
            state.pop(f"audio:{book.series_index:03d}", None)

        size_mb = total_bytes / (1024 * 1024)
        print(f"[published] {label} ({len(book.episodes)} ch, {size_mb:.1f} MB)")
        state[key] = {
            "name": book.name,
            "format": audio_format,
            "series_index": "" if book.series_index is None else str(book.series_index),
            "hash": fp,
            "file": label,
            "book_dir": new_book_dir_rel,
            "episodes": str(len(book.episodes)),
            "published_at": now_iso,
        }
        _save_state(state_path, state)
        published += 1

    print(f"Audiobook publish complete: {published} published, {skipped} unchanged.")
    return published, skipped
