#!/usr/bin/env python3
"""Take one screenshot of this computer and of every machine hc is connected to; print JSON.
usage: shot.py <out dir>   -> [{"name","path","error"}]   (small JPEGs; names rotate so the app never shows a cached one)"""
import base64, json, os, subprocess, sys, time, glob, socket

OUT = sys.argv[1]
FULL = sys.argv[sys.argv.index("--full") + 1] if "--full" in sys.argv else None  # one machine, big and sharp, for the zoom view
os.makedirs(OUT, exist_ok=True)
for old in glob.glob(os.path.join(OUT, "*-[0-9][0-9][0-9][0-9][0-9][0-9]*.jpg")) + glob.glob(os.path.join(OUT, "*.tmp")):  # leftovers of older versions
    try:
        os.remove(old)
    except OSError:
        pass
WIDTH = 1920 if FULL else 720
QUALITY = 82 if FULL else 55
WIN_PS = r"""
Add-Type -AssemblyName System.Drawing,System.Windows.Forms
Add-Type 'using System.Runtime.InteropServices; public class D{[DllImport("user32.dll")]public static extern bool SetProcessDPIAware();}'
[D]::SetProcessDPIAware() | Out-Null
$b=[System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$s=New-Object System.Drawing.Bitmap $b.Width,$b.Height
$g=[System.Drawing.Graphics]::FromImage($s); $g.CopyFromScreen($b.Location,[System.Drawing.Point]::Empty,$b.Size)
$h=[int]($b.Height*%d/$b.Width)
$t=New-Object System.Drawing.Bitmap %d,$h
$g2=[System.Drawing.Graphics]::FromImage($t); $g2.InterpolationMode='HighQualityBicubic'; $g2.DrawImage($s,0,0,%d,$h)
$enc=[System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders()|?{$_.MimeType -eq 'image/jpeg'}
$p=New-Object System.Drawing.Imaging.EncoderParameters 1
$p.Param[0]=New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality,[long]%d)
$m=New-Object System.IO.MemoryStream; $t.Save($m,$enc,$p)
[Convert]::ToBase64String($m.ToArray())
""" % (WIDTH, WIDTH, WIDTH, QUALITY)
MAC_SH = ("f=$(mktemp /tmp/hxs.XXXXXX); screencapture -x -t jpg \"$f\" && sips -Z %d -s formatOptions %d \"$f\" >/dev/null 2>&1; base64 < \"$f\" | tr -d '\n'; rm -f \"$f\"" % (WIDTH, QUALITY))


def run(cmd, timeout=40):
    r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    return r.stdout.decode("utf-8", "replace").strip()


def b64_of(out):
    # hc wraps the command's output; find the longest base64 run
    best = ""
    for tok in out.replace('"', " ").replace("\n", " ").split():
        if len(tok) > len(best):
            best = tok
    return best


def local():
    if os.name == "nt":
        enc = base64.b64encode(WIN_PS.encode("utf-16-le")).decode()
        return run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc])
    return run(["sh", "-c", MAC_SH])


def remote(name):
    # which OS? ask for uname; Windows machines have no `uname` via sh
    probe = run(["hc", "exec", "--on", name, "uname"], 20)
    if "Darwin" in probe:
        return b64_of(run(["hc", "exec", "--on", name, "sh", "-c", MAC_SH]))
    enc = base64.b64encode(WIN_PS.encode("utf-16-le")).decode()
    return b64_of(run(["hc", "exec", "--on", name, "powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc]))


def jpeg_size(b):
    i = 2
    while i + 9 < len(b):
        if b[i] != 0xFF:
            i += 1
            continue
        m = b[i + 1]
        if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
            return int.from_bytes(b[i + 7:i + 9], "big"), int.from_bytes(b[i + 5:i + 7], "big")
        i += 2 + int.from_bytes(b[i + 2:i + 4], "big")
    return 16, 9


def save(name, data, seq):
    """One file per machine, replaced in place. It lives under mods/ because the app reloads an image there when
    the file changes (elsewhere it keeps showing the first copy it read); not in mods/hx-screens itself, which
    would reload this mod on every capture."""
    kind = "-full" if FULL else ""
    p = os.path.join(OUT, f"{name}{kind}.jpg")
    raw = base64.b64decode(data)
    tmp = p + ".tmp"
    with open(tmp, "wb") as f:
        f.write(raw)
    os.replace(tmp, p)
    for i in (0, 1):  # the two-file scheme this replaced
        try:
            os.remove(os.path.join(OUT, f"{name}{kind}-{i}.jpg"))
        except OSError:
            pass
    return p, jpeg_size(raw)


def main():
    seq = int(time.time())
    res = []
    me = socket.gethostname().split(".")[0]
    jobs = []  # only the other computers; this one is right here
    try:
        ms = json.loads(run(["hc", "machine", "ls", "--json"], 15) or "{}").get("machines", [])
        for m in ms:
            if m.get("state") == "connected" and (not FULL or m["name"] == FULL):
                jobs.append((m["name"], (lambda n=m["name"]: remote(n))))
    except Exception:
        pass
    for name, fn in jobs:
        try:
            data = fn()
            if len(data) < 500:
                raise RuntimeError("no image: " + data[:80])
            p, (w, h) = save(name, data, seq)
            res.append({"name": name, "path": p, "w": w, "h": h, "error": None})
        except Exception as e:
            res.append({"name": name, "path": None, "error": str(e)[:100]})
    print(json.dumps(res))


main()
