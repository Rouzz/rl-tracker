@echo off
rem Options de lancement Steam :  "C:\chemin\Steam_avec_suivi.bat" %%command%%
start "Suivi Rocket League" /D "%~dp0." cmd /c Lancer_suivi.bat
%*
