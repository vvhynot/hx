#!/usr/bin/env python3
"""Install the hx "Decisions" block into the herdr desktop app on THIS computer.

    python install.py            # copy the mods, make the `hx-main` layout, switch to it
    python install.py --no-switch

It copies hx-inbox and hx-inbox-act into <app home>/mods and clones the shipped `main` layout as `hx-main`
with the block added above the Agents list. The app window must be open (the clone goes through it).
Run it again to update the mods; it never touches a layout that already has the block.
The app home is $HERDR_APP_HOME, else ~/.config/herdr-app. A herdr window on another computer reads that
computer's own files: clone this repo there and run the script there.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOME = Path(os.environ.get("HERDR_APP_HOME") or Path.home() / ".config" / "herdr-app")
MODS = ("hx-inbox", "hx-inbox-act", "hx-usage", "hx-screens", "hx-screens-view")
NO_SWITCH = "--no-switch" in sys.argv


def find(node, i):
    if node.get("id") == i:
        return node
    for c in node.get("children", []):
        r = find(c, i)
        if r:
            return r
    return None


def strip_act(node):
    """The app can leave the dialog behind as a docked block; drop any."""
    kept = []
    for c in node.get("children", []):
        if c.get("type") == "block" and (c.get("content") or {}).get("mod") == "hx-inbox-act":
            continue
        strip_act(c)
        kept.append(c)
    if "children" in node:
        node["children"] = kept


def main():
    if not HOME.is_dir():
        sys.exit(f"{HOME} not found: open the herdr app once first")
    for m in MODS:
        dst = HOME / "mods" / m
        dst.mkdir(parents=True, exist_ok=True)
        for f in ("main.js", "mod.json", "shot.py", "coralbricks.png"):
            if (HERE / m / f).exists():
                shutil.copyfile(HERE / m / f, dst / f)
        print("mod", m, "->", dst)

    layout = HOME / "layouts" / "hx-main.json"
    if not layout.exists():
        r = subprocess.run(["herdr-app", "do", "layout.clone", "--name", "main", "--as", "hx-main"],
                           capture_output=True, text=True)
        if r.returncode != 0 or not layout.exists():
            sys.exit("could not clone the layout (is the app window open?): " + (r.stderr or r.stdout).strip())
    d = json.loads(layout.read_text(encoding="utf-8-sig"))
    strip_act(d)
    col = find(d, "sidebar-lists")
    if col is None:
        sys.exit("the layout has no sidebar-lists node; add the block {\"mod\": \"hx-inbox\"} above agents by hand")
    ids = [c.get("id") for c in col["children"]]
    if "hx-inbox" not in ids:
        col["children"].insert(ids.index("agents"), {
            "id": "hx-inbox", "type": "block", "size": {"px": 132}, "min": 70, "content": {"mod": "hx-inbox"}})
    # Usage is its own always-visible column right of the Files / Changes panel, so clicking Files or Changes
    # (which switch that panel's stack and hide it) never takes the usage view away.
    body = find(d, "work-body")
    stack = find(d, "panel-body")
    if stack is not None:  # an earlier version put it in the Files / Changes stack
        stack["children"] = [c for c in stack["children"] if c.get("id") != "usage"]
        stack["active"] = "files"
    if body is not None and find(d, "right-col") is None:
        # Screens above Usage in one column on the right of the Files / Changes panel
        old = [c for c in body["children"] if c.get("id") in ("usage-panel", "screens-panel")]
        pos = next((k for k, c in enumerate(body["children"]) if c.get("id") == "usage-panel"), None)
        body["children"] = [c for c in body["children"] if c not in old]
        ids = [c.get("id") for c in body["children"]]
        at = pos if pos is not None else (ids.index("panel") + 1 if "panel" in ids else len(ids))
        body["children"].insert(at, {"id": "right-col", "type": "column", "size": {"px": 300}, "min": 200, "max": 700, "children": [
            {"id": "screens-panel", "type": "block", "content": {"mod": "hx-screens", "props": {"width": 272}}, "size": {"px": 190}, "min": 120, "max": 500},
            {"id": "usage-panel", "type": "block", "content": {"mod": "hx-usage"}, "size": {"weight": 1}}]})
    with open(layout, "w", encoding="utf-8", newline="\n") as f:
        json.dump(d, f, indent=2, ensure_ascii=False)
    print("layout", layout)
    if not NO_SWITCH:
        subprocess.run(["herdr-app", "do", "layout.switch", "--name", "hx-main"], capture_output=True, text=True)
    print("done: the Decisions block is above Agents, Screens above Usage in one column on the right (layout hx-main; Ctrl+Shift+L cycles layouts)")


if __name__ == "__main__":
    main()
