@echo off
REM Build EmailFetcher.exe (single-file, windowed) for Windows 10/11.
REM Requires Python 3.8+ on PATH. Run this in the folder with the .py files.

echo Installing PyInstaller (if needed)...
python -m pip install --upgrade pyinstaller || goto :err

echo Building EmailFetcher.exe ...
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name EmailFetcher ^
    --collect-submodules emailfetcher ^
    --hidden-import emailfetcher_config ^
    emailfetcher_gui.py || goto :err

echo.
echo Done. The executable is in the "dist" folder: dist\EmailFetcher.exe
echo Put emailfetcher.cfg next to it (or use Browse in the app).
goto :eof

:err
echo.
echo Build failed. Make sure Python is installed and on PATH.
exit /b 1
