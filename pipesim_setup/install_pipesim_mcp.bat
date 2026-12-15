@echo off
setlocal
set "DEST=C:\Users\mohamed hassi\Desktop\hamada\pipesim_mcp"
if not exist "%DEST%" mkdir "%DEST%"
copy /Y "%~dp0pipesim_mcp_server.py" "%DEST%\" >nul
echo [1/3] Checking PIPESIM Toolkit (sixgill)...
python -c "import sixgill; print(sixgill.__file__)" || (echo sixgill NOT found in this python. Use PIPESIM's python.exe path in this file. & pause & exit /b 1)
echo [2/3] Installing mcp + openpyxl...
python -m pip install "mcp[cli]" openpyxl || (pause & exit /b 1)
echo [3/3] Exporting current model inputs (close PIPESIM first)...
python "%DEST%\pipesim_mcp_server.py" --export "C:\Users\mohamed hassi\Desktop\hamada\export"
echo.
echo Done. Now add claude_desktop_config_snippet.json to Claude Desktop config and restart it.
pause
