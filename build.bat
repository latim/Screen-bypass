@echo off
pip install pillow pystray psutil pyinstaller
pyinstaller --noconfirm --onefile --windowed --uac-admin --name MayoiVPN --icon "assets\icone.ico" --add-data "assets;assets" --hidden-import pystray._win32 vpn_mayoi.py
echo.
echo Pronto: dist\MayoiVPN.exe
pause
