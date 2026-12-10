@echo off
REM Install the agentd daemon into a Godot project.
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
echo start it with: run.cmd "%PROJ%" ^<path-to-godot.exe^>
