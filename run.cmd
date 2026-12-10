@echo off
REM Start the agentd daemon for a project.
REM Usage: run.cmd <project-path> [godot-exe]
setlocal
if "%~1"=="" (
  echo usage: run.cmd ^<project-path^> [godot-exe]
  exit /b 1
)
set "PROJ=%~1"
set "GODOT=%~2"
if "%GODOT%"=="" set "GODOT=godot"
if not exist "%PROJ%\agentd\agentd.gd" (
  echo error: agentd not installed in %PROJ% - run install.cmd first
  exit /b 1
)
echo starting agentd for %PROJ%
echo (prints AGENTD_READY port=... token=... then listens; Ctrl+C to stop^)
"%GODOT%" --headless --path "%PROJ%" --script res://agentd/agentd.gd
