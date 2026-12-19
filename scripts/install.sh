#!/usr/bin/env bash
# install.sh — bootstrap the trend-radar-skill environment.
#
# Verifies python3 (>= 3.9), then installs requirements.txt into a local .venv
# inside the repo (or with --system-pip via pip --user) and checks imports.
# No system packages (ffmpeg etc.) are required.
#
# Usage:
#   bash scripts/install.sh              # recommended: create/update .venv
#   bash scripts/install.sh --system-pip # install with python3 -m pip --user
#   bash scripts/install.sh --skip-python-deps
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REQUIREMENTS="$SCRIPT_DIR/requirements.txt"
VENV_DIR="$REPO_DIR/.venv"

MODE="venv"
for arg in "$@"; do
  case "$arg" in
    --system-pip) MODE="system" ;;
    --skip-python-deps) MODE="skip" ;;
    -h|--help)
      sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "[install] unknown option: $arg (try --help)" >&2
      exit 2
      ;;
  esac
done

info() { printf '[install] %s\n' "$*"; }
fail() { printf '[install] ERROR: %s\n' "$*" >&2; exit 1; }

# --------------------------------------------------------------------------- #
# 1. python3
# --------------------------------------------------------------------------- #
command -v python3 >/dev/null 2>&1 || fail "python3 not found. Install Python 3.9+ first."
PY_VERSION="$(python3 -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])')"
if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)'; then
  fail "Python 3.9+ is required (found $PY_VERSION)."
fi
info "python3 $PY_VERSION found"

# --------------------------------------------------------------------------- #
# 2. Python dependencies
# --------------------------------------------------------------------------- #
if [ "$MODE" = "skip" ]; then
  info "skipping Python dependency install (--skip-python-deps)"
  exit 0
fi

if [ "$MODE" = "venv" ]; then
  if [ ! -x "$VENV_DIR/bin/python" ]; then
    info "creating virtual environment at $VENV_DIR"
    if ! python3 -m venv "$VENV_DIR"; then
      fail "could not create a venv. On Debian/Ubuntu run: sudo apt-get install -y python3-venv"
    fi
  else
    info "reusing virtual environment at $VENV_DIR"
  fi
  PY="$VENV_DIR/bin/python"
  info "upgrading pip inside the venv …"
  "$PY" -m pip install --quiet --upgrade pip
  info "installing requirements.txt (feedparser, beautifulsoup4, requests, Pillow) …"
  if ! "$PY" -m pip install --quiet -r "$REQUIREMENTS"; then
    fail "pip install failed. Check your network connection and re-run: bash scripts/install.sh"
  fi
else
  PY="python3"
  info "installing requirements.txt with pip --user …"
  if ! python3 -m pip install --user --quiet -r "$REQUIREMENTS"; then
    fail "pip install --user failed. Try the default venv mode: bash scripts/install.sh"
  fi
fi

# --------------------------------------------------------------------------- #
# 3. Verify imports
# --------------------------------------------------------------------------- #
info "verifying imports …"
"$PY" - <<'PYEOF'
import sys
try:
    import feedparser
    import bs4
    import requests
    import PIL
except Exception as exc:  # pragma: no cover
    print(f"[install] ERROR: dependency import failed: {exc}", file=sys.stderr)
    raise SystemExit(1)
print(f"[install] feedparser {feedparser.__version__}")
print(f"[install] bs4        {bs4.__version__}")
print(f"[install] requests   {requests.__version__}")
print(f"[install] Pillow     {PIL.__version__}")
PYEOF

# Make helper scripts executable when the checkout allows it.
chmod +x "$SCRIPT_DIR"/*.py "$SCRIPT_DIR/install.sh" 2>/dev/null || true

echo ""
info "Installed successfully."
if [ "$MODE" = "venv" ]; then
  cat <<EOF

Use the venv Python directly, or activate it first:

  cd "$REPO_DIR"
  source .venv/bin/activate
  python scripts/fetch_trends.py --help
  python scripts/watch_diff.py --help
  python scripts/render_card.py --help

Quick start (no config needed — falls back to examples/sources.example.json):
  python scripts/fetch_trends.py -o out/trends.json
  python scripts/watch_diff.py --current out/trends.json
  python scripts/render_card.py out/trends.json -o out/trends_card.png
EOF
else
  echo ""
  echo "Make sure your user site bin directory is on PATH, then run:"
  echo "  python3 scripts/fetch_trends.py --help"
fi

info "Note: RSSHub's public instance rsshub.app is often rate-limited; pass --rsshub-url with your own or a community mirror if those sources fail."
