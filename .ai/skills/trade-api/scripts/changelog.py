#!/usr/bin/env python3
"""Read the Finam Trade API changelog (api.finam.ru/changelog) as plain text.

The changelog pages are rendered client-side and the per-version .md files only
carry a header, so this script pulls the release notes out of the page's embedded
data. One HTTP request returns every version. Standard library only, no token.
"""

import argparse
import json
import re
import sys
import urllib.request

CHANGELOG_URL = "https://api.finam.ru/changelog/"
SECTIONS = ("mainContent", "apiUpdates", "fixes")
_PUSH_RE = re.compile(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', re.S)


def fetch_versions() -> list[dict]:
    req = urllib.request.Request(CHANGELOG_URL, headers={"User-Agent": "finam-trade-api-skill"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        page = resp.read().decode("utf-8")
    payload = "".join(json.loads(f'"{chunk}"') for chunk in _PUSH_RE.findall(page))
    start = payload.find('{"versions":[')
    if start < 0:
        raise RuntimeError("changelog data not found on the page — the site layout may have changed")
    return json.JSONDecoder().raw_decode(payload[start:])[0]["versions"]


def render(node: dict, depth: int = 0) -> str:
    """Render a Lexical rich-text node as Markdown-ish plain text."""
    kind = node.get("type")
    children = node.get("children") or []
    if kind == "text":
        return node.get("text", "").replace("\xa0", " ")
    if kind == "linebreak":
        return "\n"
    if kind == "horizontalrule":
        return "---\n\n"
    inner = "".join(render(c, depth + 1 if kind == "list" else depth) for c in children)
    if kind == "link":
        url = (node.get("fields") or {}).get("url") or node.get("url")
        return f"[{inner}]({url})" if url else inner
    if kind == "heading":
        level = int(node.get("tag", "h3")[1:])
        return f"{'#' * level} {inner.strip()}\n\n"
    if kind == "paragraph":
        return f"{inner.strip()}\n\n" if inner.strip() else ""
    if kind == "list":
        return inner + ("\n" if depth == 0 else "")
    if kind == "listitem":
        indent = "  " * max(depth - 1, 0)
        if children and all(c.get("type") == "list" for c in children):
            return inner  # nested list wrapper
        return f"{indent}- {inner.strip()}\n" if inner.strip() else ""
    if kind == "tablerow":
        return "| " + " | ".join(render(c, depth).strip().replace("\n", " ") for c in children) + " |\n"
    if kind == "table":
        rows = [render(c, depth) for c in children]
        if rows:
            rows.insert(1, "|" + " --- |" * (rows[0].count("|") - 1) + "\n")
        return "".join(rows) + "\n"
    return inner


def version_text(v: dict) -> str:
    date = (v.get("publishedDate") or "")[:10]
    parts = [f"## {v['version']} ({date})"]
    for key in SECTIONS:
        content = v.get(key)
        if content and content.get("root"):
            parts.append(render(content["root"]).strip())
    return "\n\n".join(p for p in parts if p).strip() + "\n"


def parse_args():
    parser = argparse.ArgumentParser(
        description="Show Finam Trade API release notes.",
        epilog=(
            "examples:\n"
            "  changelog.py --list           # versions with dates\n"
            "  changelog.py                  # latest release\n"
            "  changelog.py 2.24.0           # one release\n"
            "  changelog.py --last 3         # three latest releases\n"
            "  changelog.py --grep GetAsset  # releases mentioning a method or field\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("version", nargs="?", help="version number, e.g. 2.24.0 (default: latest)")
    parser.add_argument("--list", action="store_true", help="list versions with dates only")
    parser.add_argument("--last", type=int, metavar="N", help="show the N latest releases")
    parser.add_argument("--all", action="store_true", help="show every release")
    parser.add_argument("--grep", metavar="TEXT", help="case-insensitive substring; show only releases that contain it")
    return parser.parse_args()


def main():
    args = parse_args()
    try:
        versions = fetch_versions()
    except Exception as e:
        print(f"Error: could not load {CHANGELOG_URL}: {e}", file=sys.stderr)
        sys.exit(1)

    if args.list:
        for v in versions:
            print(f"{v['version']}\t{(v.get('publishedDate') or '')[:10]}\t{CHANGELOG_URL}{v['slug']}/")
        return

    if args.version:
        selected = [v for v in versions if v["version"] == args.version.lstrip("v")]
        if not selected:
            known = ", ".join(v["version"] for v in versions)
            print(f"Error: version {args.version} not found. Known: {known}", file=sys.stderr)
            sys.exit(1)
    elif args.all or args.grep:
        selected = versions
    else:
        selected = versions[: args.last or 1]

    texts = [version_text(v) for v in selected]
    if args.grep:
        needle = args.grep.lower()
        texts = [t for t in texts if needle in t.lower()]
        if not texts:
            print(f"No releases mention '{args.grep}'.")
            return
    print("\n".join(texts))


if __name__ == "__main__":
    main()
