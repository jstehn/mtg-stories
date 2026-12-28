"""Tests for Typst parsing and EPUB generation."""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from mtg_stories.epub import build_set_epub
from mtg_stories.parser import StorySet, parse_story_file


def test_parse_story_markup_and_metadata(tmp_path: Path) -> None:
    img_dir = tmp_path / "001_Sample"
    img_dir.mkdir()
    img_file = img_dir / "01.jpg"
    img_file.write_bytes(b"\xff\xd8\xff\xe0dummyjpeg")

    typ_file = tmp_path / "001_Sample.typ"
    typ_file.write_text(
        """#import "@local/mtgstory:0.2.0": conf
#show: doc => conf(
    "Sample Episode",
    set_name: "Test Set",
    story_date: datetime(day: 27, month: 06, year: 2012),
    author: "Jane Doe",
    doc
)

#figure(image("001_Sample/01.jpg", height: 40%), caption: [Art by Artist], supplement: none, numbering: none)

Hello #emph[world] and #strong[bold] and #strike[#emph[crossed]].

#emph["An unmatched quote inside emph.]

#letter_block(border: true)[
Dear Planeswalker,

Signed, Jace.
]

== Revision 1 <rev1>

#jump("rev1", emph[>Start over.], "Revision 1")
""",
        encoding="utf-8",
    )

    doc = parse_story_file(typ_file, include_images=True)
    assert doc.title == "Sample Episode"
    assert doc.set_name == "Test Set"
    assert doc.author == "Jane Doe"
    assert doc.story_date is not None and doc.story_date.isoformat() == "2012-06-27"
    assert len(doc.images) == 1
    assert "<em>world</em>" in doc.body_xhtml
    assert "<strong>bold</strong>" in doc.body_xhtml
    assert "<del><em>crossed</em></del>" in doc.body_xhtml
    assert "<em>&quot;An unmatched quote inside emph.</em>" in doc.body_xhtml
    assert 'class="letter-block letter-block-bordered"' in doc.body_xhtml
    assert 'id="rev1"' in doc.body_xhtml
    assert 'href="#rev1"' in doc.body_xhtml

    # Build EPUB and verify structure & Calibre metadata
    story_set = StorySet(index=42, name="Test Set", source_path=typ_file, episode_paths=[typ_file])
    epub_path = build_set_epub(story_set, tmp_path / "out", include_images=True)
    assert epub_path.exists()

    with zipfile.ZipFile(epub_path, "r") as zf:
        names = zf.namelist()
        assert names[0] == "mimetype"
        assert zf.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
        assert zf.read("mimetype") == b"application/epub+zip"
        assert "OEBPS/content.opf" in names
        assert "OEBPS/cover.xhtml" in names
        assert "OEBPS/images/img-0001.jpg" in names

        opf_xml = zf.read("OEBPS/content.opf").decode("utf-8")
        assert 'name="calibre:series" content="Magic: The Gathering Story"' in opf_xml
        assert 'name="calibre:series_index" content="42"' in opf_xml
        assert 'properties="cover-image"' in opf_xml
        ET.fromstring(opf_xml.encode("utf-8"))

    # Verify --no-images omits images and cover
    epub_no_img = build_set_epub(story_set, tmp_path / "out_no_img", include_images=False)
    with zipfile.ZipFile(epub_no_img, "r") as zf:
        names = zf.namelist()
        assert "OEBPS/cover.xhtml" not in names
        assert not any(n.startswith("OEBPS/images/") for n in names)


def test_publish_incremental_state(tmp_path: Path) -> None:
    from mtg_stories.publish import publish_changed

    upstream = tmp_path / "upstream"
    stories = upstream / "stories"
    set_dir = stories / "001 - Test Set"
    set_dir.mkdir(parents=True)

    ep = set_dir / "001_Ep1.typ"
    ep.write_text(
        '#show: doc => conf("Ep 1", set_name: "Test Set", author: "A", doc)\n\nHello.\n',
        encoding="utf-8",
    )
    (stories / "001_Test Set.typ").write_text(
        '#show: doc => conf("Test Set", doc)\n#include "./001 - Test Set/001_Ep1.typ"\n',
        encoding="utf-8",
    )

    ingest = tmp_path / "ingest"
    state = tmp_path / "state.json"

    # First publish builds and drops 1 EPUB
    pub, skip = publish_changed(upstream_dir=upstream, dest_dir=ingest, state_path=state)
    assert (pub, skip) == (1, 0)
    assert (ingest / "001 - Test Set.epub").exists()

    # Simulate CWA deleting the ingested file; second run should skip unchanged set
    (ingest / "001 - Test Set.epub").unlink()
    pub, skip = publish_changed(upstream_dir=upstream, dest_dir=ingest, state_path=state)
    assert (pub, skip) == (0, 1)
    assert not (ingest / "001 - Test Set.epub").exists()

    # Modify story content; third run should republish
    ep.write_text(
        '#show: doc => conf("Ep 1", set_name: "Test Set", author: "A", doc)\n\nUpdated!\n',
        encoding="utf-8",
    )
    pub, skip = publish_changed(upstream_dir=upstream, dest_dir=ingest, state_path=state)
    assert (pub, skip) == (1, 0)
    assert (ingest / "001 - Test Set.epub").exists()


def test_parse_rss_audiobooks_and_author_enrichment(tmp_path: Path) -> None:
    from mtg_stories.audio import parse_rss_audiobooks

    upstream = tmp_path / "upstream"
    stories = upstream / "stories"
    set_dir = stories / "055 - Murders at Karlov Manor"
    set_dir.mkdir(parents=True)
    (set_dir / "001_Ghosts.typ").write_text(
        '#show: doc => conf("Ghosts", set_name: "Murders at Karlov Manor", author: "Seanan McGuire", doc)\n\nHi.\n',
        encoding="utf-8",
    )
    (stories / "055_Murders at Karlov Manor.typ").write_text(
        '#show: doc => conf("Murders at Karlov Manor", doc)\n#include "./055 - Murders at Karlov Manor/001_Ghosts.typ"\n',
        encoding="utf-8",
    )

    rss_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
  <channel>
    <title>The Magic Story Podcast</title>
    <itunes:image href="https://example.com/channel.jpg"/>
    <item>
      <title>Murders at Karlov Manor | #52: Ghosts of Our Past Recap</title>
      <guid>g-recap</guid>
      <enclosure url="https://example.com/52.mp3" type="audio/mpeg"/>
    </item>
    <item>
      <title>Murders at Karlov Manor | #51: Ghosts of Our Past Full Audio Story</title>
      <guid>g-story</guid>
      <pubDate>Mon, 08 Jan 2024 12:00:00 +0000</pubDate>
      <enclosure url="https://example.com/51.mp3" type="audio/mpeg"/>
      <itunes:image href="https://example.com/ep.jpg"/>
    </item>
  </channel>
</rss>
"""
    books = parse_rss_audiobooks(rss_xml, upstream_dir=upstream, include_extras=False)
    assert len(books) == 1
    b = books[0]
    assert b.name == "Murders at Karlov Manor"
    assert b.series_index == 55
    assert b.authors == ["Seanan McGuire"]
    assert len(b.episodes) == 1
    assert b.episodes[0].chapter_title == "Ghosts of Our Past"
    assert b.cover_url == "https://example.com/ep.jpg"
