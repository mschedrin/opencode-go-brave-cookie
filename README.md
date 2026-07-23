# opencode-go-brave-cookie

Refresh **OpenCode Go** credentials used by quota/usage tools from **Brave** on Windows, driven from a Fish shell in WSL:

| Variable | Meaning |
| --- | --- |
| `OPENCODE_GO_AUTH_COOKIE` | `auth` cookie from `opencode.ai` (value starts with `Fe26.2`) |
| `OPENCODE_GO_WORKSPACE_ID` | Workspace id from `/workspace/<id>/go` (e.g. `wrk_…`) |

The tool validates the current pair against the live dashboard and **only opens Brave** when credentials are missing or expired.

When a refresh is required, Brave exposes the live `auth` cookie through the **Chrome DevTools Protocol (CDP)**. The scripts do not bypass or reimplement Brave’s v20 app-bound cookie encryption.

## Requirements

- WSL on Windows
- Fish shell
- `python3` in WSL
- Windows Python 3 (for CDP when a refresh is required)
- Brave Browser in a standard Windows install path
- An authenticated `opencode.ai` session in Brave
- An OpenCode Go workspace

Optional but recommended: start Brave with a permanent debug port so restarts are rare:

```text
--remote-debugging-port=9222
```

## Installation

```fish
git clone https://github.com/mschedrin/opencode-go-brave-cookie.git
cd opencode-go-brave-cookie
chmod +x update-opencode-go-cookie.fish extract_opencode_cookie.py
```

Point `OPENCODE_COOKIE_WIN_PYTHON` at your Windows `python.exe` if auto-discovery fails:

```fish
set -Ux OPENCODE_COOKIE_WIN_PYTHON /mnt/c/Users/<you>/AppData/Local/Programs/Python/Python3xx/python.exe
```

## Usage

```fish
# Validate current env; refresh from Brave only if needed
./update-opencode-go-cookie.fish

# Always pull fresh values from Brave
./update-opencode-go-cookie.fish --force

# Check only (exit 1 if invalid); never touch Brave
./update-opencode-go-cookie.fish --validate

# Timestamped step timings on stderr
./update-opencode-go-cookie.fish --debug

# Print JSON only (do not set fish universal vars)
./update-opencode-go-cookie.fish --print
```

Successful runs set **fish universal exported** variables (`set -Ux`), which persist across new terminals:

- `OPENCODE_GO_AUTH_COOKIE`
- `OPENCODE_GO_WORKSPACE_ID`

Sourcing is optional; direct execution updates universal variables. If an existing global in the parent shell shadows them, restart the shell or `source` the script.

### Python CLI

```bash
python3 extract_opencode_cookie.py            # JSON on stdout
python3 extract_opencode_cookie.py --force
python3 extract_opencode_cookie.py --validate-only
python3 extract_opencode_cookie.py --debug
```

Stdout is a single JSON object:

```json
{
  "auth_cookie": "Fe26.2**…",
  "workspace_id": "wrk_…",
  "source": "env",
  "updated": false
}
```

`source` is `env` when existing credentials validated, or `brave` after a CDP refresh.

## Behavior

Validation requests the OpenCode Go dashboard with the current cookie and workspace id. It only succeeds when the response still looks like an authenticated Go usage page (SSR markers such as `monthlyUsage` / `rollingUsage`).

| Browser state | Valid credentials | Invalid or missing credentials |
| --- | --- | --- |
| Brave running **without** CDP | No browser changes | Graceful stop → restart with CDP + `--restore-last-session`; leaves Brave running |
| Brave running **with** CDP | No browser changes | Reuses the existing CDP port (no restart) |
| Brave closed | Remains closed | Starts Brave with CDP + session restore; leaves it running |

Workspace id is discovered from authenticated HTML at `https://opencode.ai/go` after a fresh cookie is obtained. The refreshed pair is validated before the fish wrapper updates either variable.

## Security

- Prefer not to print cookie values; use `--print` only when you need the JSON payload.
- Existing credentials are forwarded from WSL to Windows Python through `WSLENV`, not long-lived temp files.
- Dashboard validation uses HTTPS against `opencode.ai` only.
- CDP listens on localhost (default port `9222`).
- The scripts never copy or decrypt the on-disk Brave cookie database.
- No credentials, browser data, or generated env files belong in this repository.

Fish universal variables are persisted locally (typically `~/.config/fish/fish_variables`). Treat that file as sensitive.

If the script starts or restarts Brave with CDP, that instance may remain open with a localhost debug port. Close and reopen Brave normally when you no longer need CDP.

## Verification

The implementation was exercised against a real Windows Brave profile in all six state combinations. After every successful refresh, the resulting cookie/workspace pair was checked with the installed OpenCode Go quota scraper (`@slkiser/opencode-quota` → `queryOpenCodeGoQuota`), which must return `success: true` with rolling/weekly/monthly windows.

| Brave state | Credentials | Expected result | Result |
| --- | --- | --- | --- |
| Running without CDP | Valid | Browser PID unchanged; CDP remains disabled | PASS |
| Running without CDP | Invalid | Browser restarts with CDP; session restore requested; quota parse OK | PASS |
| Running with CDP | Valid | Browser PID unchanged; CDP remains enabled | PASS |
| Running with CDP | Invalid | Existing CDP reused (no restart); quota parse OK | PASS |
| Closed | Valid | Browser remains closed | PASS |
| Closed | Invalid | Brave starts with CDP and remains running; quota parse OK | PASS |

Notes from the matrix:

- Valid-credential paths never touch the browser (fast path is a single HTTPS dashboard check).
- Unlike a headless “start → scrape → quit” design, this tool leaves Brave running after a closed-browser refresh so the desktop session stays usable.
- When CDP is already enabled, an invalid-cookie refresh does **not** force another browser restart.

## Troubleshooting

### Credential refresh cannot find the cookie

Confirm Brave is signed in to `https://opencode.ai` and the profile has an `auth` cookie.

### Workspace discovery fails

Open the Go dashboard once in Brave:

```text
https://opencode.ai/workspace/wrk_.../go
```

Then run the fish script again.

### Windows Python not found

```fish
set -Ux OPENCODE_COOKIE_WIN_PYTHON /mnt/c/Users/<you>/AppData/Local/Programs/Python/Python3xx/python.exe
```

### Brave does not restore the expected tabs

The script passes `--restore-last-session` (and `--hide-crash-restore-bubble`) when it relaunches Brave. Brave’s own session/startup settings still control the final tab set.

### OpenCode still sees an older value

Run or source the script in the shell that launches OpenCode, then confirm both variables exist without printing secrets:

```fish
set -q OPENCODE_GO_AUTH_COOKIE; and echo 'Auth cookie is set'
set -q OPENCODE_GO_WORKSPACE_ID; and echo 'Workspace ID is set'
```

## Attribution

This project was written with **Grok 4.5** (xAI), used via [OpenCode](https://opencode.ai), under the direction and verification of the repository owner.

## License

MIT — see [LICENSE](LICENSE).
