# One-line Orbit install for Windows. No Git needed. Paste into PowerShell:
#   irm https://raw.githubusercontent.com/Anas255-exe/orbit/main/windows/get.ps1 | iex
# Downloads Orbit into %LOCALAPPDATA%\Orbit\src, installs Python 3.12 with winget if it's missing (asks first),
# then runs windows\install.ps1: Start menu shortcut, a global shortcut, and opens Orbit.
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # Invoke-WebRequest is much faster without the progress bar
$Repo = "https://github.com/Anas255-exe/orbit"
$Base = Join-Path $env:LOCALAPPDATA "Orbit"
$Src = Join-Path $Base "src"

function Find-Python {
  foreach ($c in "py -3", "python", "python3") {
    try {
      $p = $c.Split(" "); $extra = @($p | Select-Object -Skip 1)
      $exe = & $p[0] @extra -c "import sys; assert sys.version_info >= (3, 9); print(sys.executable)" 2>$null
      if ($LASTEXITCODE -eq 0 -and $exe -and (Test-Path $exe.Trim())) { return $exe.Trim() }
    } catch {}
  }
  foreach ($d in Get-ChildItem (Join-Path $env:LOCALAPPDATA "Programs\Python") -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending) {
    $exe = Join-Path $d.FullName "python.exe"; if (Test-Path $exe) { return $exe }
  }
  return $null
}

Write-Host ""
Write-Host "  orbit  -  every task, every agent, one calm desk" -ForegroundColor Green
Write-Host ""

# 1. Python
$py = Find-Python
if (-not $py) {
  if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
    Write-Host "Orbit needs Python 3.9+. Get it from https://www.python.org/downloads/ and run this line again."; return
  }
  $ans = Read-Host "Orbit needs Python, which isn't installed. Install Python 3.12 now with winget? [Y/n]"
  if ($ans -and $ans -notmatch '^(y|yes)$') { Write-Host "Okay, nothing was changed."; return }
  winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements --silent
  $py = Find-Python
  if (-not $py) { Write-Host "Python was installed, but this window can't see it yet. Open a new PowerShell window and run the line again."; return }
}
Write-Host "Python: $py"

# 2. Download Orbit (the latest release's orbit.zip, or a zip of main if there's no release yet; no Git needed)
$zip = Join-Path $env:TEMP "orbit-main.zip"
$tmp = Join-Path $env:TEMP "orbit-main"
Write-Host "Downloading Orbit..."
try { Invoke-WebRequest "$Repo/releases/latest/download/orbit.zip" -OutFile $zip -UseBasicParsing }
catch { Invoke-WebRequest "$Repo/archive/refs/heads/main.zip" -OutFile $zip -UseBasicParsing }
Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
Expand-Archive $zip $tmp -Force
New-Item -ItemType Directory -Force $Base | Out-Null
Remove-Item $Src -Recurse -Force -ErrorAction SilentlyContinue
Move-Item (Get-ChildItem $tmp -Directory | Select-Object -First 1).FullName $Src
Remove-Item $zip, $tmp -Recurse -Force -ErrorAction SilentlyContinue

# 3. Install: shortcut, hotkey, open
# (a separate powershell: the default execution policy blocks running a downloaded .ps1 directly; irm | iex isn't affected)
powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Src "windows\install.ps1") -Python $py
