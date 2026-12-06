@echo off
title Sarasa website

rem Open the browser after a few seconds, once the server is up
start "" cmd /c "timeout /t 6 /nobreak >nul & start http://localhost:3000"

rem Run inside WSL: free port 3000, start Ollama if needed, run the server with the sarasa env's Python
wsl -d Ubuntu -e bash -lc "pkill -f 'node.*server.js'; source ~/.nvm/nvm.sh; (pgrep -x ollama >/dev/null || (nohup ollama serve >/tmp/ollama.log 2>&1 &)); export OLLAMA_KEEP_ALIVE=2m; cd ~/sarasa/website && PYTHON=/home/abd/miniconda3/envs/sarasa/bin/python npm start"

echo.
echo Server stopped.
pause