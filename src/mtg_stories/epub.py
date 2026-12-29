"""Calibre-ready EPUB 3 (+ EPUB 2 NCX) builder for MTG Stories."""

from __future__ import annotations

import datetime as dt
import html
import mimetypes
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path

from mtg_stories.cover import generate_epub_cover_bytes
from mtg_stories.parser import ImageRef, PlaneswalkersGuide, StoryDocument, StorySet, parse_story_file

EPUB_UUID_NAMESPACE = uuid.UUID("7f3b5c42-4c1a-4b92-a38f-1d9e0f5b2a11")

STYLESHEET = """\
body {
  font-family: Georgia, "Times New Roman", serif;
  line-height: 1.55;
  margin: 1em 1.2em;
}

h1, h2, h3, h4 {
  font-family: Georgia, "Times New Roman", serif;
  line-height: 1.25;
  page-break-after: avoid;
}

.title-page {
  text-align: center;
  margin-top: 15%;
}

.title-page h1 {
  font-size: 2em;
  margin-bottom: 0.4em;
}

.title-page .series-info {
  font-style: italic;
  font-size: 1.1em;
  margin-bottom: 1.2em;
}

.title-page .meta-line {
  font-size: 0.95em;
  margin: 0.3em 0;
}

.cover-page {
  text-align: center;
  margin: 0;
  padding: 0;
}

.cover-page img {
  max-width: 100%;
  max-height: 95vh;
  object-fit: contain;
}

.chapter-header {
  text-align: center;
  margin-bottom: 1.8em;
  padding-bottom: 0.8em;
  border-bottom: 1px solid currentColor;
}

.chapter-header h1 {
  font-size: 1.6em;
  margin: 0 0 0.35em 0;
}

.chapter-meta {
  font-size: 0.9em;
  font-style: italic;
  margin: 0.2em 0;
}

p {
  margin: 0.65em 0;
  text-align: justify;
}

.align-center, .align-center p {
  text-align: center;
}

.align-right, .align-right p {
  text-align: right;
}

.align-left, .align-left p {
  text-align: left;
}

figure.story-figure {
  margin: 1.2em auto;
  text-align: center;
  page-break-inside: avoid;
}

figure.story-figure img {
  max-width: 100%;
  height: auto;
}

figure.story-figure figcaption {
  font-size: 0.85em;
  font-style: italic;
  margin-top: 0.4em;
}

.image-grid {
  margin: 1.2em 0;
}

blockquote.letter-block {
  margin: 1em 1.5em;
  padding: 0.6em 1em;
}

blockquote.letter-block-bordered {
  border: 1px solid currentColor;
}

blockquote.callout {
  margin: 1em 1.2em;
  padding: 0.4em 0.9em;
  border-left: 3px solid currentColor;
}

hr.scene-break {
  border: 0;
  border-top: 1px solid currentColor;
  width: 40%;
  margin: 1.4em auto;
}

hr.page-break {
  border: 0;
  page-break-after: always;
}

.vspace {
  height: 0.8em;
}

a.jump-link {
  text-decoration: underline;
}

.jump-target {
  font-size: 0.9em;
  font-style: italic;
}
"""


@dataclass
class _EmbeddedImage:
    item_id: str
    href: str  # relative to OEBPS/
    media_type: str
    source_path: Path


def _media_type_for(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        return "image/jpeg"
    if ext == ".png":
        return "image/png"
    if ext == ".webp":
        return "image/webp"
    if ext == ".gif":
        return "image/gif"
    if ext == ".svg":
        return "image/svg+xml"
    guess, _ = mimetypes.guess_type(str(path))
    return guess or "application/octet-stream"


def _sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]', "", name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _wrap_xhtml(title: str, body: str, *, body_class: str = "") -> str:
    cls_attr = f' class="{body_class}"' if body_class else ""
    doc = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en" lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8"/>\n'
        f"  <title>{html.escape(title)}</title>\n"
        '  <link rel="stylesheet" type="text/css" href="style.css"/>\n'
        "</head>\n"
        f"<body{cls_attr}>\n"
        f"{body}\n"
        "</body>\n"
        "</html>\n"
    )
    # Validate well-formed XML so Calibre / e-readers never choke on a chapter
    ET.fromstring(doc.encode("utf-8"))
    return doc


def _build_epub_archive(
    *,
    output_path: Path,
    book_title: str,
    series_name: str,
    series_index: int,
    documents: list[StoryDocument],
    subjects: list[str],
    include_images: bool,
) -> Path:
    """Write a complete EPUB 3 (+ NCX) archive to output_path."""
    book_uuid = str(uuid.uuid5(EPUB_UUID_NAMESPACE, f"{series_name}:{series_index}:{book_title}"))

    # Collect unique authors in order of appearance
    authors: list[str] = []
    for doc in documents:
        if doc.author:
            a = doc.author.strip()
            if a and a not in authors:
                authors.append(a)
    if not authors:
        authors = ["Wizards of the Coast"]

    dates = [d.story_date for d in documents if d.story_date is not None]
    pub_date = min(dates) if dates else dt.date.today()

    # Deduplicate & register all embedded images
    img_by_path: dict[Path, _EmbeddedImage] = {}
    embedded_images: list[_EmbeddedImage] = []
    img_counter = 0

    def register_img(ref: ImageRef) -> _EmbeddedImage:
        nonlocal img_counter
        if ref.source_path in img_by_path:
            return img_by_path[ref.source_path]
        img_counter += 1
        ext = ref.source_path.suffix.lower() or ".jpg"
        item_id = f"img-{img_counter:04d}"
        href = f"images/img-{img_counter:04d}{ext}"
        emb = _EmbeddedImage(
            item_id=item_id,
            href=href,
            media_type=_media_type_for(ref.source_path),
            source_path=ref.source_path,
        )
        img_by_path[ref.source_path] = emb
        embedded_images.append(emb)
        return emb

    # Render chapters and replace image placeholders
    chapters: list[tuple[str, str, str, str]] = []  # (id, href, title, xhtml)
    for idx, doc in enumerate(documents, start=1):
        body_html = doc.body_xhtml
        for ref in doc.images:
            emb = register_img(ref)
            body_html = body_html.replace(ref.placeholder_id, emb.href)

        meta_parts: list[str] = []
        if doc.author:
            meta_parts.append(f"By {html.escape(doc.author)}")
        if doc.story_date:
            meta_parts.append(doc.story_date.strftime("%B %d, %Y"))
        meta_html = (
            f'<p class="chapter-meta">{" &#8226; ".join(meta_parts)}</p>'
            if meta_parts
            else ""
        )
        chapter_body = (
            '<div class="chapter-header">\n'
            f"  <h1>{html.escape(doc.title)}</h1>\n"
            f"  {meta_html}\n"
            "</div>\n"
            f"{body_html}"
        )
        ch_id = f"ch-{idx:03d}"
        ch_href = f"ch-{idx:03d}.xhtml"
        ch_xhtml = _wrap_xhtml(doc.title, chapter_body)
        chapters.append((ch_id, ch_href, doc.title, ch_xhtml))

    # Generate a crisp 2:3 portrait cover with title/series/authors (when images enabled)
    cover_bytes: bytes | None = None
    if include_images:
        lead_art = embedded_images[0].source_path if embedded_images else None
        cover_bytes = generate_epub_cover_bytes(
            source_image=lead_art,
            title=book_title,
            authors=authors,
            series_name=series_name,
            series_index=series_index,
        )

    # Cover page (when cover image is available)
    cover_xhtml: str | None = None
    if cover_bytes is not None:
        cover_xhtml = _wrap_xhtml(
            f"{book_title} — Cover",
            f'<div class="cover-page"><img src="images/cover.jpg" alt="{html.escape(book_title)}"/></div>',
        )

    # Title page
    date_span = ""
    if dates:
        d_min, d_max = min(dates), max(dates)
        if d_min == d_max:
            date_span = d_min.strftime("%B %d, %Y")
        else:
            date_span = f"{d_min.strftime('%B %Y')} – {d_max.strftime('%B %Y')}"
    title_body_lines = [
        '<div class="title-page">',
        f"  <h1>{html.escape(book_title)}</h1>",
        f'  <p class="series-info">{html.escape(series_name)} — Book {series_index}</p>',
        f'  <p class="meta-line">By {html.escape(", ".join(authors))}</p>',
    ]
    if date_span:
        title_body_lines.append(f'  <p class="meta-line">{html.escape(date_span)}</p>')
    if len(documents) > 1:
        title_body_lines.append(f'  <p class="meta-line">{len(documents)} Episodes</p>')
    title_body_lines.append(
        '  <p class="meta-line">Compiled from polarkac/MTG-Stories</p>'
    )
    title_body_lines.append("</div>")
    title_xhtml = _wrap_xhtml(book_title, "\n".join(title_body_lines))

    # EPUB 3 nav.xhtml
    nav_items = [
        f'      <li><a href="{href}">{html.escape(title)}</a></li>'
        for _, href, title, _ in chapters
    ]
    nav_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en" lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8"/>\n'
        f"  <title>{html.escape(book_title)} — Contents</title>\n"
        '  <link rel="stylesheet" type="text/css" href="style.css"/>\n'
        "</head>\n"
        "<body>\n"
        '  <nav epub:type="toc" id="toc">\n'
        "    <h1>Table of Contents</h1>\n"
        "    <ol>\n"
        + "\n".join(nav_items)
        + "\n    </ol>\n"
        "  </nav>\n"
        "</body>\n"
        "</html>\n"
    )

    # EPUB 2 toc.ncx
    ncx_points: list[str] = []
    for play_order, (_, href, title, _) in enumerate(chapters, start=1):
        ncx_points.append(
            f'    <navPoint id="navPoint-{play_order}" playOrder="{play_order}">\n'
            f"      <navLabel><text>{html.escape(title)}</text></navLabel>\n"
            f'      <content src="{href}"/>\n'
            "    </navPoint>"
        )
    toc_ncx = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
        "  <head>\n"
        f'    <meta name="dtb:uid" content="urn:uuid:{book_uuid}"/>\n'
        '    <meta name="dtb:depth" content="1"/>\n'
        '    <meta name="dtb:totalPageCount" content="0"/>\n'
        '    <meta name="dtb:maxPageNumber" content="0"/>\n'
        "  </head>\n"
        f"  <docTitle><text>{html.escape(book_title)}</text></docTitle>\n"
        "  <navMap>\n"
        + "\n".join(ncx_points)
        + "\n  </navMap>\n"
        "</ncx>\n"
    )

    # OEBPS/content.opf
    modified_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    creator_lines = [
        f"    <dc:creator>{html.escape(a)}</dc:creator>" for a in authors
    ]
    subject_lines = [
        f"    <dc:subject>{html.escape(s)}</dc:subject>" for s in subjects
    ]
    cover_meta = '    <meta name="cover" content="cover-img"/>\n' if cover_bytes is not None else ""

    manifest_lines = [
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
        '    <item id="css" href="style.css" media-type="text/css"/>',
        '    <item id="title-page" href="title.xhtml" media-type="application/xhtml+xml"/>',
    ]
    if cover_xhtml is not None:
        manifest_lines.append(
            '    <item id="cover-page" href="cover.xhtml" media-type="application/xhtml+xml"/>'
        )
        manifest_lines.append(
            '    <item id="cover-img" href="images/cover.jpg" media-type="image/jpeg" properties="cover-image"/>'
        )
    for ch_id, ch_href, _, _ in chapters:
        manifest_lines.append(
            f'    <item id="{ch_id}" href="{ch_href}" media-type="application/xhtml+xml"/>'
        )
    for emb in embedded_images:
        manifest_lines.append(
            f'    <item id="{emb.item_id}" href="{emb.href}" media-type="{emb.media_type}"/>'
        )

    spine_lines: list[str] = []
    if cover_xhtml is not None:
        spine_lines.append('    <itemref idref="cover-page"/>')
    spine_lines.append('    <itemref idref="title-page"/>')
    for ch_id, _, _, _ in chapters:
        spine_lines.append(f'    <itemref idref="{ch_id}"/>')

    # Build a clean book summary for dc:description
    ep_titles = [d.title for d in documents]
    if len(documents) > 1:
        summary_parts = [
            f"Official Magic: The Gathering fiction for {book_title}",
        ]
        if date_span:
            summary_parts[0] += f" ({date_span})"
        summary_parts[0] += f", collecting {len(documents)} episodes."
        summary_parts.append(
            "Episodes: " + " • ".join(f"{i}. {t}" for i, t in enumerate(ep_titles, start=1))
        )
        description_text = "\n\n".join(summary_parts)
    else:
        summary = f"Official Magic: The Gathering lore: {book_title}"
        if date_span:
            summary += f" ({date_span})"
        summary += "."
        description_text = summary

    content_opf = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f'    <dc:identifier id="bookid">urn:uuid:{book_uuid}</dc:identifier>\n'
        f"    <dc:title>{html.escape(book_title)}</dc:title>\n"
        + "\n".join(creator_lines)
        + "\n"
        "    <dc:language>en</dc:language>\n"
        f"    <dc:date>{pub_date.isoformat()}</dc:date>\n"
        "    <dc:publisher>Wizards of the Coast</dc:publisher>\n"
        f"    <dc:description>{html.escape(description_text)}</dc:description>\n"
        + "\n".join(subject_lines)
        + "\n"
        f'    <meta property="dcterms:modified">{modified_iso}</meta>\n'
        f'    <meta property="belongs-to-collection" id="series">{html.escape(series_name)}</meta>\n'
        '    <meta refines="#series" property="collection-type">series</meta>\n'
        f'    <meta refines="#series" property="group-position">{series_index}</meta>\n'
        f'    <meta name="calibre:series" content="{html.escape(series_name, quote=True)}"/>\n'
        f'    <meta name="calibre:series_index" content="{series_index}"/>\n'
        f"{cover_meta}"
        "  </metadata>\n"
        "  <manifest>\n"
        + "\n".join(manifest_lines)
        + "\n  </manifest>\n"
        '  <spine toc="ncx">\n'
        + "\n".join(spine_lines)
        + "\n  </spine>\n"
        "</package>\n"
    )

    container_xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        "  <rootfiles>\n"
        '    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
        "  </rootfiles>\n"
        "</container>\n"
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w") as zf:
        # EPUB spec: mimetype MUST be first and uncompressed
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container_xml, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/content.opf", content_opf, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/nav.xhtml", nav_xhtml, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/toc.ncx", toc_ncx, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/style.css", STYLESHEET, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/title.xhtml", title_xhtml, compress_type=zipfile.ZIP_DEFLATED)
        if cover_xhtml is not None:
            zf.writestr("OEBPS/cover.xhtml", cover_xhtml, compress_type=zipfile.ZIP_DEFLATED)
        if cover_bytes is not None:
            zf.writestr("OEBPS/images/cover.jpg", cover_bytes, compress_type=zipfile.ZIP_STORED)
        for _, ch_href, _, ch_xhtml in chapters:
            zf.writestr(f"OEBPS/{ch_href}", ch_xhtml, compress_type=zipfile.ZIP_DEFLATED)
        for emb in embedded_images:
            # Images are already compressed (jpg/png/webp); store or deflate
            zf.write(emb.source_path, f"OEBPS/{emb.href}", compress_type=zipfile.ZIP_STORED)

    return output_path


def build_set_epub(
    story_set: StorySet,
    output_dir: Path,
    *,
    include_images: bool = True,
    series_name: str = "Magic: The Gathering Story",
) -> Path:
    """Build one Calibre-ready EPUB for an entire MTG set."""
    documents = [
        parse_story_file(ep_path, include_images=include_images)
        for ep_path in story_set.episode_paths
    ]
    filename = f"{story_set.index:03d} - {_sanitize_filename(story_set.name)}.epub"
    return _build_epub_archive(
        output_path=output_dir / filename,
        book_title=story_set.name,
        series_name=series_name,
        series_index=story_set.index,
        documents=documents,
        subjects=["Magic: The Gathering", "Fantasy", story_set.name],
        include_images=include_images,
    )


def build_guide_epub(
    guide: PlaneswalkersGuide,
    output_dir: Path,
    *,
    include_images: bool = True,
    series_name: str = "Magic: The Gathering — Planeswalker's Guides",
) -> Path:
    """Build one Calibre-ready EPUB for a Planeswalker's Guide."""
    doc = parse_story_file(guide.source_path, include_images=include_images)
    filename = f"{guide.index:03d} - {_sanitize_filename(guide.name)}.epub"
    return _build_epub_archive(
        output_path=output_dir / filename,
        book_title=doc.title,
        series_name=series_name,
        series_index=guide.index,
        documents=[doc],
        subjects=["Magic: The Gathering", "Fantasy", "Planeswalker's Guide"],
        include_images=include_images,
    )
