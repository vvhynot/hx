# hx installer (Windows): puts an `hx` command on PATH that runs this checkout's hx.py.
# Re-run safely at any time. Updates are just `git pull` in this directory.
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$bin = Join-Path $env:USERPROFILE ".local\bin"
New-Item -ItemType Directory -Force -Path $bin, (Join-Path $env:USERPROFILE ".hx") | Out-Null
$py = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $py) { $py = (Get-Command py -ErrorAction SilentlyContinue).Source }
if (-not $py) { Write-Error "Python 3.9+ is required"; exit 1 }
Set-Content -Encoding ASCII -Path (Join-Path $bin "hx.cmd") -Value "@`"$py`" `"$here\hx.py`" %*"
$cfg = Join-Path $env:USERPROFILE ".hx\config.json"
if (-not (Test-Path $cfg)) { Copy-Item (Join-Path $here "config.example.json") $cfg; "created $cfg" }
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($userPath -notlike "*$bin*") {
  [Environment]::SetEnvironmentVariable("Path", "$userPath;$bin", "User")
  "added $bin to PATH (open a new terminal)"
}
"hx -> $here\hx.py"
"next: hx auth add   (worker accounts)   /   hx up `"goal`"   (in a git repo)"
