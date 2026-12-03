#!/usr/bin/env bash
# ============================================================================
#  YunSheng launcher for Linux / macOS
#  Usage:  ./start.sh          (or: bash start.sh)
#  Options: any argument is passed through to app.py
#  Env:    YS_NOVENV=1    never create .venv, install into current interpreter
# ============================================================================
set -u

cd "$(dirname "$0")" || exit 1

# UTF-8 everywhere: LANG=C / POSIX locale otherwise breaks CJK file names.
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

MIRROR="https://pypi.tuna.tsinghua.edu.cn/simple"

say() { printf '%s\n' "$*"; }
die() {
  say ""
  say "[ERROR] $*"
  if [ -t 0 ]; then
    printf 'Press Enter to close...'
    read -r _ || true
  fi
  exit 1
}

py_ok() { # $1 = executable
  "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null
}

# Where a venv keeps its interpreter: bin/python on POSIX, Scripts/python.exe on Windows
venv_py() {
  for p in ".venv/bin/python" ".venv/Scripts/python.exe"; do
    if [ -x "$p" ]; then
      printf '%s' "$p"
      return 0
    fi
  done
  return 1
}

# ---------------------------------------------------------------- interpreter
PY=""

# Prefer an existing venv: dependencies installed there are isolated from the
# system python, which matters on distros that block `pip install` (PEP 668).
if VENV_PY="$(venv_py)" && py_ok "$VENV_PY"; then
  PY="$VENV_PY"
  say "[1/3] interpreter: $("$PY" -V 2>&1)  (.venv)"
else
  for c in python3 python3.13 python3.12 python3.11 python3.10 python; do
    if command -v "$c" >/dev/null 2>&1 && py_ok "$c"; then
      PY="$c"
      break
    fi
  done
  if [ -z "$PY" ]; then
    say "[ERROR] Python 3.10 or newer not found."
    say "        Debian/Ubuntu: sudo apt install python3 python3-venv"
    say "        Fedora:        sudo dnf install python3"
    say "        macOS:         brew install python"
    exit 1
  fi
  say "[1/3] interpreter: $("$PY" -V 2>&1)  ($(command -v "$PY"))"
fi

# ---------------------------------------------------------------- dependencies
# Required vs optional: a failed pypinyin install must never block startup,
# it only affects how artist names are grouped.
REQ=""
OPT=""
# A fresh venv does NOT see packages installed in the system python, so after
# switching to .venv we must install the full required list -- not just REQ,
# which only lists what the *current* interpreter was missing.
ALL_REQ="requests mutagen qrcode pillow websocket-client"
need() { # $1 = import name, $2 = pip name, $3 = "opt" for optional
  "$PY" -c "import $1" >/dev/null 2>&1 && return 0
  if [ "${3:-}" = "opt" ]; then
    OPT="${OPT:+$OPT }$2"
  else
    REQ="${REQ:+$REQ }$2"
  fi
}
need requests requests
need mutagen mutagen
need qrcode qrcode
need PIL pillow
need websocket websocket-client
need pypinyin pypinyin opt

# Still missing after an install attempt?
missing_required() { # $1 = python executable
  _left=""
  for m in requests mutagen qrcode PIL websocket; do
    "$1" -c "import $m" >/dev/null 2>&1 || _left="$_left $m"
  done
  printf '%s' "$_left"
}

install_pkgs() { # $1 = python executable, $2 = space separated pip names
  # -q hides progress bars but keeps warnings/errors, so a slow first install
  # does not look frozen and a real failure is still readable.
  # shellcheck disable=SC2086
  "$1" -m pip install -q --disable-pip-version-check $2 && return 0
  say "      default index failed, retrying with Tsinghua mirror..."
  # shellcheck disable=SC2086
  "$1" -m pip install -q --disable-pip-version-check -i "$MIRROR" $2 && return 0
  return 1
}

if [ -n "$REQ" ]; then
  say "[2/3] installing: $REQ  (first run may take a minute)"
  if install_pkgs "$PY" "$REQ" && [ -z "$(missing_required "$PY")" ]; then
    say "      done."
  else
    # Most common cause: externally-managed-environment (PEP 668).
    if [ "${YS_NOVENV:-0}" = "1" ]; then
      die "pip install failed. Try manually:
       $PY -m pip install$REQ"
    fi
    say "      system pip refused or failed, creating .venv ..."
    if ! VENV_PY="$(venv_py)"; then
      "$PY" -m venv .venv || die "cannot create .venv. On Debian/Ubuntu run:
       sudo apt install python3-venv"
      VENV_PY="$(venv_py)" || die "venv created but its python is missing"
    fi
    PY="$VENV_PY"
    py_ok "$PY" || die ".venv python is older than 3.10, delete .venv and retry"
    say "      installing into .venv: $ALL_REQ"
    say "      (downloading, please wait)"
    install_pkgs "$PY" "$ALL_REQ" || die "install failed. Try manually:
       $PY -m pip install $ALL_REQ"
    [ -z "$(missing_required "$PY")" ] || die "still missing in .venv:
       $(missing_required "$PY")
       try: $PY -m pip install $ALL_REQ"
    say "      done (installed into .venv)."
  fi
else
  say "[2/3] dependencies: ok"
fi

if [ -n "$OPT" ]; then
  install_pkgs "$PY" "$OPT" >/dev/null 2>&1 || true
fi

if ! "$PY" -c "import pypinyin" >/dev/null 2>&1; then
  say "      note: pypinyin missing, artist grouping falls back to GB2312."
fi

# Optional: tkinter powers the "choose folder" dialog. Missing it is harmless,
# the settings dialog then asks you to paste a path instead.
if ! "$PY" -c "import tkinter" >/dev/null 2>&1; then
  say "      note: tkinter missing, the folder picker is disabled"
  say "            (Debian/Ubuntu: sudo apt install python3-tk)"
fi

# ---------------------------------------------------------------- run
say "[3/3] starting YunSheng ..."
if [ -z "${DISPLAY:-}" ] && [ -z "${WAYLAND_DISPLAY:-}" ] && [ "$(uname -s)" = "Linux" ]; then
  say "      no desktop detected, open the printed URL in a browser yourself."
fi
say ""
# Ctrl+C is handled inside app.py (KeyboardInterrupt) and exits 0.
"$PY" app.py "$@"
code=$?
if [ "$code" -ne 0 ]; then
  say ""
  say "[ERROR] YunSheng exited with code $code. See the message above."
  if [ -t 0 ]; then
    printf 'Press Enter to close...'
    read -r _ || true
  fi
fi
exit "$code"
