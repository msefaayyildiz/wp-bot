@echo off
REM Botu calistirir. Argumanlar bot.py'ye aktarilir (--dry-run, --test ...).
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONUTF8=1
if not exist .venv\Scripts\python.exe (
    echo Once setup.bat calistirin.
    exit /b 1
)
.venv\Scripts\python bot.py %*
