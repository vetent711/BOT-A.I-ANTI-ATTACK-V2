@echo off
setlocal
cd /d "%~dp0"
title MOCHI - Tao khoa ma hoa Google Drive Backup

echo ================================================
echo       TAO KHOA MA HOA BACKUP CHO MOCHI
echo ================================================
echo.
echo MOCHI su dung AES-256-GCM + Scrypt.
echo Khoa can dat trong Render Environment:
echo MOCHI_BACKUP_ENCRYPTION_KEY
echo.
echo Dang tao khoa ngau nhien...
echo.

python -c "import secrets; print(secrets.token_urlsafe(48))"
if errorlevel 1 (
    echo.
    echo KHONG TAO DUOC KHOA.
    echo Hay cai Python va dam bao lenh python hoat dong.
    echo Neu thieu cryptography, cai bang:
    echo python -m pip install cryptography
    pause
    exit /b 1
)

echo.
echo ================================================
echo Sao chep TOAN BO khoa o dong ben tren vao Render:
echo Key: MOCHI_BACKUP_ENCRYPTION_KEY
echo.
echo LUU Y:
echo - Khong gui khoa vao Discord, GitHub hoac chat.
echo - Khong doi khoa sau khi da co backup, neu khong se
echo   khong the giai ma va khoi phuc cac ban backup cu.
echo - Khoa nay chi dung cho ma hoa backup MOCHI.
echo ================================================
pause
