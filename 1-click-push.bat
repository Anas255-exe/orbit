@echo off
cd /d "%~dp0"
set "PATH=%ProgramFiles%\Git\cmd;%ProgramFiles%\GitHub CLI;%LOCALAPPDATA%\Programs\Git\cmd;%PATH%"
echo === Sign in to GitHub (Anas255-exe) ===
echo Copy the one-time code shown below into the browser page that opens, then click Authorize.
echo.
gh auth status >/dev/null 2>/dev/null || (echo.| gh auth login --hostname github.com --web)
gh auth setup-git
echo.
call "%~dp0push-to-github.bat"
