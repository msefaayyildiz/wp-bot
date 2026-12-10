@echo off
REM Windows kurulum: sanal ortam olusturur ve bagimliliklari yukler.
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
    echo Python bulunamadi. https://www.python.org/downloads/ adresinden 3.10+ kurun ^(Add to PATH secenegini isaretleyin^).
    exit /b 1
)
if exist .venv rmdir /s /q .venv
python -m venv .venv || exit /b 1
.venv\Scripts\python -m pip install --upgrade pip || exit /b 1
.venv\Scripts\python -m pip install -r requirements.txt || exit /b 1
echo.
echo Kurulum tamam. Siradaki adimlar:
echo   run.bat --dry-run                      ^(bugun kime mesaj gidecek?^)
echo   run.bat --test 905XXXXXXXXX "deneme"   ^(kendi numaraniza test, ilk seferde QR cikar^)
echo   run.bat                                ^(botu calistirir^)
