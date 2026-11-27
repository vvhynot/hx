#!/bin/sh
# hx installer (macOS / Linux): links ~/.local/bin/hx to this checkout and prepares ~/.hx.
# Re-run safely at any time. Updates are just `git pull` in this directory.
set -e
here=$(cd "$(dirname "$0")" && pwd)
chmod +x "$here/hx.py"
mkdir -p "$HOME/.local/bin" "$HOME/.hx"
ln -sf "$here/hx.py" "$HOME/.local/bin/hx"
# an older install kept its own copy here; point it at this checkout too
if [ -e "$HOME/.hx/src/hx.py" ] && [ ! -L "$HOME/.hx/src/hx.py" ]; then
  mv "$HOME/.hx/src/hx.py" "$HOME/.hx/src/hx.py.old"
fi
mkdir -p "$HOME/.hx/src" && ln -sf "$here/hx.py" "$HOME/.hx/src/hx.py"
if [ ! -f "$HOME/.hx/config.json" ]; then
  cp "$here/config.example.json" "$HOME/.hx/config.json"
  echo "created ~/.hx/config.json from config.example.json"
fi
echo "hx → $here/hx.py"
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "add ~/.local/bin to your PATH";; esac
for b in git herdr claude gh; do command -v "$b" >/dev/null 2>&1 || echo "missing: $b"; done
echo "next: hx auth add   (worker accounts)   ·   hx up \"goal\"   (in a git repo)"
