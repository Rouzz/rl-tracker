@echo off
rem Sans argument : le suivi s'ouvre dans sa fenetre, sans terminal (pythonw).
rem Avec arguments (--console, bilan, mmr...) : dans ce terminal, comme avant.
set "ICI=%~dp0"
if "%~1"=="" (
  where pyw >nul 2>nul && (start "" /D "%ICI%." pyw -3 "%ICI%rl_tracker.py" & exit /b 0)
  where pythonw >nul 2>nul && (start "" /D "%ICI%." pythonw "%ICI%rl_tracker.py" & exit /b 0)
)
cd /d "%ICI%"
title Suivi Rocket League
set PYCMD=python
where py >nul 2>nul
if not errorlevel 1 set PYCMD=py -3
%PYCMD% rl_tracker.py %*
rem code 3 : un suivi tourne deja, on ferme cette fenetre
if %errorlevel%==3 exit /b
pause
