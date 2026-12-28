"""Parser for polarkac/MTG-Stories Typst (.typ) files into structured XHTML."""

from __future__ import annotations

import datetime as dt
import html
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class ImageRef:
    """An image referenced by a story or guide."""

    source_path: Path
    placeholder_id: str


@dataclass
class StoryDocument:
    """Parsed episode or Planeswalker's Guide."""

    source_path: Path
    title: str
    set_name: str | None
    author: str | None
    story_date: dt.date | None
    body_xhtml: str
    images: list[ImageRef] = field(default_factory=list)


@dataclass
class StorySet:
    """A chronological MTG set containing one or more episodes."""

    index: int
    name: str
    source_path: Path
    episode_paths: list[Path]


@dataclass
class PlaneswalkersGuide:
    """A Planeswalker's Guide document."""

    index: int
    name: str
    source_path: Path


def _find_matching(text: str, start: int, open_ch: str, close_ch: str) -> int:
    """Return index of matching close_ch for open_ch at start, or -1."""
    assert text[start] == open_ch
    track_strings = open_ch != "["
    depth = 0
    in_str = False
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if track_strings and ch == '"':
            in_str = not in_str
            i += 1
            continue
        if not in_str:
            if ch == open_ch:
                depth += 1
            elif ch == close_ch:
                depth -= 1
                if depth == 0:
                    return i
        i += 1
    return -1


def _unescape_typst_string(s: str) -> str:
    return (
        s.replace(r"\"", '"')
        .replace(r"\\", "\\")
        .replace(r"\n", "\n")
        .replace(r"\t", "\t")
    )


def _parse_datetime(expr: str) -> dt.date | None:
    m_day = re.search(r"day\s*:\s*(\d+)", expr)
    m_month = re.search(r"month\s*:\s*(\d+)", expr)
    m_year = re.search(r"year\s*:\s*(\d+)", expr)
    if m_day and m_month and m_year:
        try:
            return dt.date(int(m_year.group(1)), int(m_month.group(1)), int(m_day.group(1)))
        except ValueError:
            return None
    return None


def _extract_header_and_body(text: str) -> tuple[dict[str, object], str]:
    """Strip #import / #show conf(...) / #let jump(...) header and return (meta, body)."""
    meta: dict[str, object] = {
        "title": None,
        "set_name": None,
        "author": None,
        "story_date": None,
    }

    # Find `#show: doc => conf(` or `#show: conf.with(`
    m_show = re.search(r"#show\s*:\s*(?:doc\s*=>\s*conf|conf\.with)\s*\(", text)
    body = text
    if m_show:
        open_paren = m_show.end() - 1
        close_paren = _find_matching(text, open_paren, "(", ")")
        if close_paren != -1:
            args_str = text[open_paren + 1 : close_paren]
            # First positional string is title
            m_title = re.match(r'\s*"((?:[^"\\]|\\.)*)"', args_str)
            if m_title:
                meta["title"] = _unescape_typst_string(m_title.group(1))
            m_set = re.search(r'set_name\s*:\s*"((?:[^"\\]|\\.)*)"', args_str)
            if m_set:
                meta["set_name"] = _unescape_typst_string(m_set.group(1))
            m_author = re.search(r'author\s*:\s*"((?:[^"\\]|\\.)*)"', args_str)
            if m_author:
                meta["author"] = _unescape_typst_string(m_author.group(1))
            m_date = re.search(r"(?:story_date|date)\s*:\s*datetime\(([^)]*)\)", args_str)
            if m_date:
                meta["story_date"] = _parse_datetime(m_date.group(1))
            body = text[close_paren + 1 :]

    # Remove any remaining #import lines at the top
    body = re.sub(r"^\s*#import[^\n]*\n?", "", body, flags=re.MULTILINE)

    # Remove `#let jump(...) = { ... }` helper definitions
    while True:
        m_let = re.search(r"#let\s+[a-zA-Z_][a-zA-Z0-9_]*\s*\([^)]*\)\s*=\s*\{", body)
        if not m_let:
            break
        brace_start = m_let.end() - 1
        brace_end = _find_matching(body, brace_start, "{", "}")
        if brace_end == -1:
            break
        body = body[: m_let.start()] + body[brace_end + 1 :]

    return meta, body


class _TypstConverter:
    """Converts a Typst story body into clean, valid XHTML."""

    def __init__(self, base_dir: Path, include_images: bool = True) -> None:
        self.base_dir = base_dir
        self.include_images = include_images
        self.images: list[ImageRef] = []
        self._img_counter = 0

    def _register_image(self, rel_path: str) -> str | None:
        if not self.include_images:
            return None
        resolved = (self.base_dir / rel_path).resolve()
        if not resolved.exists():
            return None
        self._img_counter += 1
        pid = f"__IMG_{self._img_counter}__"
        self.images.append(ImageRef(source_path=resolved, placeholder_id=pid))
        return pid

    def _parse_figure_call(self, args_str: str) -> str:
        m_img = re.search(r'image\(\s*"((?:[^"\\]|\\.)*)"', args_str)
        if not m_img:
            return ""
        rel_path = _unescape_typst_string(m_img.group(1))
        pid = self._register_image(rel_path)
        if pid is None:
            return ""

        caption_html = ""
        m_cap = re.search(r"caption\s*:\s*\[", args_str)
        if m_cap:
            cap_start = m_cap.end() - 1
            cap_end = _find_matching(args_str, cap_start, "[", "]")
            if cap_end != -1:
                cap_raw = args_str[cap_start + 1 : cap_end].strip()
                if cap_raw:
                    caption_html = f"<figcaption>{self.convert_inline(cap_raw)}</figcaption>"

        alt_text = html.escape(re.sub(r"<[^>]+>", "", caption_html)) if caption_html else ""
        return f'<figure class="story-figure"><img src="{pid}" alt="{alt_text}"/>{caption_html}</figure>'

    def _parse_grid_call(self, args_str: str) -> str:
        figs: list[str] = []
        pos = 0
        while True:
            m = re.search(r"figure\s*\(", args_str[pos:])
            if not m:
                break
            open_p = pos + m.end() - 1
            close_p = _find_matching(args_str, open_p, "(", ")")
            if close_p == -1:
                break
            fig_html = self._parse_figure_call(args_str[open_p + 1 : close_p])
            if fig_html:
                figs.append(fig_html)
            pos = close_p + 1
        if not figs:
            return ""
        return '<div class="image-grid">' + "".join(figs) + "</div>"

    def _parse_jump_call(self, args_str: str) -> str:
        # #jump("rev1", emph[>Start over.], "Revision 1")
        m_lbl = re.match(r'\s*"((?:[^"\\]|\\.)*)"\s*,', args_str)
        if not m_lbl:
            return ""
        label = _unescape_typst_string(m_lbl.group(1))
        rest = args_str[m_lbl.end() :].strip()
        # Extract trailing display string `"Revision 1"`
        m_tail = re.search(r',\s*"((?:[^"\\]|\\.)*)"\s*$', rest)
        if m_tail:
            middle = rest[: m_tail.start()].strip()
            go_text = _unescape_typst_string(m_tail.group(1))
        else:
            middle = rest
            go_text = label

        # middle may be `emph[...]` or `[...]` or `"..."`
        if middle.startswith("emph[") and middle.endswith("]"):
            link_inner = f"<em>{self.convert_inline(middle[5:-1])}</em>"
        elif middle.startswith("strong[") and middle.endswith("]"):
            link_inner = f"<strong>{self.convert_inline(middle[7:-1])}</strong>"
        elif middle.startswith("[") and middle.endswith("]"):
            link_inner = self.convert_inline(middle[1:-1])
        elif middle.startswith('"') and middle.endswith('"'):
            link_inner = html.escape(_unescape_typst_string(middle[1:-1]))
        else:
            link_inner = self.convert_inline(middle)

        safe_label = html.escape(label, quote=True)
        return (
            f'<a class="jump-link" href="#{safe_label}">{link_inner}</a> '
            f'<span class="jump-target">(go to {html.escape(go_text)})</span>'
        )

    def convert_inline(self, text: str) -> str:
        """Convert inline Typst markup to XHTML."""
        out: list[str] = []
        i = 0
        n = len(text)
        while i < n:
            ch = text[i]

            # Backslash escapes & explicit line breaks
            if ch == "\\":
                if i + 1 < n:
                    nxt = text[i + 1]
                    if nxt == "\n":
                        out.append("<br/>")
                        i += 2
                        continue
                    if nxt == " " and (i + 2 >= n or text[i + 2] == "\n"):
                        out.append("<br/>")
                        i += 3 if i + 2 < n else 2
                        continue
                    out.append(html.escape(nxt))
                    i += 2
                    continue
                else:
                    out.append("<br/>")
                    i += 1
                    continue

            # Non-breaking space `~`
            if ch == "~":
                out.append("&#160;")
                i += 1
                continue

            # Typst `#command`
            if ch == "#":
                m_cmd = re.match(r"#([a-zA-Z_][a-zA-Z0-9_]*)", text[i:])
                if m_cmd:
                    cmd = m_cmd.group(1)
                    after = i + len(m_cmd.group(0))

                    if cmd in ("emph", "strong", "strike", "sub", "super") and after < n and text[after] == "[":
                        end_b = _find_matching(text, after, "[", "]")
                        if end_b != -1:
                            inner = self.convert_inline(text[after + 1 : end_b])
                            tag = {
                                "emph": "em",
                                "strong": "strong",
                                "strike": "del",
                                "sub": "sub",
                                "super": "sup",
                            }[cmd]
                            out.append(f"<{tag}>{inner}</{tag}>")
                            i = end_b + 1
                            continue

                    if cmd == "linebreak" and after + 1 < n and text[after : after + 2] == "()":
                        out.append("<br/>")
                        i = after + 2
                        continue

                    if cmd == "link" and after < n and text[after] == "(":
                        end_p = _find_matching(text, after, "(", ")")
                        if end_p != -1:
                            url_raw = text[after + 1 : end_p].strip()
                            m_u = re.match(r'^"((?:[^"\\]|\\.)*)"$', url_raw)
                            url = _unescape_typst_string(m_u.group(1)) if m_u else url_raw
                            next_pos = end_p + 1
                            if next_pos < n and text[next_pos] == "[":
                                end_b = _find_matching(text, next_pos, "[", "]")
                                if end_b != -1:
                                    label_html = self.convert_inline(text[next_pos + 1 : end_b])
                                    out.append(f'<a href="{html.escape(url, quote=True)}">{label_html}</a>')
                                    i = end_b + 1
                                    continue
                            out.append(
                                f'<a href="{html.escape(url, quote=True)}">{html.escape(url)}</a>'
                            )
                            i = next_pos
                            continue

                    if cmd == "jump" and after < n and text[after] == "(":
                        end_p = _find_matching(text, after, "(", ")")
                        if end_p != -1:
                            out.append(self._parse_jump_call(text[after + 1 : end_p]))
                            i = end_p + 1
                            continue

                    if cmd == "v" and after < n and text[after] == "(":
                        end_p = _find_matching(text, after, "(", ")")
                        if end_p != -1:
                            out.append("<br/>")
                            i = end_p + 1
                            continue

                    if cmd == "line" and after < n and text[after] == "(":
                        end_p = _find_matching(text, after, "(", ")")
                        if end_p != -1:
                            out.append("<hr/>")
                            i = end_p + 1
                            continue

                    if cmd == "align" and after < n and text[after] == "(":
                        end_p = _find_matching(text, after, "(", ")")
                        if end_p != -1 and end_p + 1 < n and text[end_p + 1] == "[":
                            end_b = _find_matching(text, end_p + 1, "[", "]")
                            if end_b != -1:
                                align_val = text[after + 1 : end_p].strip()
                                inner = self.convert_inline(text[end_p + 2 : end_b])
                                out.append(f'<span class="align-{html.escape(align_val, quote=True)}">{inner}</span>')
                                i = end_b + 1
                                continue

                    if cmd == "figure" and after < n and text[after] == "(":
                        end_p = _find_matching(text, after, "(", ")")
                        if end_p != -1:
                            out.append(self._parse_figure_call(text[after + 1 : end_p]))
                            i = end_p + 1
                            continue

                    if cmd == "text" and after < n and text[after] == "(":
                        end_p = _find_matching(text, after, "(", ")")
                        if end_p != -1 and end_p + 1 < n and text[end_p + 1] == "[":
                            end_b = _find_matching(text, end_p + 1, "[", "]")
                            if end_b != -1:
                                out.append(self.convert_inline(text[end_p + 2 : end_b]))
                                i = end_b + 1
                                continue

            # Inline `*bold*` (Typst strong) — avoid matching bare `*` with spaces around it
            if ch == "*" and (i == 0 or not text[i - 1].isalnum()):
                if i + 1 < n and not text[i + 1].isspace():
                    end_s = self._find_inline_delim(text, i + 1, "*")
                    if end_s != -1:
                        inner = self.convert_inline(text[i + 1 : end_s])
                        out.append(f"<strong>{inner}</strong>")
                        i = end_s + 1
                        continue

            # Inline `_italic_` (Typst emph) — only at word boundary
            if ch == "_" and (i == 0 or not text[i - 1].isalnum()):
                if i + 1 < n and not text[i + 1].isspace():
                    end_e = self._find_inline_delim(text, i + 1, "_")
                    if end_e != -1 and (end_e + 1 >= n or not text[end_e + 1].isalnum()):
                        inner = self.convert_inline(text[i + 1 : end_e])
                        out.append(f"<em>{inner}</em>")
                        i = end_e + 1
                        continue

            out.append(html.escape(ch))
            i += 1

        return "".join(out)

    @staticmethod
    def _find_inline_delim(text: str, start: int, delim: str) -> int:
        i = start
        n = len(text)
        while i < n:
            ch = text[i]
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "\n":
                return -1
            if ch == delim and i > start and not text[i - 1].isspace():
                return i
            i += 1
        return -1

    def convert_blocks(self, text: str) -> str:
        """Convert block-level Typst body into XHTML."""
        blocks: list[str] = []
        i = 0
        n = len(text)
        active_align: str | None = None

        while i < n:
            # Skip blank lines
            if text[i] in " \t\r\n":
                i += 1
                continue

            # Check for block-level #commands at current position
            if text[i] == "#":
                m_cmd = re.match(r"#([a-zA-Z_][a-zA-Z0-9_]*)", text[i:])
                if m_cmd:
                    cmd = m_cmd.group(1)
                    after = i + len(m_cmd.group(0))

                    # #figure(...)
                    if cmd == "figure" and after < n and text[after] == "(":
                        end_p = _find_matching(text, after, "(", ")")
                        if end_p != -1:
                            fig = self._parse_figure_call(text[after + 1 : end_p])
                            if fig:
                                blocks.append(fig)
                            i = end_p + 1
                            continue

                    # #grid(...)
                    if cmd == "grid" and after < n and text[after] == "(":
                        end_p = _find_matching(text, after, "(", ")")
                        if end_p != -1:
                            grid_html = self._parse_grid_call(text[after + 1 : end_p])
                            if grid_html:
                                blocks.append(grid_html)
                            i = end_p + 1
                            continue

                    # #letter_block[...], #letter_block(border: true)[...]
                    if cmd == "letter_block":
                        border = False
                        pos = after
                        if pos < n and text[pos] == "(":
                            end_p = _find_matching(text, pos, "(", ")")
                            if end_p != -1:
                                border = "true" in text[pos + 1 : end_p].lower()
                                pos = end_p + 1
                        if pos < n and text[pos] == "[":
                            end_b = _find_matching(text, pos, "[", "]")
                            if end_b != -1:
                                inner = self.convert_blocks(text[pos + 1 : end_b])
                                cls = "letter-block letter-block-bordered" if border else "letter-block"
                                blocks.append(f'<blockquote class="{cls}">{inner}</blockquote>')
                                i = end_b + 1
                                continue

                    # #box(...)[...] and #block(...)[...]
                    if cmd in ("box", "block") and after < n and text[after] == "(":
                        end_p = _find_matching(text, after, "(", ")")
                        if end_p != -1 and end_p + 1 < n and text[end_p + 1] == "[":
                            end_b = _find_matching(text, end_p + 1, "[", "]")
                            if end_b != -1:
                                inner = self.convert_blocks(text[end_p + 2 : end_b])
                                blocks.append(f'<blockquote class="callout">{inner}</blockquote>')
                                i = end_b + 1
                                continue

                    # #align(center)[...]
                    if cmd == "align" and after < n and text[after] == "(":
                        end_p = _find_matching(text, after, "(", ")")
                        if end_p != -1 and end_p + 1 < n and text[end_p + 1] == "[":
                            end_b = _find_matching(text, end_p + 1, "[", "]")
                            if end_b != -1:
                                align_val = text[after + 1 : end_p].strip()
                                inner = self.convert_blocks(text[end_p + 2 : end_b])
                                blocks.append(
                                    f'<div class="align-{html.escape(align_val, quote=True)}">{inner}</div>'
                                )
                                i = end_b + 1
                                continue

                    # #set align(center)
                    if cmd == "set":
                        line_end = text.find("\n", i)
                        if line_end == -1:
                            line_end = n
                        line_str = text[i:line_end].strip()
                        m_sa = re.search(r"align\(\s*([a-zA-Z]+)\s*\)", line_str)
                        if m_sa:
                            active_align = m_sa.group(1)
                        i = line_end + 1
                        continue

                    # #line(...)
                    if cmd == "line" and after < n and text[after] == "(":
                        end_p = _find_matching(text, after, "(", ")")
                        if end_p != -1:
                            blocks.append('<hr class="scene-break"/>')
                            i = end_p + 1
                            continue

                    # #v(...)
                    if cmd == "v" and after < n and text[after] == "(":
                        end_p = _find_matching(text, after, "(", ")")
                        if end_p != -1:
                            blocks.append('<div class="vspace">&#160;</div>')
                            i = end_p + 1
                            continue

                    # #pagebreak()
                    if cmd == "pagebreak" and after < n and text[after] == "(":
                        end_p = _find_matching(text, after, "(", ")")
                        if end_p != -1:
                            blocks.append('<hr class="page-break"/>')
                            i = end_p + 1
                            continue

            # Headings: `= Title`, `== Subtitle <label>`
            m_head = re.match(r"(=+)\s+([^\n]+)", text[i:])
            if m_head:
                level = min(len(m_head.group(1)) + 1, 6)  # h2..h6 (h1 is episode title)
                raw_heading = m_head.group(2).strip()
                id_attr = ""
                m_lbl = re.search(r"\s*<([a-zA-Z0-9_-]+)>\s*$", raw_heading)
                if m_lbl:
                    id_attr = f' id="{html.escape(m_lbl.group(1), quote=True)}"'
                    raw_heading = raw_heading[: m_lbl.start()].strip()
                blocks.append(f"<h{level}{id_attr}>{self.convert_inline(raw_heading)}</h{level}>")
                i += len(m_head.group(0))
                continue

            # Bullet list `- item`
            if re.match(r"-\s+", text[i:]):
                items: list[str] = []
                while i < n and re.match(r"-\s+", text[i:]):
                    line_end = text.find("\n", i)
                    if line_end == -1:
                        line_end = n
                    item_txt = re.sub(r"^-\s+", "", text[i:line_end]).strip()
                    items.append(f"<li>{self.convert_inline(item_txt)}</li>")
                    i = line_end + 1
                blocks.append("<ul>" + "".join(items) + "</ul>")
                continue

            # Numbered list `+ item`
            if re.match(r"\+\s+", text[i:]):
                items = []
                while i < n and re.match(r"\+\s+", text[i:]):
                    line_end = text.find("\n", i)
                    if line_end == -1:
                        line_end = n
                    item_txt = re.sub(r"^\+\s+", "", text[i:line_end]).strip()
                    items.append(f"<li>{self.convert_inline(item_txt)}</li>")
                    i = line_end + 1
                blocks.append("<ol>" + "".join(items) + "</ol>")
                continue

            # Normal paragraph: consume lines until blank line or block-level command/heading/list
            para_lines: list[str] = []
            while i < n:
                line_end = text.find("\n", i)
                if line_end == -1:
                    line_end = n
                line = text[i:line_end]
                stripped = line.strip()
                if not stripped:
                    i = line_end + 1
                    break
                if para_lines and (
                    re.match(r"^=+\s+", stripped)
                    or re.match(r"^[-+]\s+", stripped)
                    or re.match(
                        r"^#(figure|grid|letter_block|box|block|align|set|line|v|pagebreak)\b",
                        stripped,
                    )
                ):
                    break
                para_lines.append(line)
                i = line_end + 1

            if para_lines:
                raw_para = "\n".join(para_lines).strip()
                # Join soft-wrapped lines with spaces unless explicit line break
                para_html = self.convert_inline(raw_para).replace("\n", " ")
                if active_align:
                    blocks.append(f'<p class="align-{html.escape(active_align, quote=True)}">{para_html}</p>')
                else:
                    blocks.append(f"<p>{para_html}</p>")

        return "\n".join(blocks)


def parse_story_file(typ_path: Path, *, include_images: bool = True) -> StoryDocument:
    """Parse a single episode or Planeswalker's Guide .typ file."""
    raw = typ_path.read_text(encoding="utf-8")
    meta, body = _extract_header_and_body(raw)
    converter = _TypstConverter(typ_path.parent, include_images=include_images)
    body_xhtml = converter.convert_blocks(body)

    title = meta["title"]
    if not isinstance(title, str) or not title:
        # Fallback to filename without leading numeric prefix
        title = re.sub(r"^\d+[_ -]+", "", typ_path.stem)

    set_name = meta["set_name"] if isinstance(meta["set_name"], str) else None
    author = meta["author"] if isinstance(meta["author"], str) else None
    story_date = meta["story_date"] if isinstance(meta["story_date"], dt.date) else None

    return StoryDocument(
        source_path=typ_path,
        title=title,
        set_name=set_name,
        author=author,
        story_date=story_date,
        body_xhtml=body_xhtml,
        images=converter.images,
    )


def discover_sets(upstream_dir: Path) -> list[StorySet]:
    """Discover all chronological MTG story sets in upstream/stories/."""
    stories_dir = upstream_dir / "stories"
    if not stories_dir.exists():
        return []

    sets: list[StorySet] = []
    for set_typ in sorted(stories_dir.glob("*.typ")):
        m_idx = re.match(r"^(\d+)_(.+)$", set_typ.stem)
        if not m_idx:
            continue
        index = int(m_idx.group(1))
        fallback_name = m_idx.group(2)
        text = set_typ.read_text(encoding="utf-8")

        m_name = re.search(r'conf\(\s*"((?:[^"\\]|\\.)*)"', text)
        name = _unescape_typst_string(m_name.group(1)) if m_name else fallback_name

        episodes: list[Path] = []
        for m_inc in re.finditer(r'#include\s+"((?:[^"\\]|\\.)*)"', text):
            rel = _unescape_typst_string(m_inc.group(1))
            ep_path = (stories_dir / rel).resolve()
            if ep_path.exists():
                episodes.append(ep_path)

        if episodes:
            sets.append(StorySet(index=index, name=name, source_path=set_typ, episode_paths=episodes))

    sets.sort(key=lambda s: s.index)
    return sets


def discover_guides(upstream_dir: Path) -> list[PlaneswalkersGuide]:
    """Discover all Planeswalker's Guides in upstream/planeswalkers_guides/."""
    guides_dir = upstream_dir / "planeswalkers_guides"
    if not guides_dir.exists():
        return []

    guides: list[PlaneswalkersGuide] = []
    for typ_path in sorted(guides_dir.rglob("*.typ")):
        m_idx = re.match(r"^(\d+)\s*[-_]\s*(.+)$", typ_path.stem)
        if m_idx:
            index = int(m_idx.group(1))
            name = m_idx.group(2).strip()
        else:
            index = len(guides) + 1
            name = typ_path.stem
        guides.append(PlaneswalkersGuide(index=index, name=name, source_path=typ_path))

    guides.sort(key=lambda g: g.index)
    return guides
