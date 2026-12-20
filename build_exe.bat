@echo off
REM Budowanie CAN_most.exe lokalnie (Windows, Python 3.10+ z tkinter)
python -m pip install -r requirements.txt || goto :blad
python -m PyInstaller --noconfirm --onefile --noconsole --name CAN_most ^
  --collect-submodules can.interfaces ^
  --collect-all gs_usb --collect-all libusb_package ^
  --hidden-import serial.tools.list_ports ^
  CAN_most_okno.py || goto :blad
echo.
echo Gotowe: dist\CAN_most.exe
goto :eof
:blad
echo BLAD budowania.
exit /b 1
