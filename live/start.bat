@echo off
where py >nul 2>nul
if errorlevel 1 (python "%~dp0live.py" %*) else (py -3 "%~dp0live.py" %*)
