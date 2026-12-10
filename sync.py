#!/usr/bin/env python3
"""Update projects.json from local project sources and the Modrinth API.

    ./sync.py                 # every project
    ./sync.py wtf shopah      # just these ids
    ./sync.py --offline       # skip Modrinth, local versions only
    ./sync.py --check         # report drift, write nothing (exit 1 if stale)

Only *stable* versions reach the site. A version containing proto, test, wip,
rc, alpha, beta, snapshot, pre, dev or nightly is treated as a work in progress
and ignored, so bumping to 2.4.0-proto.2 does not publish anything. The newest
stable version wins, whether it comes from the source tree or a built artifact.

Exit code 2 means projects.json changed — the git hook uses that to decide
whether there is anything to commit.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "projects.json"
API = "https://api.modrinth.com/v2/project/{}"
SITE = "https://mattlawliet.github.io"
UA = "matt-dev-web/1.0 (github.com/mattlawliet)"
EC_DATA = Path.home() / "Projects/Evercrafter/evercrafter-data"

# A release is boring on purpose: digits and dots. Anything else is a WIP.
# Anchored to a separator so a descriptive name like
# "1.4.25_all_spots_head_collector" is not read as a prerelease.
WIP = re.compile(r"(?:^|[-_.])(proto|test|wip|rc|alpha|beta|snapshot|pre|dev|nightly)", re.I)
STABLE = re.compile(r"^\d+(?:\.\d+)*$")


def is_stable(v: str) -> bool:
    return bool(v) and not WIP.search(v) and bool(STABLE.match(v))


def vkey(v: str) -> tuple:
    return tuple(int(p) for p in v.split("."))


def newest(versions) -> str | None:
    stable = {v for v in versions if is_stable(v)}
    return max(stable, key=vkey) if stable else None


def versions_in_tree(src: Path) -> set[str]:
    """Every version this project declares or has ever built."""
    found = set()

    def add(m):
        if m:
            found.add(m.group(1).strip().strip("'\""))

    for name, pat in (
        ("gradle.properties", r"^\s*mod_version\s*=\s*(.+)$"),
        ("pom.xml", r"<version>([^<]+)</version>"),
    ):
        f = src / name
        if f.is_file():
            add(re.search(pat, f.read_text(errors="ignore"), re.M))

    for p in list(src.glob("src/main/resources/plugin.yml")) + list(
        src.glob("src/main/resources/paper-plugin.yml")
    ) + list(src.glob("res/plugin.yml")):
        add(re.search(r"^version:\s*(.+)$", p.read_text(errors="ignore"), re.M))

    for p in src.glob("src/main/resources/fabric.mod.json"):
        try:
            add(re.search(r'"version"\s*:\s*"([^"$]+)"', p.read_text(errors="ignore")))
        except OSError:
            pass

    # Built and released jars are the strongest evidence a version shipped.
    # Capture the whole version token including any -proto.2 / -rc1 suffix, so
    # is_stable() can reject it. Matching only the digits would read
    # "wtf-2.4.0-proto.1.jar" as a 2.4.0 release, which never existed.
    # Only `releases/` counts. build/libs and target/ hold throwaway local
    # builds that were never shipped, and treating those as releases is how a
    # test build ends up advertised on the site.
    for jar in (src / "releases").glob("*.jar"):
        stem = re.sub(r"[-_](debug|sources)$", "", jar.stem)
        # First version-shaped token after the name; a trailing _26.2 is the
        # Minecraft target, not the project version, so stop at the next "_".
        m = re.search(r"[-_](\d+(?:\.\d+)*(?:-[\w.]+?)?)(?=$|_)", stem)
        if m:
            found.add(m.group(1))

    return found


def modrinth_latest_version(slug: str) -> str | None:
    """Newest published release on Modrinth, normalised to digits and dots.

    Modrinth version names carry extra freight — a Minecraft suffix
    ("2.3.1_26.2") or a description ("1.4.25_all_spots_head_collector").
    The leading numeric token is the actual version.
    """
    data = _get(f"{API.format(slug)}/version")
    if not data:
        return None
    found = []
    for v in data:
        num = v.get("version_number", "")
        if v.get("version_type") != "release" or WIP.search(num):
            continue
        m = re.match(r"\d+(?:\.\d+)*", num)
        if m and is_stable(m.group(0)):
            found.append(m.group(0))
    return max(found, key=vkey) if found else None


def _get(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    except (urllib.error.URLError, TimeoutError) as e:
        print(f"  ! modrinth unreachable ({e}) — keeping stored values")
        return None


def modrinth(slug: str) -> dict | None:
    req = urllib.request.Request(API.format(slug), headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None  # not published yet, or wrong slug
        raise
    except (urllib.error.URLError, TimeoutError) as e:
        print(f"  ! modrinth unreachable ({e}) — keeping stored values")
        return None


def sync(project: dict, offline: bool) -> list[str]:
    """Update one project in place. Returns human-readable changes."""
    changes = []

    def set_(field, value):
        if value is not None and project.get(field) != value:
            changes.append(f"{field}: {project.get(field)!r} -> {value!r}")
            project[field] = value

    src = project.get("source")
    if src:
        path = Path(src.replace("~", str(Path.home())))
        if path.is_dir():
            found = versions_in_tree(path)
            # Versions that look stable but were abandoned — a release line you
            # backed out of. Nothing in the numbering reveals this, so it is
            # declared per project.
            found -= set(project.get("exclude", []))
            best = newest(found)
            if best:
                set_("version", best)
                project["_local"] = best
            elif found:
                skipped = ", ".join(sorted(found))
                print(f"  · no stable version yet (ignored: {skipped})")
        else:
            print(f"  ! source missing: {src}")

    slug = project.get("modrinth")
    if slug and not offline:
        data = modrinth(slug)
        if data:
            set_("downloads", data.get("downloads"))
            set_("modrinth_type", data.get("project_type"))
            # Modrinth is the published truth. It wins over the local tree,
            # and for projects whose source is gone it is the only record.
            published = modrinth_latest_version(slug)
            if published:
                set_("version", published)
            # approved/listed means it cleared review — flip the badge.
            if data.get("status") in ("approved", "listed"):
                set_("status", "published")
            gv = [g for g in data.get("game_versions", []) if g]
            if gv:
                set_("mc", gv[0] if len(gv) == 1 else f"{gv[0]}–{gv[-1]}")
            vs = data.get("versions")
            if vs:
                set_("modrinth_id", data.get("id"))
            changes += mirror_gallery(project, data)
        elif project.get("status") == "in-review":
            print("  · still not public on Modrinth")

    # `version` is what the public site shows: Modrinth wins. `latest` is the newest
    # release that exists anywhere, local releases/ included; the Evercrafter plugin page
    # reads it, since the server runs builds that may not be on Modrinth yet.
    set_("latest", newest({project.pop("_local", None), project.get("version")} - {None}))
    return changes


def sync_unlisted(doc: dict) -> list[str]:
    """`latest` for plugins that aren't site projects but are on the Evercrafter page."""
    changes = []
    for u in doc.get("unlisted", []):
        path = Path(u["source"].replace("~", str(Path.home())))
        best = newest(versions_in_tree(path)) if path.is_dir() else None
        if best and u.get("latest") != best:
            changes.append(f"{u['name']}: latest {u.get('latest')!r} -> {best!r}")
            u["latest"] = best
    return changes


def export_latest(doc: dict) -> None:
    """Publish every `latest` as latest.json in the evercrafter-data repo, which the
    Evercrafter plugin page reads. Runs on every sync, so any project's hook refreshes
    them all, including plugins without a hook of their own."""
    if not EC_DATA.is_dir():
        print(f"  ! {EC_DATA} missing — latest.json not published")
        return
    latest = {p["name"]: p["latest"] for p in doc["projects"] + doc.get("unlisted", [])
              if p.get("latest")}
    git = lambda *a: subprocess.run(["git", "-C", str(EC_DATA), *a],
                                    capture_output=True, text=True)
    # PluginBeacon commits live.json/test.json through the API, so catch up first
    git("pull", "-q", "--rebase")
    out = EC_DATA / "latest.json"
    text = json.dumps(latest, indent=2, ensure_ascii=False) + "\n"
    if out.is_file() and out.read_text() == text:
        return
    out.write_text(text)
    git("add", "latest.json")
    git("commit", "-q", "-m", "Update latest releases")
    if os.environ.get("MATTDEV_NOPUSH"):
        print(f"evercrafter-data: latest.json committed, push held — 'git -C {EC_DATA} push'")
    elif git("push", "-q").returncode == 0:
        print("evercrafter-data: latest.json pushed")
    else:
        print(f"evercrafter-data: latest.json committed, push failed — 'git -C {EC_DATA} push'")


def mirror_gallery(project: dict, data: dict) -> list[str]:
    """Copy a project's Modrinth gallery into assets/gallery/ and record it.

    The site used to point <img> straight at cdn.modrinth.com. That works until it
    doesn't: a CDN is free to refuse requests that come from another domain, and the
    URLs are not ours to depend on. These are Matt's own uploads, so keeping a copy
    costs a few hundred kilobytes and removes the dependency entirely.

    Captions and ordering come along, so the project page no longer needs the API to
    draw its gallery — only for the live numbers.
    """
    gallery = sorted(data.get("gallery") or [], key=lambda g: g.get("ordering") or 0)
    out = ROOT / "assets" / "gallery" / project["id"]
    want, changes = [], []
    for i, g in enumerate(gallery):
        url = g.get("url")
        if not url:
            continue
        ext = Path(urllib.parse.urlparse(url).path).suffix or ".png"
        name = f"{i:02d}{ext}"
        dest = out / name
        if not dest.is_file():
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=20) as r:
                    blob = r.read()
            except (urllib.error.URLError, TimeoutError) as e:
                print(f"  ! gallery image unreachable ({e}) — keeping what we have")
                return changes
            out.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(blob)
            changes.append(f"gallery: mirrored {name} ({len(blob) // 1024} KB)")
        want.append({"file": f"assets/gallery/{project['id']}/{name}",
                     "title": g.get("title") or ""})

    # a picture removed on Modrinth should stop being served here too
    if out.is_dir():
        keep = {Path(w["file"]).name for w in want}
        for stale in out.iterdir():
            if stale.name not in keep:
                stale.unlink()
                changes.append(f"gallery: dropped {stale.name}")

    if not want:
        if project.pop("gallery", None) is not None:
            changes.append("gallery: cleared")
        return changes
    if want != project.get("gallery"):
        if not changes:
            changes.append("gallery: captions or order changed")
        project["gallery"] = want
    return changes


def bump_assets() -> bool:
    """Re-stamp ?v= on css/js so browsers can't serve a stale cached copy."""
    html = ROOT / "index.html"
    if not html.is_file():
        return False
    blob = b"".join(
        (ROOT / n).read_bytes()
        for n in ("main.js", "style.css", "mc.js")
        if (ROOT / n).is_file()
    )
    digest = hashlib.md5(blob).hexdigest()[:8]
    src = html.read_text()
    out = re.sub(r"(style\.css|main\.js)\?v=[0-9a-f]+", rf"\1?v={digest}", src)
    if out != src:
        html.write_text(out)
        print(f"assets: cache key -> {digest}")
        return True
    return False


def write_pages() -> int:
    """Give every project a real URL at /p/<id>/ so a pasted link carries its own card.

    The page is index.html with the block between the og markers swapped for that
    project's tags. It is not a redirect and not a separate template: same markup, same
    scripts, so there is only ever one page to maintain. main.js reads the project id
    back out of the path.

    The images these point at are rendered by tools/make-cards.sh, which needs a browser
    and so cannot run from here. Re-run it when a name, download count or model changes.
    """
    html = ROOT / "index.html"
    if not html.is_file():
        return 0
    src = html.read_text()
    if "<!-- og:start -->" not in src:
        print("index.html has no og markers; skipping project pages")
        return 0

    doc = json.loads(DATA.read_text())
    written = 0
    for p in doc["projects"]:
        pid = p["id"]
        desc = p.get("blurb") or ""
        tags = f"""<!-- og:start --><!-- generated by sync.py; edit index.html, not this -->
  <link rel="canonical" href="{SITE}/p/{pid}/" />
  <meta property="og:type" content="website" />
  <meta property="og:site_name" content="Matt.dev" />
  <meta property="og:url" content="{SITE}/p/{pid}/" />
  <meta property="og:title" content="{esc(p["name"])} — Matt.dev" />
  <meta property="og:description" content="{esc(desc)}" />
  <meta property="og:image" content="{SITE}/og/{pid}.png" />
  <meta property="og:image:width" content="1200" />
  <meta property="og:image:height" content="630" />
  <meta name="twitter:card" content="summary_large_image" />
  <!-- og:end -->"""
        out = re.sub(r"<!-- og:start -->.*?<!-- og:end -->", lambda _: tags, src, flags=re.S)
        out = re.sub(r"<title>.*?</title>", lambda _: f"<title>{esc(p['name'])} — Matt.dev</title>", out, count=1)
        out = re.sub(r'<meta name="description" content="[^"]*" />',
                     lambda _: f'<meta name="description" content="{esc(desc)}" />', out, count=1)
        page = ROOT / "p" / pid / "index.html"
        page.parent.mkdir(parents=True, exist_ok=True)
        if not page.is_file() or page.read_text() != out:
            page.write_text(out)
            written += 1
    if written:
        print(f"pages: {written} project page(s) written under p/")
    return written


def esc(t: str) -> str:
    return (t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
             .replace('"', "&quot;"))


# Mirrors RARITY and the tier labels in main.js's tooltip and page code; change both.
def rarity(d):
    return "common" if d is None else "epic" if d >= 200 else "rare" if d >= 100 else "uncommon" if d >= 25 else "common"


STATUS = {"published": "Published", "in-review": "In review", "source": "Source available", "local": "Unreleased"}
TIERS = [
    ("Published", lambda p: p["status"] in ("published", "in-review")),
    ("Source available", lambda p: p["status"] == "source"),
    ("In the workshop", lambda p: True),
]


def write_static(doc: dict) -> bool:
    """Write the project grid, the download tally and the top-project list into
    index.html, plus sitemap.xml. The page reads fine with JavaScript off and search
    engines see every project; main.js only adds the models and the project pages."""
    html = ROOT / "index.html"
    src = html.read_text()
    projects = sorted(doc["projects"], key=lambda p: -(p.get("downloads") or 0))
    published = [p for p in projects if p.get("downloads") is not None]
    total = sum(p["downloads"] for p in published)
    top = projects[0]["id"] if projects else None

    def tile(p):
        d, r = p.get("downloads"), rarity(p.get("downloads"))
        size = {"epic": " big", "rare": " wide"}.get(r, "") + (" unreleased" if d is None else "")
        return (
            f'<a class="tile{size}" href="/p/{p["id"]}/" data-id="{p["id"]}" data-r="{r}"'
            + ("" if p["id"] == "models" or (ROOT / f"assets/models/{p['id']}.json").is_file() else " data-nomodel")
            + ">"
            + ('<span class="glint-tag">most downloaded</span>' if p["id"] == top else "")
            + '<span class="art"></span>'
            + ('<span class="cursor-compass"></span>' if p["id"] == "wtf" else "")
            + f'<span class="nm r-{r}">{esc(p["name"])}</span>'
            + f'<span class="bl">{esc(p["blurb"])}</span>'
            + f'<span class="dl">{esc(p["kind"])} · '
            + (f"{d:,} downloads" if d is not None else STATUS.get(p["status"], "Unreleased"))
            + "</span></a>"
        )

    left, grid = list(projects), []
    for label, match in TIERS:
        mine = [p for p in left if match(p)]
        if not mine:
            continue
        left = [p for p in left if p not in mine]
        grid.append(
            f'\n<section class="tier"><h3 class="tier-h">{label}<span>{len(mine)}</span></h3>'
            f'<div class="tier-grid">\n' + "\n".join(map(tile, mine)) + "\n</div></section>"
        )

    blocks = {
        "grid": "".join(grid) + "\n",
        "tally": f'<p class="tally"><b>{total:,}</b> downloads on Modrinth · '
                 f"{len(published)} published · {len(projects)} projects</p>",
        "proof": f'<p>{total:,} downloads across {len(published)} published projects. The most used:</p>\n'
                 '<ol class="proof">' + "".join(
                     f'<li><a href="/p/{p["id"]}/" class="r-{rarity(p["downloads"])}">{esc(p["name"])}</a> '
                     f'<span>{p["downloads"]:,} downloads</span></li>' for p in published[:3]) + "</ol>",
    }
    out = src
    for k, v in blocks.items():
        out = re.sub(rf"<!-- {k}:start -->.*?<!-- {k}:end -->",
                     lambda _: f"<!-- {k}:start -->{v}<!-- {k}:end -->", out, flags=re.S)

    urls = [f"{SITE}/"] + [f"{SITE}/p/{p['id']}/" for p in doc["projects"]]
    sitemap = ('<?xml version="1.0" encoding="UTF-8"?>\n'
               '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
               + "".join(f"  <url><loc>{u}</loc></url>\n" for u in urls) + "</urlset>\n")
    sm = ROOT / "sitemap.xml"
    changed = out != src or not sm.is_file() or sm.read_text() != sitemap
    if changed:
        html.write_text(out)
        sm.write_text(sitemap)
        print("static: grid, tally and sitemap rewritten")
    return changed


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="*", help="project ids; default all")
    ap.add_argument("--offline", action="store_true", help="skip Modrinth")
    ap.add_argument("--check", action="store_true", help="report drift, write nothing")
    args = ap.parse_args()

    doc = json.loads(DATA.read_text())
    before = json.dumps(doc, sort_keys=True)

    targets = [p for p in doc["projects"] if not args.ids or p["id"] in args.ids]
    if args.ids and not targets:
        print(f"no project matching: {', '.join(args.ids)}", file=sys.stderr)
        return 1

    total = 0
    if bump_assets():
        total += 1
    for p in targets:
        print(f"{p['id']}:")
        for line in sync(p, args.offline):
            print(f"  {line}")
            total += 1
    for line in sync_unlisted(doc):
        print(f"unlisted: {line}")
        total += 1

    if not args.check:
        export_latest(doc)

    if not total:
        print("\nno changes")
        # index.html can change without projects.json doing so, and the pages are
        # copies of it, so they are rebuilt regardless of whether the data drifted
        if args.check:
            return 0
        write_static(doc)
        return 2 if write_pages() else 0

    if args.check:
        print(f"\n{total} change(s) pending — run ./sync.py to apply")
        return 1

    doc["generated"] = subprocess.run(
        ["date", "+%Y-%m-%d"], capture_output=True, text=True
    ).stdout.strip()
    DATA.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    write_static(doc)
    write_pages()

    print(f"\n{total} change(s) written to {DATA.name}")
    return 2 if json.dumps(doc, sort_keys=True) != before else 0


if __name__ == "__main__":
    sys.exit(main())
