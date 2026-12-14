@echo off
REM Windows kurulum. Bilgisayarda Python kurulu olmasi GEREKMEZ:
REM Python bot klasorundeki "python" klasorune indirilir (Windows'a kurulmaz, PATH'e dokunulmaz),
REM sonra sanal ortam (.venv) olusturulur ve paketler yuklenir. Cift tiklayarak calistirilabilir.
setlocal
cd /d "%~dp0"

REM Python.org ekibinin NuGet'teki resmi paketi. Parmak izi nuget.org katalogundaki ozetle dogrulandi.
set PY_VER=3.12.10
set PY_SHA256=0EB85C2DFCCCCF1B17352DE4C397F69194035B7D37149EACC16F1147D93DE3B8

if exist python\python.exe goto venv
echo Python %PY_VER% indiriliyor (yaklasik 15 MB), lutfen bekleyin...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue';" ^
  "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12;" ^
  "$zip = 'python-download.zip'; $tmp = 'python-download';" ^
  "Invoke-WebRequest -UseBasicParsing -Uri 'https://api.nuget.org/v3-flatcontainer/python/%PY_VER%/python.%PY_VER%.nupkg' -OutFile $zip;" ^
  "if ((Get-FileHash $zip -Algorithm SHA256).Hash -ne '%PY_SHA256%') { Remove-Item $zip; throw 'Indirilen dosyanin parmak izi tutmadi, dosya silindi.' }" ^
  "if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }" ^
  "Expand-Archive -Path $zip -DestinationPath $tmp;" ^
  "Move-Item (Join-Path $tmp 'tools') 'python';" ^
  "Remove-Item $zip, $tmp -Recurse -Force"
if errorlevel 1 (
    echo.
    echo HATA: Python indirilemedi. Internet baglantinizi kontrol edip setup.bat'i tekrar calistirin.
    goto fail
)
if not exist python\python.exe (
    echo HATA: Python klasoru olusturulamadi.
    goto fail
)

:venv
echo Sanal ortam olusturuluyor ve paketler yukleniyor...
if exist .venv rmdir /s /q .venv
python\python.exe -m venv .venv || goto fail
.venv\Scripts\python -m pip install --disable-pip-version-check --upgrade pip || goto fail
.venv\Scripts\python -m pip install --disable-pip-version-check -r requirements.txt || goto fail
echo.
echo Kurulum tamam. Siradaki adimlar:
echo   run.bat --import-csv                   ^(contacts.csv'yi bota aktarir^)
echo   run.bat --test 905XXXXXXXXX "deneme"   ^(kendi numaraniza test, ilk seferde QR cikar^)
echo   run.bat                                ^(botu calistirir^)
echo.
pause
exit /b 0

:fail
echo.
echo Kurulum tamamlanamadi. Yukaridaki hata mesajina bakin.
pause
exit /b 1
