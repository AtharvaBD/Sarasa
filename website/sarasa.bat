@echo off
title Sarasa website

rem Open the browser after a few seconds, once the server is up
start "" cmd /c "timeout /t 15 /nobreak >nul & start http://localhost:3000"

rem Build the WSL command on one line (cmd can't run a multi-line quoted string)
rem [n]ode stops pkill from matching its own shell
set "S=pkill -f '[n]ode.*server.js'; sleep 1"
set "S=%S%; [ -f ~/.nvm/nvm.sh ] && . ~/.nvm/nvm.sh"
set "S=%S%; pgrep -x ollama >/dev/null || (setsid nohup ollama serve >/tmp/ollama.log 2>&1 &)"
set "S=%S%; export OLLAMA_KEEP_ALIVE=2m"
set "S=%S%; cd ~/sarasa/website"
set "S=%S%; PYTHON=/home/abd/miniconda3/envs/sarasa/bin/python npm start"

wsl -d Ubuntu -e bash -lc "%S%"

echo.
echo Server stopped.
pause