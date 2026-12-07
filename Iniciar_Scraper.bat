@echo off
chcp 65001 >nul
cd /d "%~dp0"
python "%~dp0main.py" %*
if %errorlevel% neq 0 (
    echo.
    echo [!] O scraper terminou com codigo %errorlevel%.
    pause
)
