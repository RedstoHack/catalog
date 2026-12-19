#!/usr/bin/env python3
"""
App catalog sync.

What it does:
  1. Reads apps.txt (one line per app: repo URL, name, section).
  2. Fetches the latest release of every repository via the GitHub API.
  3. If anything changed, downloads the release files (cached), builds ZIP
     archives (one folder per app) and splits them into parts so that each
     part fits the GitHub limit (2 GiB per file).
  4. Writes data/apps.json, which the website is built from.
  5. Tells the workflow (via GITHUB_OUTPUT) whether archives must be published.

Publishing archives to Releases and deploying the site is done by the workflow.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

import requests

ROOT = Path(__file__).resolve().parent.parent
API = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
GITLAB_API = os.environ.get("GITLAB_API_URL", "https://gitlab.com/api/v4").rstrip("/")
USER_AGENT = "app-catalog-sync"

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".avif"}
ICON_EXT = IMAGE_EXT | {".ico"}
BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
SCHEME_RE = re.compile(r"^(?:https?://)?(?:www\.)?github\.com/", re.I)
GITLAB_RE = re.compile(r"^(?:https?://)?(?:www\.)?gitlab\.com/(.+?)(?:\.git)?(?:/-/.*)?/?$", re.I)
REPO_RE = re.compile(r"^([\w.-]+)/([\w.-]+?)(?:\.git)?(?:[/?#].*)?$")

DEFAULT_CONFIG = {
    "release_tag": "library-latest",
    "release_title": "All apps/programs",
    "archive_prefix": "Apps",
    "max_archive_mb": 1900,
    "categories": [],
}

IN_GH = os.environ.get("GITHUB_ACTIONS") == "true"


# ───────────────────────────── helpers ─────────────────────────────

def log(msg: str) -> None:
    print(msg, flush=True)


def warn(msg: str) -> None:
    print(f"::warning::{msg}" if IN_GH else f"WARNING: {msg}", flush=True)


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def safe_name(name: str) -> str:
    """A name that is safe for the file system and URL paths."""
    s = BAD_CHARS.sub("_", name).strip().strip(".")
    s = re.sub(r"\s+", " ", s)
    return s or "app"


def slug(text: str) -> str:
    return safe_name(text).lower().replace(" ", "-")


def natural_key(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def load_json(path: Path, default=None):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            warn(f"Could not read {path.name}: {exc}")
    return default


def set_output(key: str, value: str) -> None:
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"{key}={value}\n")


# ─────────────────────── config and app list ───────────────────────

def load_config(path: Path) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    data = load_json(path, {})
    cfg.update(data or {})
    return cfg


class Categories:
    """Site sections: from config.json, plus ones created on the fly for unknown names in apps.txt."""

    def __init__(self, items: list[dict]):
        self.items = [dict(c) for c in items]
        self.index: dict[str, dict] = {}
        for c in self.items:
            self._register(c)

    def _register(self, c: dict) -> None:
        self.index[c["id"].lower()] = c
        self.index[c["title"].lower()] = c
        if c.get("title_ru"):
            self.index[c["title_ru"].lower()] = c

    def resolve(self, raw: str, line_no: int) -> str:
        key = raw.strip().lower()
        if key in self.index:
            return self.index[key]["id"]
        title = raw.strip() or "Other"
        if raw.strip():
            warn(f"apps.txt, line {line_no}: unknown section \"{raw}\" - a new section was created")
        else:
            warn(f"apps.txt, line {line_no}: no section given - the app was put into \"Other\"")
        cat = {"id": slug(title), "title": title, "title_ru": title, "icon": "📦",
               "description": "", "description_ru": ""}
        self.items.append(cat)
        self._register(cat)
        return cat["id"]


def parse_apps(path: Path, cats: Categories) -> list[dict]:
    if not path.exists():
        sys.exit(f"Repository list not found: {path}")
    entries: list[dict] = []
    seen: dict[str, int] = {}
    for line_no, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split(",", 2)]
        parts += [""] * (3 - len(parts))
        url, name, cat_raw = parts
        host = "github"
        gl = GITLAB_RE.match(url)
        if gl and gl.group(1).count("/") >= 1:
            host = "gitlab"
            owner, repo = gl.group(1).rsplit("/", 1)
        else:
            m = REPO_RE.match(SCHEME_RE.sub("", url.rstrip("/")))
            if not m:
                warn(f"apps.txt, line {line_no}: not a GitHub or GitLab repository: \"{url}\" - skipped")
                continue
            owner, repo = m.group(1), m.group(2)
        name = name or repo
        app_id = safe_name(name)
        if app_id.lower() in seen:
            sys.exit(f"apps.txt, line {line_no}: name \"{name}\" is already used on line {seen[app_id.lower()]}")
        seen[app_id.lower()] = line_no
        entries.append({
            "host": host,
            "owner": owner,
            "repo": repo,
            "name": name,
            "id": app_id,
            "category": cats.resolve(cat_raw, line_no),
        })
    return entries


# ───────────────────────────── resources ─────────────────────────────

def find_resources(apps_dir: Path, app_id: str) -> dict:
    res = {"icon": None, "screenshots": [], "description": ""}
    folder = apps_dir / app_id
    if not folder.is_dir():
        return res
    rel = lambda p: p.relative_to(apps_dir.parent).as_posix()
    for p in sorted(folder.iterdir(), key=lambda x: x.name.lower()):
        if p.is_file() and p.stem.lower() == "icon" and p.suffix.lower() in ICON_EXT:
            res["icon"] = rel(p)
            break
    for d in folder.iterdir():
        if d.is_dir() and d.name.lower() == "screenshots":
            files = [f for f in d.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXT]
            res["screenshots"] = [rel(f) for f in sorted(files, key=lambda f: natural_key(f.name))]
            break
    for p in folder.iterdir():
        if p.is_file() and p.name.lower() == "description.txt":
            res["description"] = p.read_text(encoding="utf-8-sig").strip()
            break
    return res


# ───────────────────────────── GitHub API ─────────────────────────────

def make_api_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": USER_AGENT,
    })
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        s.headers["Authorization"] = f"Bearer {token}"
    return s


def http_get(session: requests.Session, url: str, retries: int = 4, **kw) -> requests.Response:
    last: Exception | None = None
    for attempt in range(retries):
        try:
            r = session.get(url, timeout=(15, 120), **kw)
            if r.status_code in (429, 500, 502, 503, 504):
                last = RuntimeError(f"HTTP {r.status_code}")
                r.close()
            else:
                return r
        except requests.RequestException as exc:
            last = exc
        time.sleep(2 ** attempt)
    raise RuntimeError(f"network error: {last}")


def api_get(session: requests.Session, path: str):
    r = http_get(session, API + path)
    if r.status_code == 403 and r.headers.get("X-RateLimit-Remaining") == "0":
        raise RuntimeError("GitHub API rate limit exhausted")
    data = None
    if r.status_code == 200:
        data = r.json()
    return r.status_code, data


def fetch_release(session: requests.Session, owner: str, repo: str):
    """Returns (repository info, latest release or None)."""
    st, info = api_get(session, f"/repos/{owner}/{repo}")
    if st == 404:
        raise RuntimeError("repository not found (or it is private)")
    if st != 200:
        raise RuntimeError(f"GitHub API returned {st} for the repository request")

    st, rel = api_get(session, f"/repos/{owner}/{repo}/releases/latest")
    if st == 404:
        # "latest" ignores pre-releases - take the newest non-draft release instead
        st2, lst = api_get(session, f"/repos/{owner}/{repo}/releases?per_page=20")
        if st2 != 200:
            raise RuntimeError(f"GitHub API returned {st2} for the releases request")
        rel = next((x for x in lst if not x.get("draft")), None)
    elif st != 200:
        raise RuntimeError(f"GitHub API returned {st} for the latest release request")
    return info, rel


def link_filename(link: dict, url: str) -> str:
    """GitLab release links have labels, not file names - prefer the file name from the URL."""
    base = unquote(urlparse(url).path.rsplit("/", 1)[-1])
    return base if "." in base else (link.get("name") or base or "file")


def fetch_release_gitlab(session: requests.Session, path: str):
    """GitLab counterpart of fetch_release: returns (info, release in GitHub-like shape or None)."""
    pid = quote(path, safe="")
    r = http_get(session, f"{GITLAB_API}/projects/{pid}")
    if r.status_code == 404:
        raise RuntimeError("project not found (or it is private)")
    if r.status_code != 200:
        raise RuntimeError(f"GitLab API returned {r.status_code} for the project request")
    info = r.json()
    r = http_get(session, f"{GITLAB_API}/projects/{pid}/releases", params={"per_page": 10})
    if r.status_code != 200:
        raise RuntimeError(f"GitLab API returned {r.status_code} for the releases request")
    rels = [x for x in r.json() if not x.get("upcoming_release")]
    if not rels:
        return info, None
    x = rels[0]
    stamp = x.get("released_at") or x.get("created_at")
    assets, seen = [], set()
    for link in (x.get("assets") or {}).get("links", []):
        url = link.get("direct_asset_url") or link.get("url")
        if not url:
            continue
        name = link_filename(link, url)
        if name in seen:
            name = f"{link.get('id', len(seen))}-{name}"
        seen.add(name)
        size = 0
        try:                                   # links carry no size - ask the server
            h = session.head(url, allow_redirects=True, timeout=(15, 30))
            if h.status_code == 200:
                size = int(h.headers.get("Content-Length") or 0)
        except (requests.RequestException, ValueError):
            pass
        assets.append({"name": name, "size": size, "state": "uploaded",
                       "browser_download_url": url, "updated_at": stamp})
    tag = x["tag_name"]
    web = info.get("web_url") or f"https://gitlab.com/{path}"
    return info, {
        "tag_name": tag,
        "name": x.get("name") or tag,
        "published_at": stamp,
        "html_url": (x.get("_links") or {}).get("self") or f"{web}/-/releases/{quote(tag, safe='')}",
        "assets": assets,
    }


def collect_app(api: requests.Session, gl: requests.Session, entry: dict,
                prev_app: dict | None, apps_dir: Path) -> dict:
    owner, repo = entry["owner"], entry["repo"]
    gitlab = entry.get("host") == "gitlab"
    web = f"https://{'gitlab' if gitlab else 'github'}.com/{owner}/{repo}"
    base = {
        "id": entry["id"],
        "name": entry["name"],
        "category": entry["category"],
        "repo": f"{owner}/{repo}",
        "repo_url": web,
    }
    empty_release = {
        "description": "",
        "version": None,
        "release_title": None,
        "published_at": None,
        "release_url": f"{web}/-/releases" if gitlab else f"{web}/releases",
        "assets": [],
    }

    try:
        if gitlab:
            info, rel = fetch_release_gitlab(gl, f"{owner}/{repo}")
        else:
            info, rel = fetch_release(api, owner, repo)
    except (RuntimeError, requests.RequestException) as exc:
        warn(f"{entry['name']}: {exc}")
        if prev_app:
            log(f"  -> keeping previous data for \"{entry['name']}\"")
            app = {**prev_app, **base}
        else:
            app = {**base, **empty_release}
    else:
        description = (info.get("description") or "").strip()
        if rel is None:
            warn(f"{entry['name']}: the repository has no published releases")
            app = {**base, **empty_release, "description": description}
        else:
            assets = [
                {"name": a["name"], "size": int(a["size"]), "url": a["browser_download_url"],
                 "updated_at": a.get("updated_at")}
                for a in rel.get("assets", [])
                if a.get("state", "uploaded") == "uploaded"
            ]
            app = {
                **base,
                "description": description,
                "version": rel["tag_name"],
                "release_title": rel.get("name") or rel["tag_name"],
                "published_at": rel.get("published_at") or rel.get("created_at"),
                "release_url": rel["html_url"],
                "assets": assets,
            }

    res = find_resources(apps_dir, entry["id"])
    app["icon"] = res["icon"]
    app["screenshots"] = res["screenshots"]
    if res["description"]:
        app["description"] = res["description"]
    return app


# ───────────────────────────── downloading ─────────────────────────────

def download_file(url: str, dest: Path, expected_size: int) -> None:
    last: Exception | None = None
    part = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(4):
        try:
            with requests.get(url, stream=True, timeout=(15, 120),
                              headers={"User-Agent": USER_AGENT}) as r:
                r.raise_for_status()
                with open(part, "wb") as fh:
                    for chunk in r.iter_content(chunk_size=1024 * 1024):
                        fh.write(chunk)
            if expected_size and part.stat().st_size != expected_size:
                raise RuntimeError(
                    f"size {part.stat().st_size} does not match expected {expected_size}")
            part.replace(dest)
            return
        except (requests.RequestException, OSError, RuntimeError) as exc:
            last = exc
            part.unlink(missing_ok=True)
            time.sleep(2 ** attempt)
    raise RuntimeError(f"could not download {url}: {last}")


def download_all(apps: list[dict], cache_dir: Path) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    ids = {a["id"] for a in apps}
    for old in cache_dir.iterdir():           # apps that are no longer in the list
        if old.is_dir() and old.name not in ids:
            shutil.rmtree(old, ignore_errors=True)

    for app in apps:
        if not app["assets"]:
            continue
        folder = cache_dir / app["id"]
        manifest_file = folder / ".manifest.json"
        manifest = load_json(manifest_file, {}) or {}
        if manifest.get("version") not in (None, app["version"]):
            shutil.rmtree(folder)             # a new version is out - the old files are not needed
            manifest = {}
        folder.mkdir(parents=True, exist_ok=True)
        stamps: dict = manifest.get("assets", {})

        wanted = {safe_name(a["name"]) for a in app["assets"]}
        for f in folder.iterdir():
            if f.name != ".manifest.json" and f.name not in wanted:
                f.unlink()

        def save_manifest() -> None:
            manifest_file.write_text(
                json.dumps({"version": app["version"], "assets": stamps}), encoding="utf-8")

        log(f"▸ {app['name']} {app['version']}")
        for a in app["assets"]:
            key = safe_name(a["name"])
            dest = folder / key
            fresh = key not in stamps or stamps[key] == a.get("updated_at")
            size_ok = dest.exists() and (dest.stat().st_size == a["size"]
                                         or (a["size"] == 0 and key in stamps and dest.stat().st_size > 0))
            if size_ok and fresh:
                log(f"    = {a['name']} (cached)")
                continue
            log(f"    ↓ {a['name']} ({fmt_size(a['size'])})")
            download_file(a["url"], dest, a["size"])
            stamps[key] = a.get("updated_at")
            save_manifest()                   # remember progress even if a later file fails
        save_manifest()


# ───────────────────────────── archives ─────────────────────────────

def entry_cost(arcname: str, size: int) -> int:
    """Size of a ZIP entry with headroom for headers (zip64 etc.)."""
    return size + 300 + 2 * len(arcname.encode("utf-8"))


def plan_archives(apps: list[dict], cache_dir: Path, limit: int) -> tuple[list[dict], list[dict]]:
    """
    Distributes files across archives. An app is kept in one archive whenever
    possible; when files do not fit, the next part is started.
    Returns (parts, skipped) where skipped are single files larger than the limit.
    """
    parts: list[dict] = []
    skipped: list[dict] = []
    cur = {"items": [], "size": 1024, "apps": []}

    def flush():
        nonlocal cur
        if cur["items"]:
            parts.append(cur)
        cur = {"items": [], "size": 1024, "apps": []}

    for app in apps:
        if not app["assets"]:
            continue
        items = []
        version_txt = (
            f"{app['name']}\nVersion: {app['version']}\n"
            f"Repository: {app['repo_url']}\nRelease: {app['release_url']}\n"
        ).encode("utf-8")
        items.append({"arc": f"{app['id']}/VERSION.txt", "data": version_txt, "size": len(version_txt)})
        for a in app["assets"]:
            path = cache_dir / app["id"] / safe_name(a["name"])
            size = path.stat().st_size if path.exists() else a["size"]
            items.append({"arc": f"{app['id']}/{safe_name(a['name'])}", "path": path,
                          "size": size, "app": app["name"]})

        total = sum(entry_cost(i["arc"], i["size"]) for i in items
                    if entry_cost(i["arc"], i["size"]) <= limit - 1024)
        if cur["items"] and cur["size"] + total > limit and total <= limit - 1024:
            flush()                            # move the whole app to a new part

        for it in items:
            cost = entry_cost(it["arc"], it["size"])
            if cost > limit - 1024:
                warn(f"{it['arc']} ({fmt_size(it['size'])}) is larger than the archive limit - "
                     f"left out of the archives, available via the direct link only")
                skipped.append(it)
                continue
            if cur["items"] and cur["size"] + cost > limit:
                flush()
            cur["items"].append(it)
            cur["size"] += cost
            if app["id"] not in cur["apps"]:
                cur["apps"].append(app["id"])
    flush()
    return parts, skipped


def build_archives(apps: list[dict], cache_dir: Path, dist_dir: Path,
                   limit: int, prefix: str) -> tuple[list[dict], list[dict]]:
    if dist_dir.exists():
        shutil.rmtree(dist_dir)
    dist_dir.mkdir(parents=True)

    parts, skipped = plan_archives(apps, cache_dir, limit)
    expected = sum(len(a["assets"]) for a in apps)
    planned = sum(1 for p in parts for it in p["items"] if "path" in it) + len(skipped)
    if planned != expected:
        raise RuntimeError(f"internal check failed: {expected} files expected, {planned} planned")
    n = len(parts)
    result = []
    for i, part in enumerate(parts, 1):
        name = f"{prefix}.zip" if n == 1 else f"{prefix}-part{i}of{n}.zip"
        path = dist_dir / name
        log(f"[zip] {name}: {len(part['items'])} files")
        with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED, allowZip64=True,
                             strict_timestamps=False) as zf:
            for it in part["items"]:
                if "data" in it:
                    zf.writestr(it["arc"], it["data"])
                else:
                    zf.write(it["path"], it["arc"])
        with zipfile.ZipFile(path) as zf:
            if len(zf.namelist()) != len(part["items"]):
                raise RuntimeError(f"{name}: archive has {len(zf.namelist())} entries, "
                                   f"expected {len(part['items'])}")
        size = path.stat().st_size
        if size >= 2 * 1024 ** 3:
            raise RuntimeError(f"{name} is {fmt_size(size)} - over the GitHub limit. "
                               f"Lower max_archive_mb in config.json")
        result.append({"name": name, "size": size, "apps": part["apps"]})
    return result, skipped


def version_changes(apps: list[dict], prev_apps: dict[str, dict]) -> list[str]:
    """Lines describing which apps were added, updated or removed since the previous run."""
    lines = []
    for a in apps:
        if not a.get("version"):
            continue
        old = prev_apps.get(a["id"], {}).get("version")
        if old is None:
            lines.append(f"- **{a['name']}**: added ({a['version']})")
        elif old != a["version"]:
            lines.append(f"- **{a['name']}**: {old} -> {a['version']}")
        elif app_differs(a, prev_apps[a["id"]]):
            lines.append(f"- **{a['name']}**: files changed ({a['version']})")
    current = {a["id"] for a in apps}
    for app_id, old in prev_apps.items():
        if app_id not in current:
            lines.append(f"- **{old.get('name', app_id)}**: removed")
    return lines


def write_release_notes(apps: list[dict], archives: list[dict], dist_dir: Path,
                        changes: list[str], skipped: list[dict] | None = None) -> None:
    by_id = {a["id"]: a for a in apps}
    lines = ["Automatically collected latest releases.", "", f"Updated: {now_iso()}", ""]
    lines += ["### Updated apps", ""] + (changes or ["- No version changes"]) + [""]
    for arc in archives:
        lines.append(f"### {arc['name']} ({fmt_size(arc['size'])})")
        for app_id in arc["apps"]:
            app = by_id[app_id]
            lines.append(f"- **{app['name']}** — {app['version']}")
        lines.append("")
    if skipped:
        lines += ["### Not included (file is larger than the archive limit)", ""]
        lines += [f"- **{it['app']}**: {it['arc'].split('/', 1)[1]} ({fmt_size(it['size'])})" for it in skipped]
        lines.append("")
    (dist_dir / "RELEASE_NOTES.md").write_text("\n".join(lines), encoding="utf-8")


# ───────────────────────────── main ─────────────────────────────

def app_differs(n: dict, o: dict) -> bool:
    """True if version, file list, sizes or upload times of one app differ."""
    if n.get("version") != o.get("version"):
        return True
    na = sorted(n.get("assets", []), key=lambda x: x["name"])
    oa = sorted(o.get("assets", []), key=lambda x: x["name"])
    if len(na) != len(oa):
        return True
    for x, y in zip(na, oa):
        if x["name"] != y["name"] or x["size"] != y["size"]:
            return True
        # older data files have no upload time - do not rebuild just because of that
        if "updated_at" in y and x.get("updated_at") != y.get("updated_at"):
            return True
    return False


def apps_differ(new: list[dict], old: list[dict]) -> bool:
    """True if any app changed, or apps were added, removed or reordered."""
    if [a["id"] for a in new] != [a["id"] for a in old]:
        return True
    return any(app_differs(n, o) for n, o in zip(new, old))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apps-file", type=Path, default=ROOT / "apps.txt")
    ap.add_argument("--config", type=Path, default=ROOT / "config.json")
    ap.add_argument("--apps-dir", type=Path, default=ROOT / "apps")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "apps.json")
    ap.add_argument("--dist", type=Path, default=ROOT / "dist")
    ap.add_argument("--cache", type=Path, default=ROOT / ".cache" / "downloads")
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"),
                    help="owner/repo that hosts the catalog (defaults to GITHUB_REPOSITORY)")
    ap.add_argument("--max-mb", type=int, help="max size of one archive in MB (overrides config.json)")
    ap.add_argument("--force", action="store_true", help="rebuild archives even if nothing changed")
    ap.add_argument("--check", action="store_true",
                    help="only decide whether archives must be rebuilt (sets the archives_changed output), write nothing")
    ap.add_argument("--metadata-only", action="store_true",
                    help="only refresh data/apps.json, no downloads or archives (for testing)")
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    cfg = load_config(args.config)
    limit_mb = args.max_mb or int(cfg["max_archive_mb"])
    limit = limit_mb * 1024 * 1024
    cats = Categories(cfg["categories"])
    entries = parse_apps(args.apps_file, cats)
    log(f"Repositories in the list: {len(entries)}")

    prev = load_json(args.out, {}) or {}
    prev_apps = {a["id"]: a for a in prev.get("apps", [])}

    api = make_api_session()
    gl = requests.Session()                    # no GitHub token must ever be sent to GitLab
    gl.headers["User-Agent"] = USER_AGENT
    apps = []
    for e in entries:
        log(f"• {e['host']}: {e['owner']}/{e['repo']}  →  {e['name']}")
        apps.append(collect_app(api, gl, e, prev_apps.get(e["id"]), args.apps_dir))

    # -- do the archives need rebuilding?
    has_assets = any(a["assets"] for a in apps)
    prev_lib = prev.get("library")
    changed = bool(
        has_assets and not args.metadata_only and (
            args.force
            or apps_differ(apps, prev.get("apps", []))
            or not prev_lib
            or prev_lib.get("max_mb") != limit_mb
            or any(not x["name"].startswith(cfg["archive_prefix"]) for x in prev_lib.get("archives", []))
            or prev_lib.get("title") != cfg["release_title"]
        )
    )

    if args.check:
        set_output("archives_changed", "true" if changed else "false")
        log(f"\nCheck only: archives need rebuilding: {'yes' if changed else 'no'}")
        return 0

    library = prev_lib if has_assets else None
    if changed:
        log("\nChanges found - downloading releases and building archives")
        download_all(apps, args.cache)
        archives, skipped = build_archives(apps, args.cache, args.dist, limit, cfg["archive_prefix"])
        write_release_notes(apps, archives, args.dist, version_changes(apps, prev_apps), skipped)
        tag = cfg["release_tag"]
        repo_url = f"https://github.com/{args.repo}" if args.repo else None
        for arc in archives:
            arc["url"] = f"{repo_url}/releases/download/{tag}/{arc['name']}" if repo_url else None
        library = {
            "tag": tag,
            "url": f"{repo_url}/releases/tag/{tag}" if repo_url else None,
            "max_mb": limit_mb,
            "title": cfg["release_title"],
            "archives": archives,
        }
    else:
        log("\nArchives are up to date" if not args.metadata_only
            else "\n--metadata-only mode: archives untouched")

    # ── data/apps.json
    counts: dict[str, int] = {}
    for a in apps:
        counts[a["category"]] = counts.get(a["category"], 0) + 1
    categories = [{**c, "count": counts.get(c["id"], 0)} for c in cats.items]

    data = {
        "repo": args.repo,
        "repo_url": f"https://github.com/{args.repo}" if args.repo else None,
        "categories": categories,
        "apps": apps,
        "library": library,
    }
    strip = lambda d: {k: v for k, v in d.items() if k != "updated_at"}
    if prev and strip(prev) == strip(data):
        log("Site data unchanged")
    else:
        data["updated_at"] = now_iso()
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        log(f"Site data written: {args.out}")

    set_output("archives_changed", "true" if changed else "false")
    log(f"\nDone. Apps: {len(apps)}, archives updated: {'yes' if changed else 'no'}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as exc:
        print(f"::error::{exc}" if IN_GH else f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
