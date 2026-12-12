"""Release helper for the publish workflow: finds mods to publish, builds their ZIP and changelog,
and uploads to mod.io. GitHub Releases and Nexus Mods are handled by the workflow itself (gh CLI,
Nexus-Mods/upload-action); this script only tells it what to do.

Each mod folder may carry a publish.json with its targets, all IDs numeric:
    {"modio": {"game_id": 123, "mod_id": 4567},
     "nexus": {"game_id": 2820, "mod_id": 651, "file_id": 2280}}
A missing target is skipped. "modio-list" prints the mod.io IDs of the token owner's mods.

A push publishes a mod whose Version is above its highest release tag <ModID>-v<Version>. A mod
without such a tag yet is published when its Version rose against the commit before the push.
Only the standard library is used, so the workflow needs no install.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import TypedDict

REPO_ROOT = Path(__file__).resolve().parents[2]
MODINFO = "modinfo.json"
PUBLISH_FILE = "publish.json"
# Account-wide requests. Game requests go to the game's own host, newer games reject this one.
MODIO_API = "https://api.mod.io/v1"
NEXUS_GRAPHQL = "https://api.nexusmods.com/v2/graphql"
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
EXIT_OK = 0
EXIT_FAIL = 1


class publish_error(Exception):
    pass


class modio_target(TypedDict):
    game_id: int
    mod_id: int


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


def modio_upload(mod: mod_info, zip_path: Path, notes: str, dry_run: bool) -> str:
    target = mod["modio"]
    if not target:
        return "mod.io: no target in publish.json, skipped"
    token = modio_token()
    # int() keeps anything but a number out of the request path.
    game_id = int(target["game_id"])
    api = modio_game_api(game_id)
    files_path = f"/games/{game_id}/mods/{int(target['mod_id'])}/files"
    existing = modio_request("GET", f"{files_path}?version={urllib.parse.quote(mod['version'])}", token,
                             api=api)
    if existing["result_count"] > 0:
        return f"mod.io: version {mod['version']} already there, skipped"
    if dry_run:
        return f"mod.io: would upload {zip_path.name} to {files_path}"
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in (("version", mod["version"]), ("changelog", notes), ("active", "true")):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8"))
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="filedata"; filename="{zip_path.name}"\r\n'
                 "Content-Type: application/zip\r\n\r\n".encode("utf-8"))
    parts.append(zip_path.read_bytes())
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    result = modio_request("POST", files_path, token, b"".join(parts), f"multipart/form-data; boundary={boundary}",
                           api=api)
    return f"mod.io: uploaded file {result['id']} version {result.get('version')}"


def nexus_has_version(mod: mod_info, target: nexus_target) -> bool:
    query = "query($mod: ID!, $game: ID!) { modFiles(modId: $mod, gameId: $game) { version } }"
    body = json.dumps({"query": query, "variables": {"mod": target["mod_id"], "game": target["game_id"]}}).encode("utf-8")
    request = urllib.request.Request(NEXUS_GRAPHQL, data=body, method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if payload.get("errors"):
        raise publish_error(f"Nexus Mods: {payload['errors'][0].get('message', 'query failed')}")
    return any(file["version"] == mod["version"] for file in payload["data"]["modFiles"])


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
    args = parser.parse_args()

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
            return EXIT_OK
    except (publish_error, KeyError, ValueError, TypeError, TimeoutError, OSError,
            subprocess.CalledProcessError) as error:
        # Messages name the request path only; the token travels in a header and is never printed.
        print(f"ERROR {type(error).__name__}: {error}", file=sys.stderr)
        return EXIT_FAIL
    return EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
