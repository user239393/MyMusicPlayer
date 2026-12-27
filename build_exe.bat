@echo off
cd /d "%~dp0"
if not exist build-env\Scripts\pyinstaller.exe (
  py -m venv build-env || goto failed
  build-env\Scripts\python -m pip install pyside6 mutagen pyinstaller || goto failed
)
build-env\Scripts\python -c "import comtypes" 2>nul || build-env\Scripts\python -m pip install comtypes || goto failed
build-env\Scripts\python -m PyInstaller -y --onedir --windowed --hidden-import droptarget --collect-submodules comtypes.server --distpath out --exclude-module PySide6.QtQml --exclude-module PySide6.QtQuick --icon icon.ico --add-data "icon.png;." --add-data "lang;lang" --name MyMusicPlayer player.py || goto failed
rem remove unused Qt parts
set Q=out\MyMusicPlayer\_internal\PySide6
del /q %Q%\opengl32sw.dll %Q%\Qt6Quick*.dll %Q%\Qt6Qml*.dll %Q%\Qt6Pdf.dll %Q%\Qt6VirtualKeyboard.dll 2>nul
rmdir /s /q %Q%\translations 2>nul
if exist dist\MyMusicPlayer\_internal rmdir /s /q dist\MyMusicPlayer\_internal
xcopy /e /i /y out\MyMusicPlayer dist\MyMusicPlayer >nul || goto failed
xcopy /e /i /y lang dist\MyMusicPlayer\lang >nul || goto failed
xcopy /e /i /y icons dist\MyMusicPlayer\icons >nul || goto failed
rmdir /s /q out
rem refresh the Windows icon cache
ie4uinit.exe -show
echo Done: dist\MyMusicPlayer\MyMusicPlayer.exe
exit /b
:failed
echo.
echo Error. Is Python installed? Is the player still open?
pause
