@echo off
setlocal
pushd "%~dp0.." || exit /b 1
set "DEV_COMPILER=%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%DEV_COMPILER%" set "DEV_COMPILER=%SystemRoot%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
if not exist "%DEV_COMPILER%" (
    echo .NET Framework C# compiler not found.
    popd
    exit /b 1
)
if not exist "dist\dev-launcher" mkdir "dist\dev-launcher"
"%DEV_COMPILER%" /nologo /target:winexe /codepage:65001 /reference:System.Windows.Forms.dll /win32icon:src\photomanager\assets\dango.ico /out:dist\dev-launcher\RunPhotoManager.exe scripts\RunPhotoManager.cs
set "DEV_EXIT=%ERRORLEVEL%"
if "%DEV_EXIT%"=="0" echo Launcher: "%CD%\dist\dev-launcher\RunPhotoManager.exe"
popd
exit /b %DEV_EXIT%
