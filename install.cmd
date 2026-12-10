@echo off
REM Install the agentd daemon into a Godot project, and write a stable token for MCP clients.
REM Usage: install.cmd <project-path>
setlocal
if "%~1"=="" (
  echo usage: install.cmd ^<project-path^>
  exit /b 1
)
set "PROJ=%~1"
if not exist "%PROJ%\project.godot" (
  echo error: %PROJ% has no project.godot - not a Godot project
  exit /b 1
)
if not exist "%PROJ%\agentd" mkdir "%PROJ%\agentd"
copy /Y "%~dp0daemon\agentd.gd" "%PROJ%\agentd\agentd.gd" >nul
if errorlevel 1 (
  echo error: copy failed
  exit /b 1
)
echo installed: %PROJ%\agentd\agentd.gd

if exist "%PROJ%\agentd\token" goto havetoken
for /f "usebackq delims=" %%i in (`powershell -NoProfile -Command "[guid]::NewGuid().ToString('N').Substring(0,24)"`) do set "TOK=%%i"
> "%PROJ%\agentd\token" echo %TOK%
echo wrote token: %PROJ%\agentd\token
echo   keep that file out of version control - it is the key to this project
:havetoken

echo.
echo next:
echo   start the daemon   run.cmd "%PROJ%" ^<path-to-godot.exe^>
echo   check the wiring   python "%~dp0mcp\mcp_bridge.py" --check
echo   client config      set AGENTD_PROJECT=%PROJ%
echo                      python "%~dp0mcp\mcp_bridge.py" --print-config
