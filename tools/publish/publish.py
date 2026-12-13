"""Release helper for the publish workflow: finds mods to publish, builds their ZIP and changelog,
uploads to mod.io and keeps the mod.io and Nexus Mods page texts in sync with the mod's README.md.
GitHub Releases and Nexus file uploads are handled by the workflow itself (gh CLI,
Nexus-Mods/upload-action); this script only tells it what to do.

Each mod folder may carry a publish.json with its targets, all IDs numeric:
    {"modio": {"game_id": 123, "mod_id": 4567},
     "nexus": {"game_id": 2820, "mod_id": 651, "file_id": 2280}}
A missing target is skipped. Without a mod.io mod_id the page is looked up by its name_id among
the token owner's mods and created if there is none. "modio-list" prints the mod.io IDs of the
token owner's mods, "page" writes a mod's page texts to files for a local check.

A push publishes a mod whose Version is above its highest release tag <ModID>-v<Version>. A mod
without such a tag yet is published when its Version rose against the commit before the push.
Only the standard library is used, so the workflow needs no install.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import posixpath
import re
import subprocess
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import NotRequired, TypedDict

REPO_ROOT = Path(__file__).resolve().parents[2]
MODINFO = "modinfo.json"
PUBLISH_FILE = "publish.json"
README_FILE = "README.md"
LOGO_FILE = "thumbnail.jpg"
# Branch the README links point to on GitHub; the workflow only publishes from it.
DEFAULT_BRANCH = "master"
# Account-wide requests. Game requests go to the game's own host, newer games reject this one.
MODIO_API = "https://api.mod.io/v1"
NEXUS_GRAPHQL = "https://api.nexusmods.com/v2/graphql"
NEXUS_API = "https://api.nexusmods.com/v3"
# Both APIs sit behind bot protection that rejects requests without a client name.
USER_AGENT = "anno-mod-publish/1.0"
BOM = "\ufeff"
VERSION_PATTERN = re.compile(r"\d+\.\d+\.\d+", re.ASCII)
# ModID ends up in tag and artifact names.
MOD_ID_PATTERN = re.compile(r"[A-Za-z0-9_.-]+", re.ASCII)
# Files that belong to the repo or the mod pages, not into the game's mods folder. README.md stays
# because modinfo.json points its Description at it, CHANGELOG.md stays for the players.
ZIP_EXCLUDES = {PUBLISH_FILE, "banner.jpg", "thumbnail.jpg"}
ZIP_EXCLUDED_DIRS = {"images"}
# Nexus allows 255 characters for a file version description.
NEXUS_DESCRIPTION_LIMIT = 255
# Limits of mod.io's Add Mod and Edit Mod and of the Nexus page summary.
MODIO_NAME_LIMIT = 50
MODIO_SUMMARY_LIMIT = 250
MODIO_LOGO_LIMIT = 8 * 1024 * 1024
MODIO_STATUS_DELETED = 3
NEXUS_SUMMARY_LIMIT = 350
CONTENT_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".zip": "application/zip"}
# Lines of the HTML and BBCode a dry run shows.
PREVIEW_LINES = 8
EXIT_OK = 0
EXIT_FAIL = 1


class publish_error(Exception):
    pass


class modio_target(TypedDict):
    game_id: int
    # Missing until the page exists; the workflow then finds or creates it.
    mod_id: NotRequired[int]


class nexus_target(TypedDict):
    game_id: int
    mod_id: int
    file_id: int


class publish_targets(TypedDict, total=False):
    modio: modio_target
    nexus: nexus_target


class mod_info(TypedDict):
    folder: str
    mod_id: str
    version: str
    tag: str
    zip: str
    title: str
    modio: modio_target | None
    nexus: nexus_target | None


class page_content(TypedDict):
    """Texts of a mod page: English ModName and Description from modinfo.json, README.md converted."""
    name: str
    summary: str
    html: str
    bbcode: str
    logo: Path | None


@dataclass
class md_inline:
    """Inline piece of Markdown: text, soft, break, code, bold, italic, link or image."""
    kind: str
    text: str = ""
    url: str = ""
    children: list[md_inline] = field(default_factory=list)


@dataclass
class md_block:
    """Block of Markdown: heading, paragraph, list, code, table, quote, rule or break.

    A list keeps one block list per item in items, a quote its content as items[0]. level is the
    heading level or the first number of an ordered list. A table's first row is its header.
    """
    kind: str
    text: str = ""
    level: int = 0
    ordered: bool = False
    items: list[list[md_block]] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=REPO_ROOT, check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout


def git_succeeds(*args: str) -> bool:
    return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True).returncode == 0


def read_json_text(text: str) -> dict:
    return json.loads(text.lstrip(BOM))


def mod_folders() -> list[Path]:
    """Mod folders that git tracks, so local and ignored folders never get published."""
    tracked = git("ls-files", "-z", "--", f"*/{MODINFO}").split("\0")
    return sorted(REPO_ROOT / Path(name).parent for name in tracked
                  if name and len(Path(name).parts) == 2)


def find_folder(name: str) -> Path:
    """The mod folder with this name; anything else, paths included, is an error."""
    for folder in mod_folders():
        if folder.name == name:
            return folder
    raise publish_error(f"no mod folder named {name!r}")


def version_at(commit: str, folder_name: str) -> str | None:
    """Version of a mod at a commit; None if the mod did not exist there.

    A commit that is not in the clone (force push, shallow clone) is an error, not a new mod.
    """
    if not git_succeeds("cat-file", "-e", f"{commit}^{{commit}}"):
        raise publish_error(f"commit {commit} is not in the clone; publish by hand with workflow_dispatch")
    path = f"{commit}:{folder_name}/{MODINFO}"
    if not git_succeeds("cat-file", "-e", path):
        return None
    return read_json_text(git("show", path)).get("Version")


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def tag_name(mod_id: str, version: str) -> str:
    return f"{mod_id}-v{version}"


def released_versions(mod_id: str) -> list[tuple[int, ...]]:
    """Versions with a release tag <ModID>-v<Version>. The old repo-wide tags like 1.0.3 do not count."""
    prefix = tag_name(mod_id, "")
    return [version_key(tag[len(prefix):]) for tag in git("tag", "--list").splitlines()
            if tag.startswith(prefix) and VERSION_PATTERN.fullmatch(tag[len(prefix):])]


def describe(folder: Path) -> mod_info:
    info = read_json_text((folder / MODINFO).read_text(encoding="utf-8-sig"))
    version = info["Version"]
    if not isinstance(version, str) or not VERSION_PATTERN.fullmatch(version):
        raise publish_error(f"{folder.name}: Version {version!r} is not MAJOR.MINOR.PATCH")
    mod_id = info["ModID"]
    if not isinstance(mod_id, str) or not MOD_ID_PATTERN.fullmatch(mod_id):
        raise publish_error(f"{folder.name}: ModID {mod_id!r} may only hold letters, digits, _ . -")
    targets_file = folder / PUBLISH_FILE
    targets: publish_targets = (read_json_text(targets_file.read_text(encoding="utf-8-sig"))
                                if targets_file.exists() else {})
    zip_stem = "".join(ch for ch in folder.name.split("] ", 1)[-1] if ch.isalnum())
    return {
        "folder": folder.name,
        "mod_id": mod_id,
        "version": version,
        "tag": tag_name(mod_id, version),
        "zip": f"{zip_stem}-{version}.zip",
        "title": f"{folder.name} {version}",
        "modio": targets.get("modio"),
        "nexus": targets.get("nexus"),
    }


def is_due(mod: mod_info, before: str | None) -> bool:
    """Whether a push publishes the mod.

    Release tags are the state: a version above the highest tag is due, so a bump whose run never
    ran is caught up by the next push. Before a mod's first tag only the diff against `before`
    counts, otherwise the first run would publish every mod again.
    """
    released = released_versions(mod["mod_id"])
    if released:
        return version_key(mod["version"]) > max(released)
    if before is None:
        return False
    previous = version_at(before, mod["folder"])
    return previous is None or version_key(mod["version"]) > version_key(previous)


def detect(before: str | None, only: str | None, everything: bool) -> list[mod_info]:
    """Mods to publish: the named one, or all, or those a push made due."""
    if only:
        return [describe(find_folder(only))]
    mods = [describe(folder) for folder in mod_folders()]
    if everything:
        return mods
    return [mod for mod in mods if is_due(mod, before)]


def tracked_files(folder: Path) -> list[Path]:
    """Files of the folder that git tracks, so local leftovers never end up in the ZIP."""
    relative = folder.relative_to(REPO_ROOT).as_posix()
    # Literal pathspecs: folder names like "[Cheat] Remove NPCs" would otherwise be glob patterns.
    output = git("--literal-pathspecs", "ls-files", "-z", "--", relative)
    return sorted(REPO_ROOT / name for name in output.split("\0") if name)


def build_zip(folder: Path, target: Path) -> None:
    """ZIP with the mod folder as its top level, as the game's mods folder expects it."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in tracked_files(folder):
            relative = path.relative_to(folder)
            if (not path.is_file() or relative.parts[0] in ZIP_EXCLUDED_DIRS
                    or (len(relative.parts) == 1 and path.name in ZIP_EXCLUDES)):
                continue
            archive.write(path, Path(folder.name) / relative)


def changelog(mod: mod_info) -> str:
    """The version's section of the mod's CHANGELOG.md, else a plain version line.

    Commit titles are no fallback: they mix repo housekeeping into what players read.
    """
    log_file = REPO_ROOT / mod["folder"] / "CHANGELOG.md"
    if log_file.exists():
        lines, inside = [], False
        for line in log_file.read_text(encoding="utf-8-sig").splitlines():
            if line.startswith("## "):
                inside = line[3:].strip().lstrip("v").split(" ")[0] == mod["version"]
                continue
            if inside:
                lines.append(line)
        text = "\n".join(lines).strip()
        if text:
            return text
    return f"Version {mod['version']}"


# Markdown as the mod READMEs use it. Anything else stays text, the conversion never fails.
MD_FENCE = re.compile(r" {0,3}(`{3,}|~{3,}).*")
MD_RULE = re.compile(r" {0,3}([-*_])(?: *\1){2,} *")
MD_HEADING = re.compile(r" {0,3}(#{1,6})(?: +(.*?))??(?: +#+)? *")
MD_LIST_ITEM = re.compile(r"( *)([-*+]|\d{1,9}[.)])(?: +(.*))?")
MD_BREAK = re.compile(r" *<br */?> *", re.IGNORECASE)
MD_PUNCTUATION = set("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
# The mod loader reads a modinfo.json text from a file in the mod folder when it says file::<name>.
MODINFO_FILE_PREFIX = "file::"
ENGLISH_HEADING = re.compile(r"(?:EN|English|Englisch)\b", re.IGNORECASE)


def leading_spaces(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def starts_block(line: str) -> bool:
    return bool(MD_FENCE.fullmatch(line) or MD_RULE.fullmatch(line) or MD_HEADING.fullmatch(line)
                or MD_LIST_ITEM.fullmatch(line) or MD_BREAK.fullmatch(line) or line.lstrip().startswith(">"))


def is_table_divider(line: str) -> bool:
    stripped = line.strip()
    return "-" in stripped and "|" in stripped and set(stripped) <= set("|:- ")


def table_cells(line: str) -> list[str]:
    """Cells of a table row; a pipe inside inline code or escaped as \\| is no separator."""
    text = line.strip()
    text = text[1:] if text.startswith("|") else text
    text = text[:-1] if text.endswith("|") and not text.endswith("\\|") else text
    cells, current, in_code, index = [], [], False, 0
    while index < len(text):
        char = text[index]
        if char == "\\" and text[index + 1:index + 2] == "|":
            current.append("|")
            index += 2
            continue
        if char == "`":
            in_code = not in_code
        if char == "|" and not in_code:
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
        index += 1
    cells.append("".join(current).strip())
    return cells


def parse_markdown(text: str) -> list[md_block]:
    return parse_blocks(text.replace("\t", "    ").splitlines())


def close_paragraph(blocks: list[md_block], paragraph: list[str]) -> None:
    """Move the collected paragraph lines into blocks as one paragraph."""
    if paragraph:
        blocks.append(md_block("paragraph", "\n".join(paragraph)))
        paragraph.clear()


def parse_blocks(lines: list[str]) -> list[md_block]:
    blocks: list[md_block] = []
    paragraph: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            close_paragraph(blocks, paragraph)
            index += 1
            continue
        fence = MD_FENCE.fullmatch(line)
        if fence:
            close_paragraph(blocks, paragraph)
            marker, body = fence.group(1), []
            index += 1
            while index < len(lines) and not lines[index].strip().startswith(marker):
                body.append(lines[index])
                index += 1
            blocks.append(md_block("code", "\n".join(body)))
            index += 1
            continue
        heading = MD_HEADING.fullmatch(line)
        if MD_RULE.fullmatch(line) or heading or MD_BREAK.fullmatch(line):
            close_paragraph(blocks, paragraph)
            if heading:
                blocks.append(md_block("heading", heading.group(2) or "", level=len(heading.group(1))))
            else:
                blocks.append(md_block("rule" if MD_RULE.fullmatch(line) else "break"))
            index += 1
            continue
        if line.lstrip().startswith(">"):
            close_paragraph(blocks, paragraph)
            quoted = []
            while index < len(lines) and lines[index].lstrip().startswith(">"):
                content = lines[index].lstrip()[1:]
                quoted.append(content[1:] if content.startswith(" ") else content)
                index += 1
            blocks.append(md_block("quote", items=[parse_blocks(quoted)]))
            continue
        if "|" in line and index + 1 < len(lines) and is_table_divider(lines[index + 1]):
            close_paragraph(blocks, paragraph)
            rows = [table_cells(line)]
            index += 2
            while index < len(lines) and lines[index].strip() and "|" in lines[index]:
                rows.append(table_cells(lines[index]))
                index += 1
            blocks.append(md_block("table", rows=rows))
            continue
        if MD_LIST_ITEM.fullmatch(line):
            close_paragraph(blocks, paragraph)
            block, index = parse_list(lines, index)
            blocks.append(block)
            continue
        paragraph.append(line.lstrip())
        index += 1
    close_paragraph(blocks, paragraph)
    return blocks


def parse_list(lines: list[str], index: int) -> tuple[md_block, int]:
    """One list from lines[index] on, with the index after it.

    An item takes every following line that is indented deeper than its marker, nested lists
    included, plus unindented lines that continue its text. A different marker type or indent
    starts a new list.
    """
    first = MD_LIST_ITEM.fullmatch(lines[index])
    indent, ordered = len(first.group(1)), first.group(2)[0].isdigit()
    block = md_block("list", ordered=ordered, level=int(first.group(2)[:-1]) if ordered else 0)
    while index < len(lines):
        item = MD_LIST_ITEM.fullmatch(lines[index])
        if not item or len(item.group(1)) != indent or item.group(2)[0].isdigit() != ordered:
            break
        content_indent = indent + len(item.group(2)) + 1
        item_lines = [item.group(3) or ""]
        index += 1
        while index < len(lines):
            line = lines[index]
            if not line.strip():
                following = index
                while following < len(lines) and not lines[following].strip():
                    following += 1
                if following < len(lines) and leading_spaces(lines[following]) > indent:
                    item_lines.extend([""] * (following - index))
                    index = following
                    continue
                next_item = MD_LIST_ITEM.fullmatch(lines[following]) if following < len(lines) else None
                if next_item and len(next_item.group(1)) == indent:
                    index = following
                break
            if leading_spaces(line) > indent:
                item_lines.append(line[min(content_indent, leading_spaces(line)):])
            elif not starts_block(line) and item_lines[-1].strip():
                item_lines.append(line)
            else:
                break
            index += 1
        block.items.append(parse_blocks(item_lines))
    return block, index


def find_closing(text: str, start: int, opener: str, closer: str) -> int:
    """Index of the closer that balances the opener at text[start], -1 if there is none."""
    depth, index = 0, start
    while index < len(text):
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == opener:
            depth += 1
        elif text[index] == closer:
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return -1


def parse_link(text: str, start: int) -> tuple[str, str, int] | None:
    """Label, URL and end index of a [label](url) at text[start], None if there is none."""
    label_end = find_closing(text, start, "[", "]")
    if label_end < 0 or text[label_end + 1:label_end + 2] != "(":
        return None
    url_end = find_closing(text, label_end + 1, "(", ")")
    if url_end < 0:
        return None
    # An optional title after the URL is dropped; <...> lets the URL itself hold spaces.
    target = text[label_end + 2:url_end].strip()
    target = target[1:target.find(">")] if target.startswith("<") and ">" in target else target.split(" ", 1)[0]
    return text[start + 1:label_end], target, url_end + 1


def find_emphasis_end(text: str, start: int, marker: str) -> int:
    """Index of the marker that closes emphasis opened before text[start], -1 if there is none."""
    index = text.find(marker, start + 1)
    while index > 0:
        after = text[index + len(marker):index + len(marker) + 1]
        closes = not text[index - 1].isspace() and after != marker[0]
        # Underscores inside words like snake_case are no emphasis.
        if closes and (marker[0] != "_" or not after.isalnum()):
            return index
        index = text.find(marker, index + 1)
    return -1


def append_text(nodes: list[md_inline], text: str) -> None:
    if nodes and nodes[-1].kind == "text":
        nodes[-1].text += text
    else:
        nodes.append(md_inline("text", text))


def parse_inline(text: str) -> list[md_inline]:
    nodes: list[md_inline] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\" and index + 1 < len(text) and (text[index + 1] in MD_PUNCTUATION or text[index + 1] == "\n"):
            if text[index + 1] == "\n":
                nodes.append(md_inline("break"))
            else:
                append_text(nodes, text[index + 1])
            index += 2
            continue
        if char == "\n":
            # Two trailing spaces make a hard line break, a plain newline is a soft one.
            hard = bool(nodes) and nodes[-1].kind == "text" and nodes[-1].text.endswith("  ")
            if nodes and nodes[-1].kind == "text":
                nodes[-1].text = nodes[-1].text.rstrip(" ")
            nodes.append(md_inline("break" if hard else "soft"))
            index += 1
            continue
        if char == "`":
            run = len(text[index:]) - len(text[index:].lstrip("`"))
            end = text.find("`" * run, index + run)
            if end >= 0:
                code = text[index + run:end]
                if len(code) > 2 and code.startswith(" ") and code.endswith(" "):
                    code = code[1:-1]
                nodes.append(md_inline("code", code))
                index = end + run
                continue
            append_text(nodes, "`" * run)
            index += run
            continue
        if char == "[" or (char == "!" and text[index + 1:index + 2] == "["):
            image = char == "!"
            link = parse_link(text, index + 1 if image else index)
            if link:
                label, url, index = link
                if image:
                    nodes.append(md_inline("image", label, url))
                else:
                    nodes.append(md_inline("link", url=url, children=parse_inline(label)))
                continue
        if char in "*_" and index + 1 < len(text):
            marker = char * 2 if text[index + 1] == char else char
            opens = index + len(marker) < len(text) and not text[index + len(marker)].isspace()
            if char == "_" and index > 0 and text[index - 1].isalnum():
                opens = False
            end = find_emphasis_end(text, index + len(marker) - 1, marker) if opens else -1
            if end > index + len(marker):
                inner = parse_inline(text[index + len(marker):end])
                nodes.append(md_inline("bold" if len(marker) == 2 else "italic", children=inner))
                index = end + len(marker)
                continue
            append_text(nodes, marker)
            index += len(marker)
            continue
        append_text(nodes, char)
        index += 1
    return nodes


@dataclass(frozen=True)
class link_resolver:
    """Points README-relative links at the repository on GitHub, images at their raw file."""
    repo: str | None
    folder: str

    def resolve(self, url: str, image: bool) -> str | None:
        """Absolute URL for a link, None for one that is malformed or unsafe to emit (javascript: and the like)."""
        try:
            parts = urllib.parse.urlsplit(url)
        except ValueError:
            # A malformed URL such as https://[bad must not stop the publish; the label stays as text.
            return None
        if parts.scheme:
            return url if parts.scheme.lower() in ("http", "https", "mailto") else None
        if parts.netloc or url.startswith("#") or not self.repo or not parts.path:
            return url
        # GitHub resolves a leading slash against the repository root, anything else against the folder.
        path = parts.path.lstrip("/") if parts.path.startswith("/") else posixpath.normpath(f"{self.folder}/{parts.path}")
        if path.startswith(".."):
            return url
        quoted = urllib.parse.quote(urllib.parse.unquote(path))
        base = (f"https://raw.githubusercontent.com/{self.repo}/{DEFAULT_BRANCH}" if image
                else f"https://github.com/{self.repo}/blob/{DEFAULT_BRANCH}")
        query = f"?{parts.query}" if parts.query else ""
        return f"{base}/{quoted}{query}" + (f"#{parts.fragment}" if parts.fragment else "")


def html_inline(nodes: list[md_inline], links: link_resolver) -> str:
    out = []
    for node in nodes:
        if node.kind == "text":
            out.append(html.escape(node.text))
        elif node.kind == "soft":
            out.append("\n")
        elif node.kind == "break":
            out.append("<br>\n")
        elif node.kind == "code":
            out.append(f"<code>{html.escape(node.text)}</code>")
        elif node.kind in ("bold", "italic"):
            tag = "strong" if node.kind == "bold" else "em"
            out.append(f"<{tag}>{html_inline(node.children, links)}</{tag}>")
        elif node.kind == "link":
            url = links.resolve(node.url, image=False)
            label = html_inline(node.children, links)
            out.append(f'<a href="{html.escape(url)}">{label}</a>' if url else label)
        elif node.kind == "image":
            url = links.resolve(node.url, image=True)
            out.append(f'<img src="{html.escape(url)}" alt="{html.escape(node.text)}">' if url
                       else html.escape(node.text))
    return "".join(out)


def html_blocks(blocks: list[md_block], links: link_resolver, tight: bool = False) -> str:
    """HTML of blocks; tight leaves a list item's first paragraph without <p>."""
    out = []
    for position, block in enumerate(blocks):
        if block.kind == "heading":
            out.append(f"<h{block.level}>{html_inline(parse_inline(block.text), links)}</h{block.level}>")
        elif block.kind == "paragraph":
            text = html_inline(parse_inline(block.text), links)
            out.append(text if tight and position == 0 else f"<p>{text}</p>")
        elif block.kind == "list":
            tag = "ol" if block.ordered else "ul"
            start = f' start="{block.level}"' if block.ordered and block.level != 1 else ""
            items = "\n".join(f"<li>{html_blocks(item, links, tight=True)}</li>" for item in block.items)
            out.append(f"<{tag}{start}>\n{items}\n</{tag}>")
        elif block.kind == "code":
            out.append(f"<pre><code>{html.escape(block.text)}</code></pre>")
        elif block.kind == "table":
            head = "".join(f"<th>{html_inline(parse_inline(cell), links)}</th>" for cell in block.rows[0])
            body = "\n".join("<tr>" + "".join(f"<td>{html_inline(parse_inline(cell), links)}</td>" for cell in row)
                             + "</tr>" for row in block.rows[1:])
            out.append(f"<table>\n<thead><tr>{head}</tr></thead>\n<tbody>\n{body}\n</tbody>\n</table>")
        elif block.kind == "quote":
            out.append(f"<blockquote>\n{html_blocks(block.items[0], links)}\n</blockquote>")
        elif block.kind == "rule":
            out.append("<hr>")
        elif block.kind == "break":
            out.append("<br>")
    return "\n".join(out)


def bbcode_url(url: str) -> str:
    # A bracket would end the [url=...] tag early.
    return url.replace("[", "%5B").replace("]", "%5D")


def bbcode_inline(nodes: list[md_inline], links: link_resolver) -> str:
    """BBCode of inline nodes. BBCode turns every newline into a line break, so soft breaks become spaces."""
    out = []
    for node in nodes:
        if node.kind in ("text", "code"):
            out.append(node.text)
        elif node.kind == "soft":
            out.append(" ")
        elif node.kind == "break":
            out.append("\n")
        elif node.kind in ("bold", "italic"):
            tag = "b" if node.kind == "bold" else "i"
            out.append(f"[{tag}]{bbcode_inline(node.children, links)}[/{tag}]")
        elif node.kind == "link":
            url = links.resolve(node.url, image=False)
            label = bbcode_inline(node.children, links)
            out.append(f"[url={bbcode_url(url)}]{label}[/url]" if url else label)
        elif node.kind == "image":
            url = links.resolve(node.url, image=True)
            out.append(f"[img]{bbcode_url(url)}[/img]" if url else node.text)
    return "".join(out)


def bbcode_blocks(blocks: list[md_block], links: link_resolver, separator: str = "\n\n") -> str:
    """BBCode of blocks; on the page an empty line separates them, inside a list item a newline."""
    # Nexus sizes run from 1 to 6; headings below level 3 are just bold.
    sizes = {1: 6, 2: 5, 3: 4}
    out = []
    for block in blocks:
        if block.kind == "heading":
            text = f"[b]{bbcode_inline(parse_inline(block.text), links)}[/b]"
            out.append(f"[size={sizes[block.level]}]{text}[/size]" if block.level in sizes else text)
        elif block.kind == "paragraph":
            out.append(bbcode_inline(parse_inline(block.text), links))
        elif block.kind == "list":
            items = [bbcode_blocks(item, links, "\n") for item in block.items]
            if block.ordered:
                # Plain numbers keep a list that continues after a code block counting from its own start.
                out.append("\n".join(f"{block.level + number}. {item}" for number, item in enumerate(items)))
            else:
                out.append("[list]\n" + "\n".join(f"[*]{item}" for item in items) + "\n[/list]")
        elif block.kind == "code":
            out.append(f"[code]{block.text}[/code]")
        elif block.kind == "table":
            rows = [" | ".join(bbcode_inline(parse_inline(cell), links) for cell in row) for row in block.rows]
            out.append("\n".join([f"[b]{rows[0]}[/b]", *rows[1:]]))
        elif block.kind == "quote":
            out.append(f"[quote]{bbcode_blocks(block.items[0], links)}[/quote]")
        elif block.kind == "rule":
            out.append("[line]")
        elif block.kind == "break":
            out.append("")
    return separator.join(out)


def github_repo() -> str | None:
    """owner/name of the repository from GITHUB_REPOSITORY or, locally, from the origin remote."""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if re.fullmatch(r"[\w.-]+/[\w.-]+", repo, re.ASCII):
        return repo
    try:
        remote = git("remote", "get-url", "origin").strip()
    except (subprocess.CalledProcessError, OSError):
        return None
    match = re.search(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$", remote, re.ASCII)
    return match.group(1) if match else None


def english_text(info: dict, key: str, folder: str) -> str:
    """The English entry of a modinfo.json text, whitespace collapsed."""
    value = info.get(key)
    text = value.get("English") if isinstance(value, dict) else value
    if not isinstance(text, str) or not text.strip():
        raise publish_error(f"{folder}: modinfo.json has no English {key}")
    return " ".join(text.split())


def plain_text(nodes: list[md_inline]) -> str:
    """Inline Markdown without its markup; images drop out, links keep their label."""
    out = []
    for node in nodes:
        if node.kind in ("text", "code"):
            out.append(node.text)
        elif node.kind in ("soft", "break"):
            out.append(" ")
        elif node.kind in ("bold", "italic", "link"):
            out.append(plain_text(node.children))
    return "".join(out)


def file_summary(folder: Path, name: str) -> str:
    """First paragraph of the English part of a Markdown file in the mod folder, as plain text.

    The English part starts at a heading that begins with EN, English or Englisch and ends at the
    next heading of the same or a higher level. Without such a heading the whole file counts.
    """
    path = (folder / name).resolve()
    if not path.is_relative_to(folder.resolve()) or not path.is_file():
        raise publish_error(f"{folder.name}: Description points at {name!r}, which is no file in the mod folder")
    blocks = parse_markdown(path.read_text(encoding="utf-8-sig"))
    start = next((index for index, block in enumerate(blocks)
                  if block.kind == "heading" and ENGLISH_HEADING.match(block.text)), None)
    section = blocks if start is None else blocks[start + 1:]
    for block in section:
        if start is not None and block.kind == "heading" and block.level <= blocks[start].level:
            break
        if block.kind == "paragraph":
            text = " ".join(plain_text(parse_inline(block.text)).split())
            if text:
                return text
    raise publish_error(f"{folder.name}: {name} has no English paragraph for the summary")


def shorten(text: str, limit: int) -> str:
    """Text cut at a word boundary to fit the limit, with ... where it was cut."""
    if len(text) <= limit:
        return text
    cut = text[:limit - 3]
    cut = cut.rsplit(" ", 1)[0] if " " in cut else cut
    return cut.rstrip(" ,;:.-") + "..."


def mod_page(mod: mod_info) -> page_content:
    folder = REPO_ROOT / mod["folder"]
    info = read_json_text((folder / MODINFO).read_text(encoding="utf-8-sig"))
    readme_file = folder / README_FILE
    blocks = parse_markdown(readme_file.read_text(encoding="utf-8-sig")) if readme_file.exists() else []
    links = link_resolver(github_repo(), mod["folder"])
    logo = folder / LOGO_FILE
    summary = english_text(info, "Description", mod["folder"])
    if summary.startswith(MODINFO_FILE_PREFIX):
        summary = file_summary(folder, summary[len(MODINFO_FILE_PREFIX):])
    return {
        "name": english_text(info, "ModName", mod["folder"]),
        "summary": summary,
        "html": html_blocks(blocks, links),
        "bbcode": bbcode_blocks(blocks, links),
        "logo": logo if logo.is_file() else None,
    }


def logo_problem(page: page_content) -> str | None:
    """Why the logo cannot go to mod.io, None if it can."""
    logo = page["logo"]
    if logo is None:
        return f"{LOGO_FILE} is missing"
    if logo.stat().st_size > MODIO_LOGO_LIMIT:
        return f"{logo.name} is larger than {MODIO_LOGO_LIMIT // (1024 * 1024)} MB"
    return None


def preview(label: str, text: str) -> list[str]:
    lines = text.splitlines()
    shown = [f"    {line}" for line in lines[:PREVIEW_LINES]]
    more = [f"    ... {len(lines) - PREVIEW_LINES} more lines"] if len(lines) > PREVIEW_LINES else []
    return [f"  {label}: {len(text)} characters", *shown, *more]


def warn(message: str) -> None:
    # The ::warning:: prefix makes GitHub Actions show the line as an annotation on the run.
    print(f"::warning::{message}")


def add_job_summary(text: str) -> None:
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"{text}\n\n")


def modio_token() -> str:
    token = os.environ.get("MODIO_TOKEN")
    if not token:
        raise publish_error("MODIO_TOKEN is not set")
    return token


def modio_game_api(game_id: int) -> str:
    return f"https://g-{game_id}.modapi.io/v1"


def modio_request(method: str, path: str, token: str, body: bytes | None = None,
                  content_type: str | None = None, api: str = MODIO_API) -> dict:
    request = urllib.request.Request(f"{api}{path}", data=body, method=method)
    # Unredirected: urllib would otherwise send the token on to wherever a redirect points.
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    request.add_header("Accept", "application/json")
    request.add_header("User-Agent", USER_AGENT)
    if content_type:
        request.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise publish_error(f"mod.io {method} {path}: HTTP {error.code} {error.read().decode('utf-8', 'replace')[:500]}") from error


def modio_my_mods(token: str) -> list[dict]:
    mods, offset = [], 0
    while True:
        page = modio_request("GET", f"/me/mods?_limit=100&_offset={offset}", token)
        mods.extend(page["data"])
        offset += page["result_count"]
        if page["result_count"] == 0 or offset >= page["result_total"]:
            return mods


def multipart(fields: list[tuple[str, str]], files: list[tuple[str, Path]]) -> tuple[bytes, str]:
    """multipart/form-data body and its Content-Type for text fields and files."""
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in fields:
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8"))
    for name, path in files:
        content_type = CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream")
        filename = path.name.replace('"', "%22")
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                     f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
        parts.append(path.read_bytes())
        parts.append(b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def modio_name_id(name: str) -> str:
    """URL path mod.io derives from a mod name: lowercase letters, digits and dashes."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    name_id = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:MODIO_NAME_LIMIT].rstrip("-")
    if not name_id:
        raise publish_error(f"mod name {name!r} gives no mod.io name_id")
    return name_id


def modio_page_fields(page: page_content) -> list[tuple[str, str]]:
    return [("name", shorten(page["name"], MODIO_NAME_LIMIT)),
            ("summary", shorten(page["summary"], MODIO_SUMMARY_LIMIT)),
            ("description", page["html"])]


def modio_page_preview(page: page_content, game_id: int, mod_id: int | None) -> list[str]:
    if mod_id is None:
        name_id = modio_name_id(page["name"])
        lines = [f"mod.io: would look for an own mod of game {game_id} with name_id {name_id} and create it "
                 f"with POST /games/{game_id}/mods if there is none"]
    else:
        lines = [f"mod.io: would edit the page with POST /games/{game_id}/mods/{mod_id}"]
    for name, value in modio_page_fields(page):
        lines.extend(preview(name, value))
    problem = logo_problem(page)
    lines.append(f"  logo: skipped, {problem}" if problem else
                 f"  logo: {page['logo'].name}, {page['logo'].stat().st_size} bytes")
    return lines


def modio_find_or_create(page: page_content, game_id: int, token: str, api: str) -> tuple[int, bool]:
    """ID of the token owner's mod.io mod with the page's name_id, created if there is none.

    Looking up first keeps a run that created the page but failed later from creating it twice.
    """
    name_id = modio_name_id(page["name"])
    # /me/mods also lists deleted mods and mods of others the token owner is only a team member of.
    owner_id = modio_request("GET", "/me", token)["id"]
    for entry in modio_my_mods(token):
        if (entry["game_id"] == game_id and entry["name_id"] == name_id and entry.get("status") != MODIO_STATUS_DELETED
                and (entry.get("submitted_by") or {}).get("id") == owner_id):
            return int(entry["id"]), False
    problem = logo_problem(page)
    if problem:
        raise publish_error(f"mod.io needs a logo to create a page, {problem}")
    body, content_type = multipart([*modio_page_fields(page), ("name_id", name_id)], [("logo", page["logo"])])
    result = modio_request("POST", f"/games/{game_id}/mods", token, body, content_type, api=api)
    return int(result["id"]), True


def modio_update_page(page: page_content, game_id: int, mod_id: int, token: str, api: str) -> list[str]:
    """Name, summary and description, then the logo, which Edit Mod does not take.

    The page already exists, so a failure here is only a warning and the file upload still runs.
    """
    mod_path = f"/games/{game_id}/mods/{mod_id}"
    lines = []
    try:
        # mod.io answers 415 to Edit Mod unless the body is multipart, even without a file.
        body, content_type = multipart(modio_page_fields(page), [])
        modio_request("POST", mod_path, token, body, content_type, api=api)
        lines.append("mod.io: page name, summary and description updated")
    except (publish_error, OSError, ValueError, KeyError) as error:
        warn(f"mod.io page text not updated: {error}")
    try:
        problem = logo_problem(page)
        if problem:
            warn(f"mod.io logo not updated, {problem}")
            return lines
        body, content_type = multipart([], [("logo", page["logo"])])
        modio_request("POST", f"{mod_path}/media", token, body, content_type, api=api)
        lines.append("mod.io: logo updated")
    except (publish_error, OSError, ValueError, KeyError) as error:
        warn(f"mod.io logo not updated: {error}")
    return lines


def modio_upload_file(mod: mod_info, game_id: int, mod_id: int, zip_path: Path, notes: str, token: str,
                      dry_run: bool) -> str:
    api = modio_game_api(game_id)
    files_path = f"/games/{game_id}/mods/{mod_id}/files"
    existing = modio_request("GET", f"{files_path}?version={urllib.parse.quote(mod['version'])}", token,
                             api=api)
    if existing["result_count"] > 0:
        return f"mod.io: version {mod['version']} already there, skipped"
    if dry_run:
        return f"mod.io: would upload {zip_path.name} to {files_path}"
    body, content_type = multipart([("version", mod["version"]), ("changelog", notes), ("active", "true")],
                                   [("filedata", zip_path)])
    result = modio_request("POST", files_path, token, body, content_type, api=api)
    return f"mod.io: uploaded file {result['id']} version {result.get('version')}"


def modio_upload(mod: mod_info, zip_path: Path, notes: str, dry_run: bool) -> str:
    """Bring the mod.io page up to date, creating it if publish.json has no mod_id, then upload the ZIP."""
    target = mod["modio"]
    if not target:
        return "mod.io: no target in publish.json, skipped"
    # int() keeps anything but a number out of the request path.
    game_id = int(target["game_id"])
    mod_id = int(target["mod_id"]) if "mod_id" in target else None
    page = mod_page(mod)
    if dry_run:
        lines = modio_page_preview(page, game_id, mod_id)
        if mod_id is None:
            return "\n".join([*lines, f"mod.io: would upload {zip_path.name} to that page"])
        return "\n".join([*lines, modio_upload_file(mod, game_id, mod_id, zip_path, notes, modio_token(), True)])
    token = modio_token()
    api = modio_game_api(game_id)
    lines = []
    if mod_id is None:
        mod_id, created = modio_find_or_create(page, game_id, token, api)
        how = "created" if created else "found by its name_id"
        lines.append(f"mod.io: page {mod_id} {how}")
        add_job_summary(f"**{mod['title']}**: mod.io page {mod_id} {how}. Add `\"mod_id\": {mod_id}` to the "
                        f"`modio` entry of `{mod['folder']}/{PUBLISH_FILE}`.")
        # Add Mod already sent every page field and the logo.
        if not created:
            lines.extend(modio_update_page(page, game_id, mod_id, token, api))
    else:
        lines.extend(modio_update_page(page, game_id, mod_id, token, api))
    lines.append(modio_upload_file(mod, game_id, mod_id, zip_path, notes, token, False))
    return "\n".join(lines)


def nexus_graphql(query: str, variables: dict) -> dict:
    body = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    request = urllib.request.Request(NEXUS_GRAPHQL, data=body, method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if payload.get("errors"):
        raise publish_error(f"Nexus Mods: {payload['errors'][0].get('message', 'query failed')}")
    return payload["data"]


def nexus_has_version(mod: mod_info, target: nexus_target) -> bool:
    query = "query($mod: ID!, $game: ID!) { modFiles(modId: $mod, gameId: $game) { version } }"
    data = nexus_graphql(query, {"mod": target["mod_id"], "game": target["game_id"]})
    return any(file["version"] == mod["version"] for file in data["modFiles"])


def nexus_mod_uid(target: nexus_target) -> str:
    """Site-wide mod ID the v3 API expects; publish.json holds the ID within the game.

    Nexus documents it in its GraphQL schema as game_id << 32 | mod_id.
    """
    return str((int(target["game_id"]) << 32) | int(target["mod_id"]))


def nexus_update_page(mod: mod_info, dry_run: bool) -> str:
    target = mod["nexus"]
    if not target:
        return "Nexus Mods page: no target in publish.json, skipped"
    page = mod_page(mod)
    fields = {"summary": shorten(page["summary"], NEXUS_SUMMARY_LIMIT), "description": page["bbcode"]}
    if dry_run:
        lines = [f"Nexus Mods: would update the page of mod {target['mod_id']} in game {target['game_id']} "
                 "with PATCH /v3/mods/<uid>"]
        for name, value in fields.items():
            lines.extend(preview(name, value))
        return "\n".join(lines)
    api_key = os.environ.get("NEXUSMODS_API_KEY")
    if not api_key:
        raise publish_error("NEXUSMODS_API_KEY is not set")
    uid = nexus_mod_uid(target)
    request = urllib.request.Request(f"{NEXUS_API}/mods/{uid}", data=json.dumps(fields).encode("utf-8"),
                                     method="PATCH")
    # Unredirected for the same reason as the mod.io token.
    request.add_unredirected_header("apikey", api_key)
    request.add_header("Content-Type", "application/json")
    request.add_header("Accept", "application/json")
    request.add_header("User-Agent", USER_AGENT)
    try:
        with urllib.request.urlopen(request, timeout=60):
            pass
    except urllib.error.HTTPError as error:
        raise publish_error(f"Nexus Mods PATCH /mods/{uid}: HTTP {error.code} {error.read().decode('utf-8', 'replace')[:500]}") from error
    return "Nexus Mods: page summary and description updated"


def set_output(name: str, value: str) -> None:
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            delimiter = uuid.uuid4().hex
            handle.write(f"{name}<<{delimiter}\n{value}\n{delimiter}\n")
    print(f"{name}={value}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    detect_cmd = commands.add_parser("detect", help="list the mods to publish as JSON")
    detect_cmd.add_argument("--before", help="commit before the push, for mods without a release tag yet")
    detect_cmd.add_argument("--mod", help="publish this mod folder regardless of its version")
    detect_cmd.add_argument("--all", action="store_true", help="publish every mod")
    build_cmd = commands.add_parser("build", help="build ZIP and changelog of one mod")
    build_cmd.add_argument("--folder", required=True)
    build_cmd.add_argument("--out", required=True, type=Path)
    modio_cmd = commands.add_parser("modio", help="upload one mod to mod.io (token in MODIO_TOKEN)")
    modio_cmd.add_argument("--folder", required=True)
    modio_cmd.add_argument("--out", required=True, type=Path)
    modio_cmd.add_argument("--dry-run", action="store_true")
    commands.add_parser("modio-list", help="print game_id and mod_id of the token owner's mod.io mods")
    nexus_cmd = commands.add_parser("nexus-check", help="whether Nexus needs an upload for one mod")
    nexus_cmd.add_argument("--folder", required=True)
    nexus_page_cmd = commands.add_parser("nexus-page", help="update one mod's Nexus page summary and description "
                                         "(key in NEXUSMODS_API_KEY); a failure is only a warning")
    nexus_page_cmd.add_argument("--folder", required=True)
    nexus_page_cmd.add_argument("--dry-run", action="store_true")
    page_cmd = commands.add_parser("page", help="write one mod's page texts as HTML and BBCode files, no token needed")
    page_cmd.add_argument("--folder", required=True)
    page_cmd.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    if args.command == "nexus-page":
        try:
            print(nexus_update_page(describe(find_folder(args.folder)), args.dry_run))
        # Broad on purpose: the Nexus endpoint is experimental and its page text is optional, so no
        # failure here may hold back the release.
        except Exception as error:
            warn(f"Nexus Mods page not updated: {type(error).__name__}: {error}")
        return EXIT_OK
    try:
        if args.command == "detect":
            before = None if not args.before or set(args.before) == {"0"} else args.before
            mods = detect(before, args.mod, args.all)
            set_output("mods", json.dumps(mods))
            set_output("count", str(len(mods)))
            return EXIT_OK
        if args.command == "modio-list":
            for entry in modio_my_mods(modio_token()):
                print(f"game_id={entry['game_id']} mod_id={entry['id']} name_id={entry['name_id']} name={entry['name']}")
            return EXIT_OK
        folder = find_folder(args.folder)
        mod = describe(folder)
        if args.command == "build":
            zip_path = args.out / mod["zip"]
            notes = changelog(mod)
            build_zip(folder, zip_path)
            (args.out / "changelog.md").write_text(notes, encoding="utf-8")
            set_output("zip", str(zip_path))
            set_output("changelog_file", str(args.out / "changelog.md"))
            set_output("nexus_description", notes.replace("\n", " ")[:NEXUS_DESCRIPTION_LIMIT])
            return EXIT_OK
        if args.command == "modio":
            notes = (args.out / "changelog.md").read_text(encoding="utf-8")
            print(modio_upload(mod, args.out / mod["zip"], notes, args.dry_run))
            return EXIT_OK
        if args.command == "nexus-check":
            target = mod["nexus"]
            needed = bool(target) and not nexus_has_version(mod, target)
            set_output("upload", "true" if needed else "false")
            for key in ("mod_id", "file_id"):
                set_output(key, str((target or {}).get(key, "")))
            # upload-action posts the changelog to /v3/mods/{mod_id}, which takes the site-wide ID.
            set_output("mod_uid", nexus_mod_uid(target) if target else "")
            return EXIT_OK
        if args.command == "page":
            page = mod_page(mod)
            args.out.mkdir(parents=True, exist_ok=True)
            (args.out / "description.html").write_text(page["html"] + "\n", encoding="utf-8")
            (args.out / "description.bbcode").write_text(page["bbcode"] + "\n", encoding="utf-8")
            problem = logo_problem(page)
            print(f"name ({len(page['name'])} characters): {page['name']}")
            print(f"mod.io name_id: {modio_name_id(page['name'])}")
            print(f"mod.io summary: {shorten(page['summary'], MODIO_SUMMARY_LIMIT)}")
            print(f"Nexus summary: {shorten(page['summary'], NEXUS_SUMMARY_LIMIT)}")
            print(f"logo: {problem or page['logo']}")
            print(f"wrote {args.out / 'description.html'} and {args.out / 'description.bbcode'}")
            return EXIT_OK
    except (publish_error, KeyError, ValueError, TypeError, TimeoutError, OSError,
            subprocess.CalledProcessError) as error:
        # Messages name the request path only; the token travels in a header and is never printed.
        print(f"ERROR {type(error).__name__}: {error}", file=sys.stderr)
        return EXIT_FAIL
    return EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
