@echo off
REM One command: clone the official Squash the Creeps demo, install agentd, wire up an MCP
REM client and start the daemon.
REM
REM   try.cmd <path-to-godot.exe> [demo-folder] [--no-start]
setlocal

set "GODOT=%~1"
set "DIR=%~2"
set "NOSTART=%~3"
if "%DIR%"=="--no-start" ( set "NOSTART=--no-start" & set "DIR=" )
if "%DIR%"=="" set "DIR=%USERPROFILE%\godot-agent-demo"

if "%GODOT%"=="" (
  echo usage: try.cmd ^<path-to-godot.exe^> [demo-folder] [--no-start]
  echo example: try.cmd C:\Godot\Godot_v4.7.2-stable_win64_console.exe
  exit /b 1
)
if not exist "%GODOT%" (
  echo error: no file at "%GODOT%"
  echo        pass the Godot executable, for example:
  echo        try.cmd C:\Godot\Godot_v4.7.2-stable_win64_console.exe
  exit /b 1
)

REM Python 3 is needed for the MCP bridge. A fresh Windows often has the Store stub, which
REM "exists" but does nothing, so check that --version actually runs.
set "PY="
python --version >nul 2>nul
if not errorlevel 1 set "PY=python"
if not defined PY (
  py -3 --version >nul 2>nul
  if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
  echo error: Python 3 was not found.
  echo        install from https://www.python.org/downloads/ and tick
  echo        "Add python.exe to PATH", then run this again.
  exit /b 1
)

where git >nul 2>nul
if errorlevel 1 (
  echo error: git was not found. install from https://git-scm.com/downloads
  exit /b 1
)

set "REPO=%~dp0"
set "DEMO_URL=https://github.com/godotengine/godot-demo-projects.git"
set "DEMO_TAG=4.7-6ad6167"
set "PROJ=%DIR%\3d\squash_the_creeps"

echo [1/5] fetching the demo
if exist "%PROJ%\project.godot" (
  echo       already present: %PROJ%
) else (
  git -c advice.detachedHead=false clone --quiet --depth 1 --branch %DEMO_TAG% --filter=blob:none --sparse "%DEMO_URL%" "%DIR%"
  if errorlevel 1 (
    echo error: could not clone the demo into "%DIR%"
    echo        check your connection, or pick another folder:
    echo        try.cmd "%GODOT%" D:\some\folder
    exit /b 1
  )
  git -C "%DIR%" sparse-checkout set 3d/squash_the_creeps
  if errorlevel 1 ( echo error: sparse checkout failed & exit /b 1 )
)

echo [2/5] installing agentd into the demo
call "%REPO%install.cmd" "%PROJ%" >nul
if errorlevel 1 ( echo error: install.cmd failed for "%PROJ%" & exit /b 1 )

echo [3/5] importing assets once
if not exist "%PROJ%\.godot" (
  "%GODOT%" --headless --path "%PROJ%" --import > "%PROJ%\agentd\import.log" 2>&1
  if errorlevel 1 (
    echo error: the import step failed. last lines:
    powershell -NoProfile -Command "Get-Content -LiteralPath '%PROJ%\agentd\import.log' -Tail 6"
    echo        full log: %PROJ%\agentd\import.log
    exit /b 1
  )
) else (
  echo       already imported
)

echo [4/5] daemon
powershell -NoProfile -Command "try { $c=New-Object Net.Sockets.TcpClient; $c.Connect('127.0.0.1',9701); $c.Close(); exit 0 } catch { exit 1 }" >nul 2>nul
if not errorlevel 1 (
  echo       port 9701 is already busy - using the daemon that is already running
) else (
  if "%NOSTART%"=="--no-start" (
    echo       not starting. run this to start it:
    echo       "%GODOT%" --headless --path "%PROJ%" --script res://agentd/agentd.gd
  ) else (
    start "agentd - close this window to stop" cmd /c ""%GODOT%" --headless --path "%PROJ%" --script res://agentd/agentd.gd > "%PROJ%\agentd\daemon.out" 2>&1" < NUL > NUL 2>&1
    powershell -NoProfile -Command "1..120 | %%{ try { $c=New-Object Net.Sockets.TcpClient('127.0.0.1',9701); $c.Close(); exit 0 } catch { Start-Sleep -Milliseconds 500 } }; exit 1" >nul 2>nul
    if errorlevel 1 (
      echo error: the daemon did not open port 9701
      powershell -NoProfile -Command "if (Test-Path '%PROJ%\agentd\daemon.out') { Get-Content -LiteralPath '%PROJ%\agentd\daemon.out' -Tail 8 }"
      exit /b 1
    )
    echo       started
  )
)

echo [5/5] checking the wiring
set "AGENTD_PROJECT=%PROJ%"
if "%NOSTART%"=="--no-start" (
  echo       skipped: no daemon started
  goto report
)
%PY% "%REPO%mcp\mcp_bridge.py" --check
if errorlevel 1 (
  echo.
  echo The bridge could not talk to the daemon. Its output is in %PROJ%\agentd\daemon.out
  exit /b 1
)

:report
echo.
echo demo project: %PROJ%
echo.
echo open that folder in your editor, then use this MCP entry:
echo.
%PY% "%REPO%mcp\mcp_bridge.py" --print-config
echo.
echo ask the agent: "use the godot tools to describe Main.tscn"
exit /b 0
