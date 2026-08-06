# bd_usr_matches.py — Black Duck Matched-File Path Report

Identifies which components in a Black Duck project version BOM have **matched
files under a given folder** (default: `/usr/`), using the Black Duck REST API.
Typical use case: analyzing a filesystem/firmware/container image scan to see
which open-source components were detected from files installed under a
specific directory tree.

## How it works

The script authenticates, resolves the project and version by name, then walks
the BOM's matched-file data and filters file paths client-side by folder
prefix. Client-side filtering is required: the Black Duck API's matched-file
endpoints support pagination and sorting, but **no server-side path filter**.

Two modes are available:

| Mode | Endpoint(s) used | Trade-off |
|---|---|---|
| default | `GET .../components`, then each entry's `matched-files` link | One API call per BOM component (plus pagination), but uses the explicit `filePath.path` field and gives an unambiguous component-to-file mapping. |
| `--fast` | Single paginated walk of `GET .../versions/{id}/matched-files` | Far fewer API calls on large BOMs; the file path is parsed out of the `uri` field, whose exact format can vary by scan type — spot-check the output once per server. |

## Requirements

- Python 3.8+
- `requests`
- Network access to your Black Duck server and a user API token with read
  access to the target project

On macOS with Homebrew Python, `pip3 install requests` fails with
`externally-managed-environment` (PEP 668). Use a virtual environment:

```bash
python3 -m venv ~/venvs/blackduck
source ~/venvs/blackduck/bin/activate
pip install requests
```

## Configuration

Set two environment variables:

```bash
export BLACKDUCK_URL=https://blackduck.example.com
export BLACKDUCK_API_TOKEN=<your API token>
```

The API token is generated in the Black Duck UI under your user profile
(**My Access Tokens**). The script exchanges it for a bearer token via
`POST /api/tokens/authenticate` on each run.

To change the default target folder, edit the `TARGET_FOLDER` variable near
the top of the script (accepts `usr`, `usr/lib`, `opt/vendor`, etc.), or
override it per run with `--folder`.

## Usage

```bash
python3 bd_usr_matches.py --project "Small Demo Main" --version "1.0_latest"
```

With options:

```bash
python3 bd_usr_matches.py \
  --project "Small Demo Main" \
  --version "1.0_latest" \
  --folder usr \
  --fast \
  --csv usr_matches.csv
```

| Option | Description |
|---|---|
| `--project` | Project name (exact match, quoted if it contains spaces). Required. |
| `--version` | Project version name (exact match). Required. |
| `--folder` | Folder to match matched-file paths under. Default: value of `TARGET_FOLDER` (`usr`). Leading/trailing slashes optional; matching is anchored at the path root, so `usr` matches `/usr/lib/libfoo.so` but not `/opt/chroot/usr/...`. |
| `--fast` | Use the single BOM-level matched-files walk (see table above). |
| `--csv FILE` | Also write results as CSV with columns `component, matched_file_path`. |
| `--insecure` | Skip TLS certificate verification (self-signed test servers only). |

## Output

Console output groups matched file paths by component:

```
Components with matched files under /usr/ (3 components, 17 files):

busybox 1.36.1
    /usr/bin/busybox
openssl 3.0.13
    /usr/lib/libcrypto.so.3
    /usr/lib/libssl.so.3
...
```

In `--fast` mode, components are identified by their API resource URL rather
than name/version (the BOM-level representation links to the component rather
than embedding its name).

## Caveats and interpretation

- **Paths are relative to the scan root.** Whether `/usr/...` appears in a
  file path depends on how the signature scan was invoked. If the scanner was
  pointed directly at `/usr`, the prefix will not appear at all. Spot-check a
  few raw paths before trusting an empty result.
- **Only file-evidence matches carry paths.** Components identified purely
  through package-manager/detector evidence (e.g. `FILE_DEPENDENCY` match
  types) map to manifest files, not installed locations. Absence of a `/usr/`
  match is not proof a component's artifacts are absent from `/usr`.
- **Archive paths.** Composite paths using `#`/`!` archive delimiters are
  normalized before matching (outermost path is used).

## Troubleshooting

- **HTTP 406 "Cannot generate acceptable response content"** — the request's
  `Accept` header doesn't match the endpoint's media type. Black Duck
  negotiates content per resource family; this script sends
  `project-detail-7+json` for projects, `project-detail-5+json` for versions,
  and `bill-of-materials-6+json` for BOM/matched-file endpoints. If your
  server version rejects one of these, adjust the `*_MEDIA_TYPE` constants at
  the top of the script to a version your server advertises.
- **HTTP 401** — API token invalid, expired, or the bearer exchange failed.
- **`Project not found` / `Version not found`** — names are matched exactly
  (case-sensitive). Check for trailing spaces in the UI.
- **Zero results on a project with known signature matches** — run once with
  `--fast` and inspect raw `uri` values to confirm the path convention on your
  server, then adjust `--folder` (or the prefix-matching logic) accordingly.
- **Slow on large BOMs** — use `--fast`, or raise `PAGE_SIZE` in the script
  (default 100).

## Files

- `bd_usr_matches.py` — the script
- `README.md` — this file
