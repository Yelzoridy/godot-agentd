@echo off
REM One command: clone the official Squash the Creeps demo, install agentd, wire up an MCP
REM client and start the daemon. Nothing else to set up.
REM
REM   try.cmd <path-to-godot.exe> [demo-folder] [--no-start]
setlocal

set "GODOT=%~1"
set "DIR=%~2"
set "NOSTART=%~3"
if "%DIR%"=="" set "DIR=%USERPROFILE%\godot-agent-demo"
if "%DIR%"=="--no-start" (
  set "NOSTART=--no-start"
  set "DIR=%USERPROFILE%\godot-agent-demo"
)
if "%GODOT%"=="" (
  echo usage: try.cmd ^<path-to-godot.exe^> [demo-folder] [--no-start]
  echo example: try.cmd C:\Godot\Godot_v4.7.2-stable_win64_console.exe
  exit /b 1
)
if not exist "%GODOT%" (
  echo error: no godot executable at %GODOT%
  exit /b 1
)

set "REPO=%~dp0"
set "DEMO_URL=https://github.com/godotengine/godot-demo-projects.git"
set "DEMO_TAG=4.7-6ad6167"
set "PROJ=%DIR%\3d\squash_the_creeps"

where git >nul 2>nul || (echo error: git is required & exit /b 1)
where python >nul 2>nul || (echo error: python is required & exit /b 1)

echo [1/5] fetching the demo
if exist "%PROJ%\project.godot" (
  echo       already present: %PROJ%
) else (
  git clone --quiet --depth 1 --branch %DEMO_TAG% --filter=blob:none --sparse "%DEMO_URL%" "%DIR%"
  if errorlevel 1 (echo error: clone failed & exit /b 1)
  git -C "%DIR%" sparse-checkout set 3d/squash_the_creeps
  if errorlevel 1 (echo error: sparse checkout failed & exit /b 1)
)

echo [2/5] installing agentd into the demo
call "%REPO%install.cmd" "%PROJ%" >nul
if errorlevel 1 (echo error: install failed & exit /b 1)

echo [3/5] importing assets once (this takes a few seconds)
if not exist "%PROJ%\.godot" (
  "%GODOT%" --headless --path "%PROJ%" --import >nul 2>nul
)

echo [4/5] daemon
powershell -NoProfile -Command "try { $c=New-Object Net.Sockets.TcpClient; $c.Connect('127.0.0.1',9701); $c.Close(); exit 0 } catch { exit 1 }" >nul 2>nul
if not errorlevel 1 (
  echo       port 9701 is already busy - using the daemon that is already running
) else (
  if "%NOSTART%"=="--no-start" (
    echo       not starting: run this to start it
    echo       "%GODOT%" --headless --path "%PROJ%" --script res://agentd/agentd.gd
  ) else (
    start "agentd - close this window to stop" cmd /c ""%GODOT%" --headless --path "%PROJ%" --script res://agentd/agentd.gd > "%PROJ%\agentd\daemon.out" 2>&1" < NUL > NUL 2>&1
    powershell -NoProfile -Command "1..120 | %%{ try { $c=New-Object Net.Sockets.TcpClient('127.0.0.1',9701); $c.Close(); exit 0 } catch { Start-Sleep -Milliseconds 500 } }; exit 1" >nul 2>nul
    if errorlevel 1 (
      echo error: the daemon did not open port 9701
      exit /b 1
    )
  )
)

echo [5/5] checking the wiring
set "AGENTD_PROJECT=%PROJ%"
if "%NOSTART%"=="--no-start" (
  echo       skipped: no daemon started
  goto report
)
python "%REPO%mcp\mcp_bridge.py" --check
if errorlevel 1 (
  echo.
  echo The bridge could not talk to the daemon. The daemon window will say why.
  exit /b 1
)

:report
echo.
echo demo project: %PROJ%
echo.
echo open that folder in your editor, then use this MCP entry:
echo.
python "%REPO%mcp\mcp_bridge.py" --print-config
echo.
echo ask the agent: "use the godot tools to describe Main.tscn"
exit /b 0
