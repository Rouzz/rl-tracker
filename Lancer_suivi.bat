@echo off
cd /d "%~dp0"
title Suivi Rocket League
set PYCMD=python
where py >nul 2>nul
if not errorlevel 1 set PYCMD=py -3
%PYCMD% rl_tracker.py %*
rem code 3 : un suivi tourne deja, on ferme cette fenetre
if %errorlevel%==3 exit /b
pause
