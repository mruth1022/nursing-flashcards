#!/usr/bin/env python3
"""
Convert a Google Doc (table of prompt | answer rows) into a test in docs/decks/.

Usage:
  python3 tools/import_doc.py "https://docs.google.com/document/d/<ID>/edit"
  python3 tools/import_doc.py path/to/exported.html
  python3 tools/import_doc.py <source> --title "NS30A Final" --sections "IV Calcs,Cardiac,Pulmonary,Labs"

Rules:
  * Every <table> becomes cards. Column 1 = prompt, column 2 = answer.
    An optional column 3 is used as a label/tag for the card.
  * A real Heading paragraph between tables is the unit for the table below it when
    that table has its own heading rows (e.g. Heading 1 "Intrapartum" above a table
    whose rows include Heading 2 "Labor"). Rows before the first heading row then
    appear as "General" in that unit.
  * Sections: a row whose prompt cell is a heading (Heading 1-4) starts a new
    section that runs until the next heading row or the end of the table. When
    two heading levels are used, the higher one (e.g. Heading 1 "Unit 1") is a
    group and the lower one (Heading 2 "Heart Failure") is the section. A heading
    row with an empty answer is only a label; with an answer it is also a card.
    Rows before the first heading row use the table's default name: --sections
    (comma separated, one per table in document order), else the nearest heading
    above the table, else "Part N".
  * Each document is a "test" (deck) named after the doc title. Re-running the
    import for a doc replaces that test and keeps the others; --fresh drops everything else.
  * Each test is stored as docs/decks/<file>.json, listed in docs/decks/index.json (the app's
    entry point). Every import bumps the test's "rev".
  * A test edited in the app ("editedInApp": true) is not re-imported, because that would
    overwrite the in-app edits; --force replaces it anyway.
  * The import also stops if the checkout is behind GitHub (app edits are commits there); run
    `git pull` first.
  * The first row of a table is skipped when it looks like a header row
    ("Term | Definition", "Question | Answer", ...). Override with --keep-header
    or --skip-header.
  * --label-duplicates adds the section name to prompts that repeat in the test
    ("Panic Disorder (Anxiety Disorders)"), or the answer's pairing ("Interactions!
    (Antipsychotics + ?)") when the repeats share a section. Ids are unchanged, so
    progress is kept. The setting is remembered for that test on re-import.
  * Prompt cells that are only an image become image cards.
  * Bold / italic / underline / strikethrough / highlights / text colour /
    bullets / numbering / line breaks / images are kept. Google Docs expresses
    formatting as CSS classes, so the <style> block is parsed.
  * Images are written to docs/img/<hash>.<ext> and referenced relatively.

Stdlib only. Python 3.9+.
"""
from __future__ import annotations

import argparse
import base64
import subprocess
import hashlib
import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

VOID_TAGS = {"br", "img", "hr", "meta", "link", "input", "col", "wbr", "source"}
HEADING_TAGS = {"h1", "h2", "h3", "h4"}
HEADER_WORDS = {
    "term", "terms", "topic", "topics", "question", "questions", "prompt", "prompts",
    "concept", "concepts", "definition", "definitions", "answer", "answers", "notes",
    "note", "description", "details", "detail", "front", "back", "card", "title",
    "keyword", "keywords", "word", "meaning", "explanation", "info", "information",
    "label", "tag", "tags", "category", "section",
}
IMG_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/jpg": "jpg", "image/gif": "gif", "image/webp": "webp", "image/svg+xml": "svg"}


# --------------------------------------------------------------------------- DOM
class Node:
    __slots__ = ("tag", "attrs", "children", "parent", "text")

    def __init__(self, tag: str | None, attrs: dict | None = None, text: str | None = None):
        self.tag = tag  # None for text nodes
        self.attrs = attrs or {}
        self.children: list[Node] = []
        self.parent: Node | None = None
        self.text = text

    @property
    def is_text(self) -> bool:
        return self.tag is None

    def classes(self) -> set[str]:
        return set((self.attrs.get("class") or "").split())

    def iter(self):
        yield self
        for c in self.children:
            yield from c.iter()

    def plain_text(self) -> str:
        parts: list[str] = []
        for n in self.iter():
            if n.is_text:
                parts.append(n.text or "")
            elif n.tag in ("br", "p", "li", "div", "tr") and parts:
                parts.append(" ")
        return re.sub(r"\s+", " ", "".join(parts)).strip()

    def has(self, tag: str) -> bool:
        return any(n.tag == tag for n in self.iter())


class TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("root")
        self.cur = self.root
        self.style_text: list[str] = []
        self.title: str | None = None
        self._in_style = False
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "style":
            self._in_style = True
        if tag == "title":
            self._in_title = True
        node = Node(tag, {k: (v or "") for k, v in attrs})
        node.parent = self.cur
        self.cur.children.append(node)
        if tag not in VOID_TAGS:
            self.cur = node

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        node = Node(tag, {k: (v or "") for k, v in attrs})
        node.parent = self.cur
        self.cur.children.append(node)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "style":
            self._in_style = False
        if tag == "title":
            self._in_title = False
        if tag in VOID_TAGS:
            return
        n = self.cur
        while n is not None and n.tag != tag:
            n = n.parent
        if n is not None and n.parent is not None:
            self.cur = n.parent

    def handle_data(self, data):
        if self._in_style:
            self.style_text.append(data)
            return
        if self._in_title:
            self.title = (self.title or "") + data
        if not data:
            return
        self.cur.children.append(Node(None, text=data.replace("\xa0", " ")))


# ------------------------------------------------------------------ style classes
class StyleInfo:
    """Maps Google-Docs CSS class names to the formatting they carry."""

    def __init__(self, css: str):
        self.bold: set[str] = set()
        self.italic: set[str] = set()
        self.underline: set[str] = set()
        self.strike: set[str] = set()
        self.sup: set[str] = set()
        self.sub: set[str] = set()
        self.bg: dict[str, str] = {}
        self.color: dict[str, str] = {}
        for m in re.finditer(r"\.([A-Za-z0-9_-]+)\s*\{([^}]*)\}", css):
            cls, body = m.group(1), m.group(2).replace(" ", "").lower()
            if re.search(r"font-weight:(700|800|900|bold)", body):
                self.bold.add(cls)
            if "font-style:italic" in body:
                self.italic.add(cls)
            if re.search(r"text-decoration:[^;]*underline", body):
                self.underline.add(cls)
            if re.search(r"text-decoration:[^;]*line-through", body):
                self.strike.add(cls)
            if "vertical-align:super" in body:
                self.sup.add(cls)
            if "vertical-align:sub" in body:
                self.sub.add(cls)
            bg = re.search(r"background-color:(#[0-9a-f]{3,6}|rgb\([^)]*\))", body)
            if bg and bg.group(1) not in ("#fff", "#ffffff", "transparent"):
                self.bg[cls] = bg.group(1)
            col = re.search(r"(?<![-\w])color:(#[0-9a-f]{3,6}|rgb\([^)]*\))", body)
            if col and col.group(1) not in ("#000", "#000000"):
                self.color[cls] = col.group(1)


# ----------------------------------------------------------------------- renderer
class Renderer:
    """Renders a cell subtree into a small, sanitized HTML subset."""

    def __init__(self, styles: StyleInfo, warnings: list[str], img_dir: Path | None, img_prefix: str = "img/"):
        self.styles = styles
        self.warnings = warnings
        self.img_dir = img_dir
        self.img_prefix = img_prefix
        self.image_hashes: list[str] = []   # hashes of images rendered in the current cell
        self._img_cache: dict[str, str] = {}

    def render_cell(self, cell: Node) -> str:
        self.image_hashes = []
        out = self._render_children(cell)
        out = self._merge_lists(out)
        out = re.sub(r"<p>\s*</p>", "", out)
        out = re.sub(r"(<br>\s*)+</p>", "</p>", out)
        return out.strip()

    # -- helpers
    def _list_level(self, node: Node) -> int:
        for c in node.classes():
            m = re.search(r"lst-kix_[^ ]*-(\d+)$", c)
            if m:
                return int(m.group(1))
        return 0

    def _inline_wrap(self, node: Node, inner: str) -> str:
        if not inner.strip():
            return inner
        cls = node.classes()
        st = self.styles
        if cls & st.sup:
            inner = f"<sup>{inner}</sup>"
        elif cls & st.sub:
            inner = f"<sub>{inner}</sub>"
        if cls & st.underline:
            inner = f"<u>{inner}</u>"
        if cls & st.strike:
            inner = f"<s>{inner}</s>"
        if cls & st.italic:
            inner = f"<i>{inner}</i>"
        if cls & st.bold:
            inner = f"<b>{inner}</b>"
        bg = next((st.bg[c] for c in cls if c in st.bg), None)
        color = next((st.color[c] for c in cls if c in st.color), None)
        if bg:
            style = f"background-color:{bg}" + (f";color:{color}" if color else "")
            inner = f'<mark style="{style}">{inner}</mark>'
        elif color:
            inner = f'<span style="color:{color}">{inner}</span>'
        return inner

    def _render_children(self, node: Node) -> str:
        return "".join(self._render(c) for c in node.children)

    def _render(self, node: Node) -> str:
        if node.is_text:
            return html.escape(node.text or "", quote=False)
        t = node.tag
        if t == "img":
            return self._render_img(node)
        if t == "br":
            return "<br>"
        if t == "span":
            return self._inline_wrap(node, self._render_children(node))
        if t in ("b", "strong"):
            inner = self._render_children(node)
            return f"<b>{inner}</b>" if inner.strip() else inner
        if t in ("i", "em"):
            inner = self._render_children(node)
            return f"<i>{inner}</i>" if inner.strip() else inner
        if t in ("u", "s", "sup", "sub", "mark"):
            inner = self._render_children(node)
            return f"<{t}>{inner}</{t}>" if inner.strip() else inner
        if t == "a":
            href = _unwrap_google_redirect(node.attrs.get("href", ""))
            inner = self._render_children(node)
            if href.startswith(("http://", "https://")):
                return f'<a href="{html.escape(href, quote=True)}" target="_blank" rel="noopener">{inner}</a>'
            return inner
        if t in ("p", "div") or t in HEADING_TAGS or t in ("h5", "h6"):
            inner = self._render_children(node)
            if not inner.strip():
                return ""
            if t.startswith("h"):
                inner = f"<b>{inner}</b>"
            return f"<p>{inner}</p>"
        if t in ("ul", "ol"):
            level = self._list_level(node)
            start = node.attrs.get("start")
            start_attr = f' start="{html.escape(start, quote=True)}"' if t == "ol" and start else ""
            inner = self._render_children(node)
            if not inner.strip():
                return ""
            return f'<{t} class="l{level}"{start_attr}>{inner}</{t}><!--{t}{level}-->'
        if t == "li":
            return f"<li>{self._render_children(node)}</li>"
        if t == "table":
            rows = []
            for tr in (n for n in node.iter() if n.tag == "tr"):
                cells = "".join(f"<td>{self._render_children(td)}</td>" for td in tr.children if td.tag in ("td", "th"))
                rows.append(f"<tr>{cells}</tr>")
            return f'<table class="inner">{"".join(rows)}</table>'
        if t in ("script", "style", "head"):
            return ""
        return self._render_children(node)

    def _render_img(self, node: Node) -> str:
        src = node.attrs.get("src", "")
        if not src:
            return ""
        try:
            data, mime = self._image_bytes(src)
        except Exception as e:  # noqa: BLE001
            self.warnings.append(f"Dropped an image that could not be read ({e}).")
            return ""
        digest = hashlib.sha1(data).hexdigest()[:12]
        self.image_hashes.append(digest)
        ext = IMG_EXT.get(mime, "png")
        name = f"{digest}.{ext}"
        if self.img_dir is not None:
            self.img_dir.mkdir(parents=True, exist_ok=True)
            path = self.img_dir / name
            if not path.exists():
                path.write_bytes(data)
            return f'<img src="{self.img_prefix}{name}" alt="" loading="lazy">'
        return f'<img src="data:{mime};base64,{base64.b64encode(data).decode()}" alt="">'

    def _image_bytes(self, src: str) -> tuple[bytes, str]:
        if src in self._img_cache:
            return base64.b64decode(self._img_cache[src].split(",", 1)[1]), self._img_cache[src].split(";", 1)[0]
        if src.startswith("data:"):
            head, b64 = src.split(",", 1)
            mime = head[5:].split(";")[0] or "image/png"
            return base64.b64decode(b64), mime
        if src.startswith(("http://", "https://")):
            req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0 (flashcards-import)"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                mime = resp.headers.get_content_type()
                return resp.read(), mime
        raise ValueError(f"unsupported image source {src[:40]!r}")

    def _merge_lists(self, out: str) -> str:
        """Google Docs emits sibling <ul> per level; merge adjacent same-tag same-level lists."""
        prev = None
        while prev != out:
            prev = out
            out = re.sub(r'</(ul|ol)><!--\1(\d+)-->\s*<\1 class="l\2"(?: start="\d+")?>', "", out)
        return re.sub(r"<!--(?:ul|ol)\d+-->", "", out)


def _unwrap_google_redirect(href: str) -> str:
    if href.startswith("https://www.google.com/url?"):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
        if "q" in q:
            return q["q"][0]
    return href


# --------------------------------------------------------------------- extraction
def _is_heading_like(node: Node, styles: StyleInfo) -> bool:
    if node.tag in HEADING_TAGS:
        return True
    if node.tag == "p":
        cls = node.classes()
        if "title" in cls or "subtitle" in cls:
            return True
        text = node.plain_text()
        if not text or len(text) > 80:
            return False
        spans = [n for n in node.iter() if n.tag == "span" and n.plain_text()]
        if spans and all(s.classes() & styles.bold for s in spans):
            return True
        bolds = [n for n in node.iter() if n.tag in ("b", "strong")]
        if bolds and "".join(b.plain_text() for b in bolds).strip() == text:
            return True
    return False


def _looks_like_header_row(cells_text: list[str]) -> bool:
    if len(cells_text) < 2:
        return False
    short = all(len(t) <= 30 for t in cells_text[:2])
    words = set()
    for t in cells_text:
        words |= set(re.findall(r"[a-z]+", t.lower()))
    return short and bool(words & HEADER_WORDS)


def card_id(prompt_text: str) -> str:
    norm = re.sub(r"\s+", " ", prompt_text).strip().lower()
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:10]


def _first_line(answer_html: str, limit: int = 60) -> str:
    """Plain text of the first block of an answer, for naming image cards."""
    m = re.search(r"<(?:p|li|td)>(.*?)</(?:p|li|td)>", answer_html, re.S)
    frag = m.group(1) if m else answer_html
    frag = re.split(r"<br>", frag)[0]
    text = html.unescape(re.sub(r"<[^>]+>", "", frag)).strip()
    text = re.sub(r"\s+", " ", text)
    return (text[: limit - 1] + "…") if len(text) > limit else text


def extract(html_text: str, header_mode: str = "auto", img_dir: Path | None = None,
            section_names: list[str] | None = None, deck_key: str = "") -> tuple[dict, list[str]]:
    tb = TreeBuilder()
    tb.feed(html_text)
    tb.close()
    styles = StyleInfo("".join(tb.style_text))
    warnings: list[str] = []
    renderer = Renderer(styles, warnings, img_dir)
    section_names = section_names or []

    body = next((n for n in tb.root.iter() if n.tag == "body"), tb.root)

    sections: dict[str, dict] = {}
    order: list[str] = []
    current_heading: str | None = None
    current_heading_real = False   # True when it is a real Heading 1-4 paragraph, not a bold-line guess
    table_index = 0
    seen_ids: dict[str, int] = {}

    def section_cards(name: str, group: str | None = None) -> list[dict]:
        key = f"{group or ''}\x00{name}"
        if key not in sections:
            sections[key] = {"name": name, "group": group, "cards": []}
            order.append(key)
        return sections[key]["cards"]

    def heading_level(cell: Node) -> int | None:
        lv = [int(n.tag[1]) for n in cell.iter() if n.tag in HEADING_TAGS]
        return min(lv) if lv else None

    # Which heading levels are used inside prompt cells? Two or more => top level = group.
    used_levels: set[int] = set()
    for tr in (n for n in body.iter() if n.tag == "tr"):
        tds = [td for td in tr.children if td.tag in ("td", "th")]
        if tds:
            lv = heading_level(tds[0])
            if lv is not None and tds[0].plain_text():
                used_levels.add(lv)
    group_level = min(used_levels) if len(used_levels) >= 2 else None

    def walk(node: Node):
        nonlocal current_heading, current_heading_real, table_index
        for child in node.children:
            if child.is_text:
                continue
            if child.tag == "table":
                table_index += 1
                if table_index <= len(section_names) and section_names[table_index - 1].strip():
                    name = section_names[table_index - 1].strip()
                else:
                    name = current_heading or f"Part {table_index}"
                _consume_table(child, name, current_heading if current_heading_real else None)
                continue
            if _is_heading_like(child, styles):
                text = child.plain_text()
                if text:
                    current_heading = text
                    current_heading_real = child.tag in HEADING_TAGS
                continue
            walk(child)

    def _consume_table(table: Node, default_name: str, above_heading: str | None = None):
        rows = [tr for tr in table.iter() if tr.tag == "tr" and _owning_table(tr) is table]
        first = True
        wide_warned = False
        # A real heading paragraph above a table that has its own sub-heading rows is that table's unit.
        has_sub = any(
            (tds := [td for td in tr.children if td.tag in ("td", "th")]) and tds[0].plain_text() and heading_level(tds[0]) is not None
            for tr in rows
        )
        group: str | None = above_heading if has_sub else None
        cards = section_cards(default_name, group)
        for tr in rows:
            cells = [td for td in tr.children if td.tag in ("td", "th")]
            if not cells:
                continue
            texts = [c.plain_text() for c in cells]
            if first:
                first = False
                # A heading-styled row is a unit/section label (e.g. "Definitions", "Practice Questions"),
                # never a column-header row, even when its text contains a header word.
                skip = (header_mode == "skip") or (
                    header_mode == "auto" and heading_level(cells[0]) is None and _looks_like_header_row(texts))
                if skip:
                    continue
            if len(cells) < 2:
                if cards and (texts[0] or cells[0].has("img")):
                    cards[-1]["answerHtml"] += renderer.render_cell(cells[0])
                elif texts[0]:
                    warnings.append(f"Skipped a 1-column row: {texts[0][:60]!r}")
                continue
            if len(cells) > 3 and not wide_warned:
                warnings.append("Table has more than 3 columns; only the first three are used.")
                wide_warned = True

            prompt_text = texts[0]
            prompt_has_img = cells[0].has("img")
            answer_html = renderer.render_cell(cells[1])
            answer_imgs = list(renderer.image_hashes)

            if not prompt_text and not prompt_has_img:
                if cards and answer_html:
                    cards[-1]["answerHtml"] += answer_html
                    warnings.append(f"Row with empty prompt merged into previous card: {cards[-1]['prompt'][:50]!r}")
                continue

            prompt_html = renderer.render_cell(cells[0])
            prompt_imgs = list(renderer.image_hashes)

            lvl = heading_level(cells[0]) if prompt_text else None
            if lvl is not None:
                if group_level is not None and lvl == group_level:
                    group = prompt_text
                cards = section_cards(prompt_text, group)
                if not answer_html:
                    continue  # pure section label, not a card

            if not answer_html:
                warnings.append(f"Card has an empty answer: {prompt_text[:60]!r}")

            if prompt_text:
                cid = card_id(deck_key + "\n" + prompt_text)
                display = prompt_text
            else:
                title = _first_line(answer_html) or "image"
                cid = "i" + hashlib.sha1((deck_key + "|" + "|".join(prompt_imgs) + "|" + title).encode()).hexdigest()[:9]
                display = f"[Image] {title}"
            if cid in seen_ids:
                seen_ids[cid] += 1
                warnings.append(f"Duplicate prompt (kept both): {display[:60]!r}")
                cid = f"{cid}-{seen_ids[cid]}"
            else:
                seen_ids[cid] = 1

            card = {"id": cid, "prompt": display, "promptHtml": prompt_html, "answerHtml": answer_html}
            if not prompt_text:
                card["imagePrompt"] = True
            if len(cells) >= 3 and texts[2]:
                card["label"] = texts[2]
            if prompt_imgs or answer_imgs:
                card["images"] = len(prompt_imgs) + len(answer_imgs)
            cards.append(card)

    walk(body)

    total = sum(len(sections[n]["cards"]) for n in order)
    deck = {
        "title": (tb.title or "Flashcards").strip(),
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cardCount": total,
        "sections": [
            {k: v for k, v in sections[n].items() if not (k == "group" and v is None)}
            for n in order if sections[n]["cards"]
        ],
    }
    return deck, warnings


def _pairing_hint(answer_html: str) -> str | None:
    """'Antipsychotics + Nicotine ...' -> 'Antipsychotics + ?' (names the pairing, hides the answer)."""
    first = _first_line(answer_html, limit=200)
    if "+" not in first:
        return None
    left = first.split("+", 1)[0].strip(" :-–—")
    return f"{left} + ?" if left else None


def label_duplicate_prompts(deck: dict) -> int:
    """Append a qualifier to prompts that repeat within a deck so they can be told apart.

    The section name is used when it differs between the repeats; repeats inside one
    section use the answer's pairing ('X + ?') or else 'n of m'. Only the displayed
    prompt changes: card ids, and so study progress, stay the same. Returns the number
    of cards relabelled.
    """
    groups: dict[str, list[tuple[dict, dict]]] = {}
    for s in deck["sections"]:
        for c in s["cards"]:
            if not c.get("imagePrompt"):
                groups.setdefault(re.sub(r"\s+", " ", c["prompt"]).strip().lower(), []).append((s, c))
    changed = 0
    for items in groups.values():
        if len(items) < 2:
            continue
        per_section: dict[str, int] = {}
        for s, _ in items:
            per_section[s["name"]] = per_section.get(s["name"], 0) + 1
        for i, (s, c) in enumerate(items, 1):
            if per_section[s["name"]] == 1:
                tag = s["name"]
            else:
                tag = _pairing_hint(c["answerHtml"]) or f"{i} of {len(items)}"
            suffix = f" ({tag})"
            c["prompt"] += suffix
            ph = c.get("promptHtml") or ""
            esc = html.escape(suffix, quote=False)
            c["promptHtml"] = ph[: -len("</p>")] + esc + "</p>" if ph.endswith("</p>") else ph + esc
            changed += 1
    return changed


def _owning_table(node: Node) -> Node | None:
    p = node.parent
    while p is not None:
        if p.tag == "table":
            return p
        p = p.parent
    return None


# -------------------------------------------------------------------------- fetch
DOC_ID_RE = re.compile(r"/document/d/([A-Za-z0-9_-]{20,})")


def resolve_source(src: str) -> tuple[str, str | None]:
    """Returns (html_text, doc_id)."""
    m = DOC_ID_RE.search(src)
    if src.startswith("http") or m:
        if not m:
            raise SystemExit("Could not find a Google Doc id in that URL. Expected .../document/d/<ID>/...")
        doc_id = m.group(1)
        url = f"https://docs.google.com/document/d/{doc_id}/export?format=html"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (flashcards-import)"})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = resp.read()
                final = resp.geturl()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404):
                raise SystemExit(
                    f"Google returned HTTP {e.code}. The doc must be shared as 'Anyone with the link can view'.\n"
                    "Fallback: File > Download > Web page (.html, zipped), unzip, and pass the .html path instead."
                )
            raise
        if "accounts.google.com" in final or b"ServiceLogin" in data[:4000]:
            raise SystemExit(
                "Google redirected to a sign-in page. Share the doc as 'Anyone with the link can view' "
                "or export it manually as HTML."
            )
        return data.decode("utf-8", errors="replace"), doc_id
    p = Path(src).expanduser()
    if not p.exists():
        raise SystemExit(f"Source not found: {src}")
    if p.suffix.lower() == ".zip":
        import zipfile
        with zipfile.ZipFile(p) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".html")]
            if not names:
                raise SystemExit("Zip contains no .html file.")
            return z.read(names[0]).decode("utf-8", errors="replace"), None
    return p.read_text(encoding="utf-8", errors="replace"), None


def fetch_doc_title(doc_id: str) -> str | None:
    """The HTML export has no <title>; the mobile view does."""
    try:
        req = urllib.request.Request(f"https://docs.google.com/document/d/{doc_id}/mobilebasic",
                                     headers={"User-Agent": "Mozilla/5.0 (flashcards-import)"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            head = resp.read(200_000).decode("utf-8", errors="replace")
        m = re.search(r"<title>(.*?)</title>", head, re.S)
        return html.unescape(m.group(1)).strip() if m else None
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------- main
# -------------------------------------------------------------------------- storage
def commits_behind(path: Path) -> int | None:
    """How many commits the checkout holding `path` is behind its upstream (after a fetch), or None
    if that can't be told (not a git checkout, no upstream, offline)."""
    git = ["git", "-C", str(path)]
    try:
        if subprocess.run(git + ["rev-parse", "--abbrev-ref", "@{u}"], capture_output=True, text=True, timeout=10).returncode:
            return None
        subprocess.run(git + ["fetch", "--quiet"], capture_output=True, text=True, timeout=30)
        out = subprocess.run(git + ["rev-list", "--count", "HEAD..@{u}"], capture_output=True, text=True, timeout=10)
        return int(out.stdout.strip()) if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def deck_file_name(key: str) -> str:
    """docs/decks/<this> for a test key (a Google Doc id or an exported file name)."""
    return (re.sub(r"[^A-Za-z0-9_-]+", "-", key).strip("-") or "deck") + ".json"


def read_index(decks_dir: Path) -> dict:
    p = decks_dir / "index.json"
    try:
        idx = json.loads(p.read_text(encoding="utf-8"))
        idx.setdefault("decks", [])
        return idx
    except (OSError, json.JSONDecodeError):
        return {"decks": []}


def read_deck(decks_dir: Path, entry: dict) -> dict | None:
    try:
        return json.loads((decks_dir / entry["file"]).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, KeyError):
        return None


def write_deck(decks_dir: Path, index: dict, deck: dict) -> None:
    """Write one test's file and update (or append) its entry in index.json, keeping the order."""
    decks_dir.mkdir(parents=True, exist_ok=True)
    fname = deck_file_name(deck["key"])
    (decks_dir / fname).write_text(json.dumps(deck, ensure_ascii=False, indent=1), encoding="utf-8")
    entry = {"key": deck["key"], "title": deck["title"], "file": fname, "cardCount": deck["cardCount"],
             "rev": deck.get("rev", 1), "generatedAt": deck.get("generatedAt")}
    for i, e in enumerate(index["decks"]):
        if e["key"] == deck["key"]:
            index["decks"][i] = entry
            break
    else:
        index["decks"].append(entry)
    index["generatedAt"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    index["cardCount"] = sum(e["cardCount"] for e in index["decks"])
    (decks_dir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", help="Google Doc URL, or path to an exported .html / .zip")
    ap.add_argument("--decks-dir", default=str(Path(__file__).resolve().parent.parent / "docs" / "decks"),
                    help="Folder holding index.json and one file per test (default docs/decks)")
    ap.add_argument("--title", help="Override the deck title (defaults to the document title)")
    ap.add_argument("--sections", help="Comma-separated section names, one per table in document order")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--skip-header", action="store_true", help="Always skip the first row of each table")
    g.add_argument("--keep-header", action="store_true", help="Never skip the first row of each table")
    ap.add_argument("--fresh", action="store_true", help="Drop the other tests")
    ap.add_argument("--force", action="store_true", help="Re-import even if the test was edited in the app (loses those edits)")
    ap.add_argument("--dump-html", help="Also save the raw fetched HTML here (debugging)")
    lg = ap.add_mutually_exclusive_group()
    lg.add_argument("--label-duplicates", dest="label_dups", action="store_true", default=None,
                    help="Add the section (or the answer's 'X + ?' pairing) to repeated prompts. "
                         "Remembered for this test on later re-imports.")
    lg.add_argument("--no-label-duplicates", dest="label_dups", action="store_false",
                    help="Turn --label-duplicates off for this test")
    args = ap.parse_args(argv)

    html_text, doc_id = resolve_source(args.source)
    if args.dump_html:
        Path(args.dump_html).write_text(html_text, encoding="utf-8")

    decks_dir = Path(args.decks_dir)
    img_dir = decks_dir.parent / "img"
    mode = "skip" if args.skip_header else "keep" if args.keep_header else "auto"
    names = [s for s in args.sections.split(",")] if args.sections else None
    deck_key = doc_id or Path(args.source).name
    deck, warnings = extract(html_text, header_mode=mode, img_dir=img_dir, section_names=names, deck_key=deck_key)

    if args.title:
        deck["title"] = args.title
    elif doc_id and deck["title"] == "Flashcards":
        deck["title"] = fetch_doc_title(doc_id) or deck["title"]
    deck["title"] = re.sub(r"\s*[-–—:]\s*Flashcards$", "", deck["title"], flags=re.I) or deck["title"]
    deck["key"] = deck_key
    if doc_id:
        deck["sourceDocId"] = doc_id

    # edits made in the app are commits on GitHub; importing from an old checkout would miss them
    behind = commits_behind(decks_dir if decks_dir.exists() else decks_dir.parent)  # --force does not skip this
    if behind:
        print(f"Not imported: GitHub has {behind} newer commit(s) (probably edits made in the app). "
              "Run `git pull` first, then import again.", file=sys.stderr)
        return 4
    index = read_index(decks_dir)
    entry = next((e for e in index["decks"] if e["key"] == deck_key), None)
    previous = read_deck(decks_dir, entry) if entry else None
    if previous and previous.get("editedInApp") and not args.force:
        print(f"Not imported: '{previous.get('title')}' has been edited in the app, and re-importing the doc would "
              "overwrite those edits. Use --force to replace it anyway.", file=sys.stderr)
        return 3
    if args.fresh:
        edited = [e["title"] for e in index["decks"] if e["key"] != deck_key and (read_deck(decks_dir, e) or {}).get("editedInApp")]
        if edited and not args.force:
            print("Not imported: --fresh would delete tests edited in the app (" + ", ".join(edited) + "). "
                  "Use --force as well to delete them anyway.", file=sys.stderr)
            return 3
        index["decks"] = []
    label_dups = args.label_dups if args.label_dups is not None else bool(previous and previous.get("labelDuplicates"))
    if label_dups:
        deck["labelDuplicates"] = True
        n = label_duplicate_prompts(deck)
        warnings = [w for w in warnings if not w.startswith("Duplicate prompt")]
        if n:
            print(f"Labelled {n} repeated prompt(s) with their section or pairing.")
    deck["rev"] = int(previous.get("rev", 0)) + 1 if previous else 1
    write_deck(decks_dir, index, deck)
    if args.fresh:
        keep = {e["file"] for e in index["decks"]}
        for f in decks_dir.glob("*.json"):
            if f.name != "index.json" and f.name not in keep:
                f.unlink()

    n_img = sum(c.get("images", 0) for s in deck["sections"] for c in s["cards"])
    print(f"Test: {deck['title']}")
    for s in deck["sections"]:
        print(f"  {len(s['cards']):4d}  {(s['group'] + ' › ') if s.get('group') else ''}{s['name']}")
    print(f"Total cards: {deck['cardCount']}  ({n_img} images)  ->  {decks_dir / deck_file_name(deck_key)}  (rev {deck['rev']})")
    if len(index["decks"]) > 1:
        print("Tests: " + ", ".join(e["title"] for e in index["decks"]))
    if warnings:
        print(f"\n{len(warnings)} warning(s):")
        for w in warnings[:40]:
            print("  -", w)
        if len(warnings) > 40:
            print(f"  ... and {len(warnings) - 40} more")
    if deck["cardCount"] == 0:
        print("\nNo cards found. Is the content in a table with prompt | answer columns?", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
