@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "MODEL=%CD%\models\dinov3-vits16"
if not exist "%MODEL%\config.json" goto :missing
if not exist "%MODEL%\model.safetensors" goto :missing

if defined PHOTOMANAGER_BUILD_PYTHON (
    set "BUILD_PYTHON=%PHOTOMANAGER_BUILD_PYTHON%"
) else (
    if not exist ".venv\Scripts\python.exe" (
        python -c "import sys; raise SystemExit(sys.version_info[:2] != (3,14))" >nul 2>&1
        if errorlevel 1 (
            py -3.14 -m venv .venv || goto :failed
        ) else (
            python -m venv .venv || goto :failed
        )
    )
    set "BUILD_PYTHON=%CD%\.venv\Scripts\python.exe"
)
"%BUILD_PYTHON%" -c "import sys; assert sys.version_info[:2] == (3,14)" || goto :failed
"%BUILD_PYTHON%" -c "from importlib.metadata import version as v; assert (v('torch'),v('torchvision'),v('transformers'),v('opencv-python-headless'),v('PyInstaller'),v('kernels'),v('Pillow'),v('numpy')) == ('2.10.0+cu128','0.25.0+cu128','5.27.0','5.1.0.95','6.22.3','0.19.1','13.0.0','2.5.5')" >nul 2>&1
if errorlevel 1 (
    "%BUILD_PYTHON%" -m pip install torch==2.10.0+cu128 torchvision==0.25.0+cu128 --index-url https://download.pytorch.org/whl/cu128 || goto :failed
    "%BUILD_PYTHON%" -m pip install --editable ".[build]" || goto :failed
)
for /f %%T in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss_fffffff"') do set "STAMP=%%T"
if not defined STAMP goto :failed
set "BUILD=%CD%\build\release_%STAMP%"
set "DIST=%CD%\dist\release_%STAMP%"
set "RELEASE=%DIST%\PhotoManager"
mkdir "%BUILD%" || goto :failed
"%BUILD_PYTHON%" -m PyInstaller --noconfirm --windowed --onedir --name PhotoManager --icon "%CD%\src\photomanager\assets\dango.ico" --add-data "%CD%\src\photomanager\assets\dango.png;photomanager/assets" --paths "%CD%\src" --collect-submodules transformers.models.dinov3_vit --collect-data kernels --recursive-copy-metadata transformers --add-data "%CD%\src\photomanager\registration\default.json;photomanager/registration" --specpath "%BUILD%" --workpath "%BUILD%\work" --distpath "%DIST%" run.py || goto :failed
mkdir "%RELEASE%\models\dinov3-vits16" || goto :failed
copy "%MODEL%\config.json" "%RELEASE%\models\dinov3-vits16\" >nul || goto :failed
copy "%MODEL%\model.safetensors" "%RELEASE%\models\dinov3-vits16\" >nul || goto :failed
echo Build complete: "%RELEASE%\PhotoManager.exe"
popd
if /i not "%~1"=="--no-pause" pause
exit /b 0

:missing
echo Missing local model: "%MODEL%"
echo See README.md for the two files needed to build.
:failed
echo PhotoManager build failed.
popd
if /i not "%~1"=="--no-pause" pause
exit /b 1
