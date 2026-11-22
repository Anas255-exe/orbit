@echo off
REM Installs Git + GitHub CLI with winget, signs in to GitHub, then runs push-to-github.bat
cd /d "%~dp0"
echo === Step 1/3: Installing Git and GitHub CLI ===
where winget >nul 2>nul
if errorlevel 1 (
  echo [X] winget not found. Install "App Installer" from the Microsoft Store, then run this again.
  goto end
)
winget install --id Git.Git -e --source winget --accept-source-agreements --accept-package-agreements
winget install --id GitHub.cli -e --source winget --accept-source-agreements --accept-package-agreements

set "PATH=%ProgramFiles%\Git\cmd;%ProgramFiles%\GitHub CLI;%LOCALAPPDATA%\Programs\Git\cmd;%PATH%"
echo.
git --version || (echo [X] Git did not install. & goto end)
gh --version  || (echo [X] GitHub CLI did not install. & goto end)

echo.
echo === Step 2/3: Sign in to GitHub as Anas255-exe ===
echo A one-time code will appear below. Press Enter, your browser opens, paste the code there and approve.
echo If asked "Authenticate Git with your GitHub credentials?" answer Y.
echo.
gh auth status >nul 2>nul || gh auth login --hostname github.com --git-protocol https --web
gh auth setup-git

echo.
echo === Step 3/3: Pushing Orbit ===
call "%~dp0push-to-github.bat"
goto :eof

:end
echo.
pause
