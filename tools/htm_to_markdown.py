#!/usr/bin/env python3
"""Render Verkhovna Rada source.htm files as Markdown.

source.htm stays the canonical text. text.md is a reading copy: the same
words, with headings, links, and amendment notes marked up.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from bs4 import BeautifulSoup, NavigableString, Tag

ROOT = Path(__file__).resolve().parents[1]
ACTS = ROOT / "acts"

STRUCT_RE = re.compile(
    r"^(КНИГА|Книга|РОЗДІЛ|Розділ|ПІДРОЗДІЛ|Підрозділ|ГЛАВА|Глава|Параграф|§)\b"
)
CLOSING_RE = re.compile(r"^(ПРИКІНЦЕВІ|ПЕРЕХІДНІ)\b")
ARTICLE_RE = re.compile(r"^(Стаття\s+\d+(?:\s*-\s*\d+)?\s*\.)\s*(.*)$", re.S)
SENTENCE_RE = re.compile(r"\.\s+\S")
LIST_RE = re.compile(r"^(\d+)\. ")
LEVEL = {
    "КНИГА": 2,
    "Книга": 2,
    "РОЗДІЛ": 3,
    "Розділ": 3,
    "ПІДРОЗДІЛ": 4,
    "Підрозділ": 4,
    "ГЛАВА": 4,
    "Глава": 4,
    "Параграф": 5,
    "§": 5,
}


@dataclass
class Seg:
    text: str = ""
    href: str | None = None
    italic: bool = False
    bold: bool = False
    br: bool = False


def span_styles(html: str) -> dict[str, dict[str, str]]:
    styles: dict[str, dict[str, str]] = {}
    for match in re.finditer(r"span\.(rvts\d+)\{([^}]+)\}", html):
        body = match.group(2)

        def prop(name: str, body: str = body) -> str:
            found = re.search(name + r":\s*([^;}]+)", body)
            return found.group(1).strip() if found else ""

        styles[match.group(1)] = {
            "weight": prop("font-weight"),
            "style": prop("font-style"),
            "size": prop("font-size"),
        }
    return styles


def is_bold(styles: dict[str, dict[str, str]], tag: Tag) -> bool:
    classes = tag.get("class") or []
    for name in classes:
        style = styles.get(name)
        if not style:
            continue
        size = style["size"].replace(" ", "")
        if style["weight"] == "bold" and size not in {"8pt", "0px", "0pt"}:
            return True
    return False


def is_italic(styles: dict[str, dict[str, str]], tag: Tag) -> bool:
    if tag.name in {"em", "i"}:
        return True
    for name in tag.get("class") or []:
        style = styles.get(name)
        if style and style["style"] == "italic":
            return True
    return False


def escape_text(text: str) -> str:
    text = text.replace("\\", "\\\\")
    text = text.replace("`", "\\`")
    text = text.replace("*", "\\*")
    text = text.replace("_", "\\_")
    text = text.replace("[", "\\[")
    text = text.replace("]", "\\]")
    return text


def escape_line(line: str) -> str:
    if line.startswith(">"):
        line = "\\" + line
    elif line.startswith(("#", "-", "+", "*")):
        line = "\\" + line
    elif LIST_RE.match(line):
        line = LIST_RE.sub(r"\1\\. ", line, count=1)
    elif line and set(line) <= set("*_-"):
        line = "\\" + line
    return line


def wrap(marker: str, value: str) -> str:
    if not value.strip():
        return value
    core = value.strip(" ")
    lead = len(value) - len(value.lstrip(" "))
    trail = len(value) - len(value.rstrip(" "))
    return (" " * lead) + marker + core + marker + (" " * trail)


def render_seg(seg: Seg) -> str:
    if seg.href:
        raw = seg.text.replace("\xa0", " ")
        lead = bool(raw[:1].isspace())
        trail = bool(raw[-1:].isspace()) if raw else False
        core = " ".join(raw.split())
        if not core:
            # Some anchors contain only a space. It is part of the sentence.
            return " " if lead or trail else ""
        label = (" " if lead else "") + escape_text(core) + (" " if trail else "")
        href = seg.href.replace(" ", "%20")
        return f"[{label}]({href})"
    return escape_text(seg.text)


def render_line(segs: list[Seg]) -> str:
    parts: list[str] = []
    plain_parts: list[str] = []
    index = 0
    while index < len(segs):
        if segs[index].italic:
            end = index
            while end < len(segs) and segs[end].italic:
                end += 1
            inner = "".join(render_seg(seg) for seg in segs[index:end])
            parts.append(wrap("*", inner))
            plain_parts.append(inner)
            index = end
            continue
        if segs[index].bold:
            end = index
            while end < len(segs) and segs[end].bold and not segs[end].italic:
                end += 1
            inner = "".join(render_seg(seg) for seg in segs[index:end])
            parts.append(wrap("**", inner))
            plain_parts.append(inner)
            index = end
            continue
        piece = render_seg(segs[index])
        parts.append(piece)
        plain_parts.append(piece)
        index += 1
    display = " ".join("".join(parts).split())
    plain = " ".join("".join(plain_parts).split())
    shielded = escape_line(plain)
    if shielded == plain:
        return display
    if shielded.startswith("\\") and shielded[1:] == plain:
        marker = re.match(r"^\*+", display)
        at = marker.end() if marker else 0
        return display[:at] + "\\" + display[at:]
    listed = LIST_RE.match(plain)
    if listed and shielded.startswith(listed.group(1) + "\\."):
        return re.sub(
            r"^(\*+)?(\d+)\.",
            lambda match: f"{match.group(1) or ''}{match.group(2)}\\.",
            display,
            count=1,
        )
    return display


def merge_links(segs: list[Seg]) -> list[Seg]:
    merged: list[Seg] = []
    for seg in segs:
        if (
            merged
            and seg.href
            and merged[-1].href == seg.href
            and merged[-1].italic == seg.italic
            and merged[-1].bold == seg.bold
        ):
            merged[-1].text += seg.text
            continue
        merged.append(seg)
    return merged


def inline_segments(node: Tag, styles: dict[str, dict[str, str]], inherited_italic: bool, inherited_bold: bool) -> list[Seg]:
    segs: list[Seg] = []
    for child in node.children:
        if isinstance(child, NavigableString):
            text = str(child).replace("\xa0", " ")
            if text.strip() == "":
                if text:
                    segs.append(Seg(text=" ", italic=inherited_italic, bold=inherited_bold))
                continue
            segs.append(Seg(text=text, italic=inherited_italic, bold=inherited_bold))
            continue
        if not isinstance(child, Tag):
            continue
        if child.name == "br":
            segs.append(Seg(br=True))
            continue
        if child.name == "img":
            continue
        italic = inherited_italic or is_italic(styles, child)
        bold = inherited_bold or is_bold(styles, child)
        if child.name == "a" and child.get("href"):
            label = child.get_text("", strip=False).replace("\xa0", " ")
            label = re.sub(r"\s+", " ", label)
            segs.append(Seg(text=label, href=child["href"], italic=italic, bold=bold))
            continue
        segs.extend(inline_segments(child, styles, italic, bold))
    return segs


def paragraph_lines(paragraph: Tag, styles: dict[str, dict[str, str]], keep_emphasis: bool) -> list[str]:
    segs = merge_links(inline_segments(paragraph, styles, False, False))
    if not keep_emphasis:
        for seg in segs:
            seg.italic = False
            seg.bold = False
    lines: list[str] = []
    current: list[Seg] = []
    for seg in segs:
        if seg.br:
            line = render_line(current)
            if line:
                lines.append(line)
            current = []
            continue
        current.append(seg)
    line = render_line(current)
    if line:
        lines.append(line)
    return lines


def anchors_of(paragraph: Tag) -> list[str]:
    found: list[str] = []
    for tag in paragraph.find_all("a"):
        name = tag.get("name") or tag.get("id")
        if name and name not in found:
            found.append(name)
    return found


def flat_text(lines: list[str]) -> str:
    return " ".join(lines).strip()


def classify(lines: list[str], paragraph: Tag, title: str) -> str:
    text = flat_text(lines)
    if text.casefold() == title.casefold():
        return "title"
    if STRUCT_RE.match(text):
        return "struct"
    if CLOSING_RE.match(text):
        return "closing"
    if text.startswith("Стаття"):
        return "article"
    if text.startswith("{") or paragraph.find_parent(["em", "i"]) is not None and text.startswith("{"):
        return "note"
    if text.startswith("{"):
        return "note"
    if paragraph.find_parent(["em", "i"]) is not None:
        return "emphasis"
    return "body"


def strip_label(rich: str, label: str) -> str:
    pos = 0
    index = 0
    while index < len(label) and pos < len(rich):
        if rich.startswith("**", pos):
            pos += 2
            continue
        if rich[pos] == label[index] or (rich[pos].isspace() and label[index].isspace()):
            pos += 1
            index += 1
            continue
        return rich
    if index != len(label):
        return rich
    if rich.startswith("**", pos):
        pos += 2
    return rich[pos:].lstrip()


def article_blocks(plain: str, paragraph: Tag, styles: dict[str, dict[str, str]]) -> list[str]:
    match = ARTICLE_RE.match(plain)
    if not match:
        return [f"###### {plain}"]
    remainder = match.group(2).strip()
    if not (SENTENCE_RE.search(remainder) or remainder.endswith(".")):
        return [f"###### {plain}"]
    rich = flat_text(paragraph_lines(paragraph, styles, keep_emphasis=True))
    body = strip_label(rich, match.group(1))
    return [f"###### {match.group(1)}", "", body]


def render_paragraph(paragraph: Tag, styles: dict[str, dict[str, str]], title: str) -> list[str]:
    plain_lines = paragraph_lines(paragraph, styles, keep_emphasis=False)
    plain = flat_text(plain_lines)
    if not plain:
        return []
    kind = classify(plain_lines, paragraph, title)
    anchors = [f'<a id="{name}"></a>' for name in anchors_of(paragraph)]

    if kind == "title":
        body = [f"# {plain}"]
    elif kind == "struct":
        token = STRUCT_RE.match(plain).group(1)
        body = [f"{'#' * LEVEL[token]} {plain}"]
    elif kind == "closing":
        body = [f"## {plain}"]
    elif kind == "article":
        body = article_blocks(plain, paragraph, styles)
    elif kind == "note":
        body = [f"> {line}" for line in plain_lines]
    elif kind == "emphasis":
        if len(plain_lines) == 1:
            body = [wrap("*", plain_lines[0])]
        else:
            body = [f"> {line}" for line in plain_lines]
    else:
        body = paragraph_lines(paragraph, styles, keep_emphasis=True)
    return anchors + body


def convert(html: str, meta: dict) -> str:
    styles = span_styles(html)
    soup = BeautifulSoup(html, "html.parser")
    blocks: list[str] = []
    for paragraph in soup.find_all("p"):
        rendered = render_paragraph(paragraph, styles, meta["title"])
        if rendered:
            blocks.append("\n".join(rendered))
    front = [
        "---",
        f"title: {json.dumps(meta['title'], ensure_ascii=False)}",
        f"nreg: {json.dumps(meta['nreg'], ensure_ascii=False)}",
        f"registration_number: {json.dumps(meta['registration_number'], ensure_ascii=False)}",
        f"edition_date: {meta['edition_date']}",
        "canonical: source.htm",
        "---",
        "",
    ]
    return "\n".join(front) + "\n\n".join(blocks) + "\n"


def normalized_html(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(["img", "style", "script"]):
        tag.decompose()
    root = soup.body or soup
    text = root.get_text("", strip=False).replace("\xa0", " ")
    return " ".join(text.split())


def normalized_markdown(markdown: str) -> str:
    text = re.sub(r"^---\n.*?\n---\n+", "", markdown, count=1, flags=re.S)
    text = re.sub(r"<a id=\"[^\"]+\"></a>", "", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    placeholders: list[str] = []

    def hold(match: re.Match[str]) -> str:
        placeholders.append(match.group(1))
        return f"\ue000{len(placeholders) - 1}\ue001"

    text = re.sub(r"\\([\\`*_[\]#.>+-]|\d)", hold, text)
    text = re.sub(r"^#{1,6} ", "", text, flags=re.M)
    text = re.sub(r"^> ", "", text, flags=re.M)
    text = text.replace("**", "").replace("*", "")

    def restore(match: re.Match[str]) -> str:
        return placeholders[int(match.group(1))]

    text = re.sub(r"\ue000(\d+)\ue001", restore, text)
    return " ".join(text.replace("\xa0", " ").split())


def main() -> int:
    failures = 0
    for meta_path in sorted(ACTS.glob("*/meta.json")):
        directory = meta_path.parent
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        html = (directory / "source.htm").read_text(encoding="utf-8")
        markdown = convert(html, meta)
        destination = directory / "text.md"
        destination.write_text(markdown, encoding="utf-8")
        meta["markdown_path"] = f"acts/{directory.name}/text.md"
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        left = normalized_html(html)
        right = normalized_markdown(markdown)
        if left != right:
            failures += 1
            print(f"MISMATCH {meta['nreg']} html={len(left)} md={len(right)}")
            for index, (a, b) in enumerate(zip(left, right)):
                if a != b:
                    print(" first diff", index, repr(left[max(0, index - 40):index + 40]), "||", repr(right[max(0, index - 40):index + 40]))
                    break
            else:
                longer = left if len(left) > len(right) else right
                print(" length tail", repr(longer[min(len(left), len(right)):min(len(left), len(right)) + 80]))
        else:
            articles = markdown.count("\n###### Стаття")
            print(f"ok {meta['nreg']} chars={len(right)} articles={articles}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
