# opencode-go-brave-cookie

Refresh **OpenCode Go** credentials used by quota/usage tools:

| Variable | Meaning |
| --- | --- |
| `OPENCODE_GO_AUTH_COOKIE` | `auth` cookie from `opencode.ai` (value starts with `Fe26.2`) |
| `OPENCODE_GO_WORKSPACE_ID` | Workspace id from `/workspace/<id>/go` (e.g. `wrk_…`) |

The fish wrapper validates the current env against the live dashboard and **only opens Brave** when credentials are missing or expired.

## Why Brave / CDP?

Modern Brave encrypts cookies with **v20 app-bound encryption**, so reading the on-disk cookie DB is not practical. Instead, when a refresh is needed, the tool talks to Brave over the **Chrome DevTools Protocol (CDP)** and reads the live `auth` cookie. The workspace id is then discovered from `https://opencode.ai/go` using that cookie.

## Requirements

- **WSL** (or Linux) with `python3` and [fish](https://fishshell.com/)
- **Windows** Brave browser, logged into [opencode.ai](https://opencode.ai)
- **Windows Python 3** (for CDP when a refresh is required)
- Optional but recommended: start Brave with a permanent debug port so restarts are rare:

  ```text
  --remote-debugging-port=9222
  ```

  Add that flag to your Brave shortcut / launch command.

## Install

```fish
git clone https://github.com/mschedrin/opencode-go-brave-cookie.git
cd opencode-go-brave-cookie
chmod +x update-opencode-go-cookie.fish extract_opencode_cookie.py
```

Point `OPENCODE_COOKIE_WIN_PYTHON` at your Windows `python.exe` if auto-discovery fails:

```fish
set -Ux OPENCODE_COOKIE_WIN_PYTHON /mnt/c/Users/<you>/AppData/Local/Programs/Python/Python314/python.exe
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

### Python CLI (advanced)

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

## How validation works

1. `GET https://opencode.ai/workspace/<OPENCODE_GO_WORKSPACE_ID>/go`  
   with header `Cookie: auth=<OPENCODE_GO_AUTH_COOKIE>`
2. Success requires HTTP 200, no login redirect, and dashboard SSR markers such as `monthlyUsage` / `rollingUsage`.
3. If the workspace id is missing but the cookie is still good, it is recovered from `https://opencode.ai/go`.

## Security notes

- The `auth` cookie is a **live session secret**. Do not commit it, paste it into issues, or share debug logs that print it.
- Enabling `--remote-debugging-port` lets **any local process** attach to Brave and read the session. Prefer localhost-only use on a personal machine.
- This tool only talks to `opencode.ai` and your local Brave CDP port. It does not send credentials to third parties.

## Unofficial / unsupported

OpenCode does not publish a stable public “usage” API for Go plan limits today; many tools scrape the dashboard with the same cookie + workspace pair. This project automates obtaining those values from your browser. Behavior may break if `opencode.ai` changes auth or page structure.

## Attribution

This project was written with **Grok 4.5** (xAI), used via [OpenCode](https://opencode.ai).

## License

MIT — see [LICENSE](LICENSE).
