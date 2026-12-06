import argparse
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Literal
from urllib.parse import quote, urlencode

WIKI_MARKER = "wiki_metadata.toml"
METADATA_KEY = "llmw"
HUB_ROLE = "wiki-hub"
SyncMode = Literal["preview", "apply"]


def find_wiki(directory):
    if not directory:
        return None
    current = Path(os.path.abspath(directory))
    for candidate in (current, *current.parents):
        if (candidate / WIKI_MARKER).is_file():
            return {
                "name": candidate.name,
                "root": str(candidate),
                "prefix": f"[{candidate.name}] ",
            }
    return None


def managed_metadata(session):
    metadata = session.get("metadata")
    if not isinstance(metadata, dict):
        return None
    managed = metadata.get(METADATA_KEY)
    return managed if isinstance(managed, dict) else None


def previous_prefix(session):
    managed = managed_metadata(session)
    prefix = managed.get("prefix") if managed else None
    return prefix if isinstance(prefix, str) else ""


def title_with_wiki_prefix(title, wiki, previous):
    if title.startswith(wiki["prefix"]):
        return title
    base = title[len(previous) :] if previous and title.startswith(previous) else title
    return f"{wiki['prefix']}{base}" if base else ""


def metadata_needs_update(current, desired):
    if not isinstance(current, dict) or not isinstance(current.get(METADATA_KEY), dict):
        return True
    managed = current[METADATA_KEY]
    return any(
        managed.get(key) != desired[METADATA_KEY][key]
        for key in ("wiki", "wikiRoot", "prefix")
    )


def cleanup_after_move(session):
    managed = managed_metadata(session)
    if not managed:
        return None
    title = session.get("title") or ""
    prefix = managed.get("prefix") if isinstance(managed.get("prefix"), str) else ""
    changes = {}
    if prefix and title.startswith(prefix):
        changes["title"] = title[len(prefix) :]
    metadata = copy.deepcopy(session["metadata"])
    metadata.pop(METADATA_KEY, None)
    changes["metadata"] = metadata
    return "", changes


def update_for(session):
    managed = managed_metadata(session)
    if managed and managed.get("role") == HUB_ROLE:
        return None
    wiki = find_wiki(session.get("location", {}).get("directory"))
    if not wiki:
        return cleanup_after_move(session)
    metadata = (
        copy.deepcopy(session.get("metadata"))
        if isinstance(session.get("metadata"), dict)
        else {}
    )
    managed = (
        metadata.get(METADATA_KEY)
        if isinstance(metadata.get(METADATA_KEY), dict)
        else {}
    )
    metadata[METADATA_KEY] = {
        **managed,
        "wiki": wiki["name"],
        "wikiRoot": wiki["root"],
        "prefix": wiki["prefix"],
    }
    title = title_with_wiki_prefix(
        session.get("title") or "", wiki, previous_prefix(session)
    )
    changes = {}
    if title != (session.get("title") or ""):
        changes["title"] = title
    if metadata_needs_update(session.get("metadata"), metadata):
        changes["metadata"] = metadata
    return (wiki["name"], changes) if changes else None


def api(method, path, body=None):
    args = ["opencode", "api", method, path]
    if body is not None:
        args += ["--data", json.dumps(body)]
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    if result.returncode:
        raise RuntimeError(
            result.stderr.strip() or f"opencode api exited {result.returncode}"
        )
    return json.loads(result.stdout) if result.stdout.strip() else None


def list_sessions():
    cursor = None
    while True:
        query = {"limit": "100"}
        if cursor:
            query["cursor"] = cursor
        page = api("get", "/api/session?" + urlencode(query))
        yield from page["data"]
        cursor = page.get("cursor", {}).get("next")
        if not cursor:
            break


def sync(mode: SyncMode):
    result = {
        "checked": 0,
        "planned": 0,
        "applied": 0,
        "failed": 0,
        "changes": [],
        "errors": [],
    }
    for snapshot in list_sessions():
        result["checked"] += 1
        session_id = snapshot["id"]
        try:
            session = (
                api("get", f"/api/session/{quote(session_id, safe='')}")["data"]
                if mode == "apply"
                else snapshot
            )
            change = update_for(session)
            if not change:
                continue
            wiki, changes = change
            result["changes"].append(
                {
                    "sessionID": session_id,
                    "wiki": wiki,
                    "title": changes.get("title", session.get("title") or ""),
                }
            )
            if mode == "apply":
                api("patch", f"/api/session/{quote(session_id, safe='')}", changes)
                result["applied"] += 1
            else:
                result["planned"] += 1
        except Exception as error:
            result["failed"] += 1
            result["errors"].append({"sessionID": session_id, "message": str(error)})
    return result


def main():
    parser = argparse.ArgumentParser(
        description="Preview or apply llmw wiki session title prefixes"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="write planned changes; default only previews them",
    )
    args = parser.parse_args()
    try:
        result = sync("apply" if args.apply else "preview")
    except (RuntimeError, FileNotFoundError) as error:
        print(f"llmw-wiki-sync: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
