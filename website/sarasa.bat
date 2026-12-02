@echo off
title Sarasa website

rem Open the browser after a few seconds, once the server is up
start "" cmd /c "timeout /t 4 /nobreak >nul & start http://localhost:3000"

rem Run the server inside WSL (Ubuntu), loading nvm so Linux node/npm are used
wsl -d Ubuntu -e bash -lc "source ~/.nvm/nvm.sh; cd ~/sarasa/website && PYTHON=python3 npm start"

echo.
echo Server stopped.
pause