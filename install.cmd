@echo off
setlocal
where py >nul 2>nul && (py -3 "%~dp0install.py" %* & goto :done)
where python >nul 2>nul && (python "%~dp0install.py" %* & goto :done)
echo Python 3.9+ is required: https://www.python.org/downloads/
:done
pause
