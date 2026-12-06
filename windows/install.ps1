# Installs Orbit for Windows: copies the app to %LOCALAPPDATA%\Orbit\app, adds a Start menu shortcut
# (orbit.pyw registers Ctrl+Alt+O to open it), optionally starts the server at sign-in, then opens Orbit.
#   powershell -ExecutionPolicy Bypass -File windows\install.ps1            install and open
#   powershell -ExecutionPolicy Bypass -File windows\install.ps1 -Startup   also start Orbit when you sign in
#   powershell -ExecutionPolicy Bypass -File windows\install.ps1 -Uninstall remove the app and shortcuts (keeps your tasks)
param([switch]$Startup, [switch]$Uninstall, [switch]$NoLaunch, [string]$Python)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Dest = Join-Path $env:LOCALAPPDATA "Orbit\app"
$StartMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Orbit.lnk"
$StartupLnk = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup\Orbit.lnk"

if ($Uninstall) {
  Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -like "*$Dest*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
  Remove-Item $StartMenu, $StartupLnk -ErrorAction SilentlyContinue
  Remove-Item $Dest -Recurse -Force -ErrorAction SilentlyContinue
  Write-Host "Orbit removed. Your tasks are still in $env:APPDATA\Orbit (delete that folder to remove them too)."
  exit 0
}

# Python 3.9+ (a real install, not the Microsoft Store placeholder)
$py = if ($Python -and (Test-Path $Python)) { $Python } else { $null }
foreach ($c in "py -3", "python", "python3") {
  if ($py) { break }
  try {
    $p = $c.Split(" "); $extra = @($p | Select-Object -Skip 1)
    $exe = & $p[0] @extra -c "import sys; assert sys.version_info >= (3, 9); print(sys.executable)" 2>$null
    if ($LASTEXITCODE -eq 0 -and $exe -and (Test-Path $exe)) { $py = $exe.Trim(); break }
  } catch {}
}
if (-not $py) {  # just installed by winget, PATH not refreshed in this window yet
  $d = Get-ChildItem (Join-Path $env:LOCALAPPDATA "Programs\Python") -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending | Select-Object -First 1
  if ($d -and (Test-Path (Join-Path $d.FullName "python.exe"))) { $py = Join-Path $d.FullName "python.exe" }
}
if (-not $py) {
  Write-Host "Orbit needs Python 3.9 or newer. Install it, open a new terminal, and run this again:"
  Write-Host "  winget install -e --id Python.Python.3.12"
  exit 1
}
$pyw = Join-Path (Split-Path $py) "pythonw.exe"
if (-not (Test-Path $pyw)) { $pyw = $py }

# stop a running copy so its files can be replaced
Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -like "*$Dest*" } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

New-Item -ItemType Directory -Force $Dest | Out-Null
Copy-Item (Join-Path $Root "server.py"), (Join-Path $Root "index.html"), (Join-Path $Root "space.html"), (Join-Path $PSScriptRoot "orbit.pyw") $Dest -Force
Copy-Item (Join-Path $Root "vendor") $Dest -Recurse -Force

# icon from mac/icon.png
$ico = Join-Path $Dest "orbit.ico"
try {
  Add-Type -AssemblyName System.Drawing
  $png = [System.Drawing.Bitmap]::new((Join-Path $Root "mac\icon.png"))
  $bmp = [System.Drawing.Bitmap]::new($png, 64, 64)
  $icon = [System.Drawing.Icon]::FromHandle($bmp.GetHicon())
  $fs = [System.IO.File]::Create($ico); $icon.Save($fs); $fs.Close(); $png.Dispose(); $bmp.Dispose()
} catch { $ico = $null }

function New-Shortcut($Path, $ArgsLine, $Hotkey) {
  $s = (New-Object -ComObject WScript.Shell).CreateShortcut($Path)
  $s.TargetPath = $pyw
  $s.Arguments = $ArgsLine
  $s.WorkingDirectory = $Dest
  $s.Description = "Orbit: every task, every agent, one calm desk"
  if ($ico) { $s.IconLocation = $ico }
  if ($Hotkey) { $s.Hotkey = $Hotkey }
  $s.Save()
}
New-Shortcut $StartMenu "`"$Dest\orbit.pyw`"" $null   # Ctrl+Alt+O is registered by orbit.pyw itself (shortcut hotkeys are unreliable)
if ($Startup) { New-Shortcut $StartupLnk "`"$Dest\orbit.pyw`" --background" $null }

Write-Host "Installed Orbit to $Dest"
$hk = Join-Path $env:APPDATA "Orbit\hotkey.txt"
Remove-Item $hk -ErrorAction SilentlyContinue
if (-not $NoLaunch) {
  Start-Process $pyw -ArgumentList "`"$Dest\orbit.pyw`"" -WorkingDirectory $Dest
  for ($i = 0; $i -lt 40 -and -not (Test-Path $hk); $i++) { Start-Sleep -Milliseconds 250 }
}
$key = if (Test-Path $hk) { (Get-Content $hk -Raw).Trim() } else { "" }
if ($key) { Write-Host "Open it from the Start menu (search 'Orbit') or press $key from anywhere." }
else { Write-Host "Open it from the Start menu (search 'Orbit')." }
