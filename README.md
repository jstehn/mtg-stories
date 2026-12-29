# mtg-stories

Build Calibre-ready EPUBs from [`polarkac/MTG-Stories`](https://github.com/polarkac/MTG-Stories) without downloading ~2.5 GB of pre-compiled PDFs.

## Features

- **Lightweight upstream sync**: Uses a shallow, blobless sparse git checkout (`--depth 1 --filter=blob:none`) that skips `*.pdf` files, keeping only `.typ` sources and artwork.
- **One EPUB per set**: Compiles each MTG set into a single EPUB with every episode as a chapter, plus Planeswalker's Guides.
- **Calibre-ready metadata**: Populates EPUB 3 `belongs-to-collection` + `group-position` and EPUB 2 `calibre:series` / `calibre:series_index` for chronological sorting in Calibre, along with authors, publication dates, tags, and cover artwork.
- **Optional text-only mode**: Pass `--no-images` to omit embedded artwork and covers.

## Setup (NixOS / direnv)

```bash
cd mtg-stories
direnv allow
```

Or run directly inside a Nix devshell:

```bash
nix develop
```

## Usage

### 1. Sync upstream sources (skips PDFs)

```bash
python -m mtg_stories sync
# Optional: skip images too
python -m mtg_stories sync --no-images
```

### 2. List available sets & Planeswalker's Guides

```bash
python -m mtg_stories list
```

### 3. Build EPUBs for Calibre

```bash
# Build all story sets + Planeswalker's Guides into ./dist/
python -m mtg_stories build

# Build specific sets by chronological number or name substring
python -m mtg_stories build --set 1 --set Strixhaven --set Bloomburrow

# Build text-only EPUBs (no embedded artwork)
python -m mtg_stories build --no-images

# Build only Planeswalker's Guides
python -m mtg_stories build --guides-only
```

### 4. Incremental publish to Calibre-Web Automated ingest

```bash
# Sync upstream, build only new/changed sets & guides, and atomically drop into ingest dir
python -m mtg_stories publish --sync --dest /path/to/calibre-ingest --state state.json

# Preview what would be published without writing
python -m mtg_stories publish --dest /path/to/calibre-ingest --state state.json --dry-run
```

### 5. Build audiobooks for Audiobookshelf (`mp3` folder or `.m4b`)

Fetches official audio readings from *The Magic Story Podcast* RSS feed, matches each set against `upstream/` for chronological numbering, story authors, and story-artwork covers, filters out recap/panel extras by default, and writes one audiobook per set (`mp3` folder with stream-copied ID3 tags + `cover.jpg` + `metadata.json` by default, or single-file `.m4b` via `--format m4b` / `MTG_STORIES_AUDIO_FORMAT=m4b`):

```bash
python -m mtg_stories audiobooks --dest /path/to/audiobooks --state state.json

# Optional: encode single chaptered .m4b files instead
python -m mtg_stories audiobooks --dest /path/to/audiobooks --state state.json --format m4b

# Preview without downloading
python -m mtg_stories audiobooks --dest /path/to/audiobooks --state state.json --dry-run
```

### Docker / Homelab

Pushing to `main` builds `ghcr.io/jstehn/mtg-stories:latest` via GitHub Actions. On the Docker host, Ofelia runs `mtg-stories --upstream /data/upstream publish --sync --dest /ingest --state /data/state.json` weekly.

To trigger an immediate run on the Docker host:

```bash
docker exec mtg-stories mtg-stories --upstream /data/upstream publish --sync --dest /ingest --state /data/state.json
```

### Importing into Calibre

In Calibre, choose **Add books -> Add from folders and sub-folders** and select `dist/` (or `dist/stories/` and `dist/guides/`). Calibre will automatically group books into:
- Series: **Magic: The Gathering Story** (indexed chronologically `1..N`)
- Series: **Magic: The Gathering — Planeswalker's Guides** (indexed `1..N`)
