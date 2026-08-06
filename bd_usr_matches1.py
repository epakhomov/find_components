#!/usr/bin/env python3
"""
Identify Black Duck BOM components with matched files under /usr/ (and subdirectories).

Two modes:
  default : walk BOM components, follow each entry's `matched-files` link
            (explicit filePath.path field; unambiguous component mapping)
  --fast  : single paginated walk of the project-version-level /matched-files
            endpoint (matched-file-with-component representation; path parsed
            from `uri`; fewer API calls on large BOMs)

Auth: POST /api/tokens/authenticate with "Authorization: token <API_TOKEN>",
then Bearer token on all subsequent calls.

Usage:
  export BLACKDUCK_URL=https://blackduck.example.com
  export BLACKDUCK_API_TOKEN=...
  python3 bd_usr_matches.py --project "MyProject" --version "1.0" [--folder usr] [--fast] [--csv out.csv]

Set TARGET_FOLDER below to change the default folder, or override per-run
with --folder (e.g. --folder opt/vendor).

Requires: requests  (pip install requests)
"""

import argparse
import csv
import os
import re
import sys
from urllib.parse import urlparse

import requests

BOM_MEDIA_TYPE = "application/vnd.blackducksoftware.bill-of-materials-6+json"
PROJECT_MEDIA_TYPE = "application/vnd.blackducksoftware.project-detail-7+json"
VERSION_MEDIA_TYPE = "application/vnd.blackducksoftware.project-detail-5+json"
PAGE_SIZE = 100  # docs state default limit=10; no documented max — 100 is a safe page size

# ---------------------------------------------------------------------------
# Target folder to search for matched files. Set this to the folder you care
# about — e.g. "usr", "usr/lib", "opt/vendor". Leading/trailing slashes are
# optional; it is normalized to an absolute prefix ("/usr/") at runtime.
# Can be overridden per-run with --folder on the command line.
# ---------------------------------------------------------------------------
TARGET_FOLDER = "target"


def folder_to_prefix(folder: str) -> str:
    """Normalize a folder spec like 'usr', '/usr', 'usr/' to '/usr/'."""
    folder = folder.strip().strip("/")
    if not folder:
        die("Target folder must not be empty")
    return f"/{folder}/"


def die(msg: str) -> None:
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def authenticate(base_url: str, api_token: str, verify: bool) -> requests.Session:
    """Exchange the long-lived API token for a bearer token."""
    s = requests.Session()
    s.verify = verify
    r = s.post(
        f"{base_url}/api/tokens/authenticate",
        headers={"Authorization": f"token {api_token}"},
        timeout=60,
    )
    if r.status_code != 200:
        die(f"Authentication failed: HTTP {r.status_code}: {r.text[:300]}")
    bearer = r.json().get("bearerToken")
    if not bearer:
        die("Authentication response contained no bearerToken")
    s.headers.update({"Authorization": f"Bearer {bearer}"})
    return s


def get_json(session: requests.Session, url: str, params=None, accept=BOM_MEDIA_TYPE):
    r = session.get(url, params=params, headers={"Accept": accept}, timeout=120)
    if r.status_code != 200:
        die(f"GET {url} failed: HTTP {r.status_code}: {r.text[:300]}")
    return r.json()


def paginate(session: requests.Session, url: str, extra_params=None, accept=BOM_MEDIA_TYPE):
    """Yield items across offset/limit pages until totalCount is exhausted."""
    offset = 0
    while True:
        params = {"offset": offset, "limit": PAGE_SIZE}
        if extra_params:
            params.update(extra_params)
        data = get_json(session, url, params=params, accept=accept)
        items = data.get("items", [])
        yield from items
        offset += len(items)
        total = data.get("totalCount", 0)
        if not items or offset >= total:
            break


def find_project(session, base_url, name):
    for p in paginate(session, f"{base_url}/api/projects",
                      extra_params={"q": f"name:{name}"},
                      accept=PROJECT_MEDIA_TYPE):
        if p.get("name") == name:
            return p
    die(f"Project not found: {name!r}")


def find_version(session, project, version_name):
    href = project["_meta"]["href"]
    for v in paginate(session, f"{href}/versions",
                      extra_params={"q": f"versionName:{version_name}"},
                      accept=VERSION_MEDIA_TYPE):
        if v.get("versionName") == version_name:
            return v
    # fall back to unfiltered scan in case q-matching on versionName is unsupported
    for v in paginate(session, f"{href}/versions", accept=VERSION_MEDIA_TYPE):
        if v.get("versionName") == version_name:
            return v
    die(f"Version not found: {version_name!r}")


def normalize_path(path: str) -> str:
    """Strip archive markers and leading '!' segments, ensure leading slash for prefix test."""
    if not path:
        return ""
    # composite paths use '#' / '!' to delimit archive layers; keep outermost real path
    path = path.split("#", 1)[0]
    path = re.sub(r"!+", "/", path)
    if not path.startswith("/"):
        path = "/" + path
    return path


def path_matches_prefix(path: str, prefix: str) -> bool:
    return normalize_path(path).startswith(prefix)


def component_label(entry: dict) -> str:
    name = entry.get("componentName") or entry.get("name") or "?"
    ver = entry.get("componentVersionName") or entry.get("versionName") or ""
    return f"{name} {ver}".strip()


def slow_mode(session, version_href, prefix):
    """Per-component: follow each BOM entry's matched-files link, filter filePath.path."""
    results = {}  # component label -> set of paths
    for entry in paginate(session, f"{version_href}/components"):
        mf_link = next(
            (l["href"] for l in entry.get("_meta", {}).get("links", []) if l.get("rel") == "matched-files"),
            None,
        )
        if not mf_link:
            continue
        label = component_label(entry)
        for mf in paginate(session, mf_link):
            fp = (mf.get("filePath") or {}).get("path") or ""
            # fall back to uri if filePath absent
            if not fp and mf.get("uri"):
                fp = urlparse(mf["uri"]).path
            if fp and path_matches_prefix(fp, prefix):
                results.setdefault(label, set()).add(normalize_path(fp))
    return results


def fast_mode(session, version_href, prefix):
    """Single walk of the BOM-level matched-files endpoint; parse path from uri."""
    results = {}  # component href -> set of paths
    for item in paginate(session, f"{version_href}/matched-files"):
        raw = item.get("uri") or ""
        fp = urlparse(raw).path if raw else ""
        if not fp or not path_matches_prefix(fp, prefix):
            continue
        for m in item.get("matches", []):
            comp = m.get("component") or "UNMATCHED"
            results.setdefault(comp, set()).add(normalize_path(fp))
    return results


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", required=True)
    ap.add_argument("--version", required=True)
    ap.add_argument("--folder", default=TARGET_FOLDER,
                    help=f"folder to match matched-file paths under (default: {TARGET_FOLDER!r})")
    ap.add_argument("--fast", action="store_true", help="use BOM-level /matched-files single walk")
    ap.add_argument("--csv", help="write results to CSV file")
    ap.add_argument("--insecure", action="store_true", help="skip TLS verification")
    args = ap.parse_args()

    base_url = os.environ.get("BLACKDUCK_URL", "").rstrip("/")
    api_token = os.environ.get("BLACKDUCK_API_TOKEN", "")
    if not base_url or not api_token:
        die("Set BLACKDUCK_URL and BLACKDUCK_API_TOKEN environment variables")

    prefix = folder_to_prefix(args.folder)

    session = authenticate(base_url, api_token, verify=not args.insecure)
    project = find_project(session, base_url, args.project)
    version = find_version(session, project, args.version)
    version_href = version["_meta"]["href"]

    results = fast_mode(session, version_href, prefix) if args.fast \
        else slow_mode(session, version_href, prefix)

    if not results:
        print(f"No matched files under {prefix} found in "
              f"{args.project} {args.version}. Verify scan-root path conventions "
              f"(paths are relative to the scan target).")
        return

    rows = []
    for comp in sorted(results):
        for p in sorted(results[comp]):
            rows.append((comp, p))

    print(f"Components with matched files under {prefix} "
          f"({len(results)} components, {len(rows)} files):\n")
    current = None
    for comp, p in rows:
        if comp != current:
            print(f"{comp}")
            current = comp
        print(f"    {p}")

    if args.csv:
        with open(args.csv, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["component", "matched_file_path"])
            w.writerows(rows)
        print(f"\nCSV written to {args.csv}")


if __name__ == "__main__":
    main()