@echo off
REM Pushes this folder to https://github.com/Anas255-exe/orbit and turns on the landing page (GitHub Pages from /docs).
cd /d "%~dp0"
set REPO=Anas255-exe/orbit
set "PATH=%ProgramFiles%\Git\cmd;%ProgramFiles%\GitHub CLI;%LOCALAPPDATA%\Programs\Git\cmd;%PATH%"
echo === Orbit: push to github.com/%REPO% ===
echo.

where git >nul 2>nul
if errorlevel 1 (
  echo [X] Git is not installed. Install it from https://git-scm.com/download/win and run this again.
  goto end
)

if not exist .git git init -b main
git config user.email >nul 2>nul || git config user.email "Anas255-exe@users.noreply.github.com"
git config user.name  >nul 2>nul || git config user.name "Anas255-exe"
git add -A
git update-index --chmod=+x mac/build.sh
git commit -m "Initial commit: Orbit app, landing page and launch film" >nul 2>nul
git branch -M main
git log --oneline -1

where gh >nul 2>nul
if errorlevel 1 goto nogh

echo.
echo --- GitHub CLI account ---
gh auth status
echo.
gh repo view %REPO% >nul 2>nul
if errorlevel 1 (
  gh repo create %REPO% --public --source=. --remote=origin --description "Mission control for your Claude Code sessions: a menu-bar app that shows which chats need you." --homepage "https://anas255-exe.github.io/orbit/"
) else (
  git remote get-url origin >nul 2>nul || git remote add origin https://github.com/%REPO%.git
)
git push -u origin main
echo.
echo --- Turning on GitHub Pages (landing page from /docs) ---
gh api -X POST repos/%REPO%/pages -f "source[branch]=main" -f "source[path]=/docs" >nul 2>nul && echo Pages enabled. || echo Pages already on, or could not be enabled (see Settings ^> Pages).
goto done

:nogh
echo.
echo [i] GitHub CLI (gh) not found. Using plain git.
echo     The repo must already exist at https://github.com/%REPO%
git remote get-url origin >nul 2>nul || git remote add origin https://github.com/%REPO%.git
git push -u origin main

:done
echo.
echo === Finished. Repo: https://github.com/%REPO%   Landing page: https://anas255-exe.github.io/orbit/ ===
:end
echo.
pause
