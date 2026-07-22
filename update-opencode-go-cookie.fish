#!/usr/bin/env fish
# Validate / refresh OpenCode Go credentials and set fish universal env vars:
#   OPENCODE_GO_AUTH_COOKIE
#   OPENCODE_GO_WORKSPACE_ID
#
# Usage:
#   ./update-opencode-go-cookie.fish              # validate env; Brave only if needed
#   ./update-opencode-go-cookie.fish --force      # always refresh from Brave
#   ./update-opencode-go-cookie.fish --validate   # check only, never touch Brave
#   ./update-opencode-go-cookie.fish --debug

set -l dir (dirname (status filename))
set -l extractor $dir/extract_opencode_cookie.py
set -l linux_py (command -v python3)

function __opencode_find_win_python
    if set -q OPENCODE_COOKIE_WIN_PYTHON; and test -f $OPENCODE_COOKIE_WIN_PYTHON
        echo $OPENCODE_COOKIE_WIN_PYTHON
        return 0
    end
    if set -q WIN_PYTHON; and test -f $WIN_PYTHON
        echo $WIN_PYTHON
        return 0
    end
    for p in /mnt/c/Users/*/AppData/Local/Programs/Python/Python*/python.exe
        if test -f $p
            echo $p
            return 0
        end
    end
    return 1
end

set -l win_py (__opencode_find_win_python)

set -l py_args
set -l print_only 0
for a in $argv
    switch $a
        case -h --help
            echo "Usage: "(status filename)" [--force] [--validate] [--print] [--debug] [--no-restart] [--no-start]"
            echo ""
            echo "Validates OPENCODE_GO_AUTH_COOKIE + OPENCODE_GO_WORKSPACE_ID against"
            echo "the live dashboard. Only opens Brave if credentials are missing/expired."
            echo ""
            echo "  --force, -f     Always refresh from Brave"
            echo "  --validate      Check current env only (exit 1 if invalid)"
            echo "  --print, -p     Print JSON result; do not set env vars"
            echo "  --debug, -d     Timestamped step timings on stderr"
            echo "  --no-restart    Do not relaunch Brave when CDP is unavailable"
            echo "  --no-start      Only use an existing CDP endpoint"
            exit 0
        case --force -f
            set -a py_args --force
        case --validate --validate-only
            set -a py_args --validate-only
        case --print -p
            set print_only 1
        case --debug -d
            set -a py_args --debug
        case --no-restart
            set -a py_args --no-restart
        case --no-start
            set -a py_args --no-start
        case --restart -r
            true
        case '--cdp-port=*'
            set -a py_args --cdp-port (string replace -- '--cdp-port=' '' $a)
        case '*'
            echo "Unknown option: $a" >&2
            exit 2
    end
end

if not test -f $extractor
    echo "missing $extractor" >&2
    exit 1
end

# Prefer Linux python for validation-only / fast path (no Brave).
# Windows python is used automatically by the extractor when CDP is required.
set -l runner $linux_py
if test -z "$runner"
    set runner $win_py
end
if test -z "$runner"
    echo "No python runner found (need python3 and/or Windows python.exe)" >&2
    exit 1
end

# Ensure current fish env is visible to the child
set -lx OPENCODE_GO_AUTH_COOKIE $OPENCODE_GO_AUTH_COOKIE
set -lx OPENCODE_GO_WORKSPACE_ID $OPENCODE_GO_WORKSPACE_ID
if test -n "$win_py"
    set -lx OPENCODE_COOKIE_WIN_PYTHON $win_py
end

set -l out ($runner $extractor $py_args)
set -l ec $status

if test $ec -ne 0 -o -z "$out"
    echo "Failed (exit $ec)." >&2
    exit $ec
end

if test $print_only -eq 1
    printf '%s\n' $out
    exit 0
end

if test -z "$linux_py"
    echo "python3 required to parse JSON result" >&2
    exit 1
end

set -l cookie (printf '%s\n' $out | $linux_py -c 'import sys,json; print(json.load(sys.stdin)["auth_cookie"])')
set -l ws (printf '%s\n' $out | $linux_py -c 'import sys,json; print(json.load(sys.stdin)["workspace_id"])')
set -l source (printf '%s\n' $out | $linux_py -c 'import sys,json; print(json.load(sys.stdin).get("source",""))')

if test -z "$cookie" -o -z "$ws"
    echo "Could not parse credentials from extractor output" >&2
    exit 1
end

set -l cookie_changed 0
set -l ws_changed 0
if test "$cookie" != "$OPENCODE_GO_AUTH_COOKIE"
    set -Ux OPENCODE_GO_AUTH_COOKIE $cookie
    set cookie_changed 1
end
if test "$ws" != "$OPENCODE_GO_WORKSPACE_ID"
    set -Ux OPENCODE_GO_WORKSPACE_ID $ws
    set ws_changed 1
end

if test $cookie_changed -eq 0 -a $ws_changed -eq 0
    echo "OK (source=$source) workspace=$ws cookie unchanged"
else
    echo "Updated (source=$source) workspace=$ws cookie_changed=$cookie_changed workspace_changed=$ws_changed"
end
