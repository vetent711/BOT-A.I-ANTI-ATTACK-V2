@echo off
setlocal
cd /d "%~dp0"
echo Tao khoa Fernet moi cho VETENT JR V11...
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode('ascii'))"
if errorlevel 1 (
  echo.
  echo Khong tao duoc khoa. Hay cai dependencies truoc:
  echo python -m pip install cryptography
  pause
  exit /b 1
)
echo.
echo Chi copy khoa tu cua so nay truc tiep vao Render Environment:
echo DRIVE_BACKUP_ENCRYPTION_KEY
 echo Khong gui khoa vao Discord, GitHub, hoac chat.
pause
