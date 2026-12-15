@echo off
setlocal
set "PAUSE_ON_EXIT=1"
set "PYINSTALLER_CLEAN="
set "QUICK_BUILD="
:parse_args
if "%~1"=="" goto :args_done
if /i "%~1"=="--no-pause" (
    set "PAUSE_ON_EXIT="
) else if /i "%~1"=="--clean" (
    set "PYINSTALLER_CLEAN=--clean"
) else if /i "%~1"=="--quick" (
    set "QUICK_BUILD=1"
) else (
    echo Usage: build-exe.cmd [--quick] [--clean] [--no-pause]
    exit /b 2
)
shift
goto :parse_args
:args_done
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
"%BUILD_PYTHON%" -c "import socksio; from importlib.metadata import version as v; assert (v('torch'),v('torchvision'),v('transformers'),v('opencv-python-headless'),v('PyInstaller'),v('kernels'),v('Pillow'),v('numpy'),v('rawpy')) == ('2.10.0+cu128','0.25.0+cu128','5.27.0','5.1.0.95','6.22.3','0.19.1','13.0.0','2.5.5','0.28.0')" >nul 2>&1
if errorlevel 1 (
    "%BUILD_PYTHON%" -m pip install torch==2.10.0+cu128 torchvision==0.25.0+cu128 --index-url https://download.pytorch.org/whl/cu128 || goto :failed
    "%BUILD_PYTHON%" -m pip install --editable ".[build]" || goto :failed
)
"%BUILD_PYTHON%" scripts\build_raw_decoder.py || goto :failed
if defined QUICK_BUILD goto :quick_setup
for /f %%T in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss_fffffff"') do set "STAMP=%%T"
if not defined STAMP goto :failed
set "DIST=%CD%\dist\release_%STAMP%"
goto :build_runtime

:quick_setup
for /f %%K in ('""%BUILD_PYTHON%" scripts\package_app.py key"') do set "QUICK_KEY=%%K"
if not defined QUICK_KEY goto :failed
set "DIST=%CD%\dist\quick_%QUICK_KEY%"
set "RELEASE=%DIST%\PhotoManager"
if defined PYINSTALLER_CLEAN goto :build_runtime
if exist "%RELEASE%\raw-decoder\PhotoRawDecoder.exe" if exist "%RELEASE%\.quick-runtime-ready" if exist "%RELEASE%\PhotoManager.exe" if exist "%RELEASE%\_internal\python314.dll" if exist "%RELEASE%\models\dinov3-vits16\model.safetensors" goto :publish_app
echo Preparing the reusable quick-build runtime.

:build_runtime
for /f %%K in ('""%BUILD_PYTHON%" scripts\build_cache_key.py"') do set "CACHE_KEY=%%K"
if not defined CACHE_KEY goto :failed
set "BUILD=%CD%\build\incremental\%CACHE_KEY%"
set "RELEASE=%DIST%\PhotoManager"
if not exist "%BUILD%" mkdir "%BUILD%" || goto :failed
echo PyInstaller work cache: "%BUILD%"
echo Release output: "%RELEASE%"
"%BUILD_PYTHON%" -m PyInstaller %PYINSTALLER_CLEAN% --noconfirm --windowed --onedir --name PhotoManager --icon "%CD%\src\photomanager\assets\dango.ico" --add-data "%CD%\src\photomanager\assets\dango.png;photomanager/assets" --paths "%CD%\src" --collect-submodules transformers.models.dinov3_vit --collect-submodules transformers.models.sam3 --collect-submodules transformers.models.sam3_tracker --collect-submodules transformers.models.sam2 --collect-submodules transformers.models.vitmatte --hidden-import socksio --collect-data kernels --collect-binaries rawpy --recursive-copy-metadata transformers --add-data "%CD%\src\photomanager\registration\default.json;photomanager/registration" --specpath "%BUILD%" --workpath "%BUILD%\work" --distpath "%DIST%" run.py || goto :failed
mkdir "%RELEASE%\models\dinov3-vits16" || goto :failed
copy "%MODEL%\config.json" "%RELEASE%\models\dinov3-vits16\" >nul || goto :failed
copy "%MODEL%\model.safetensors" "%RELEASE%\models\dinov3-vits16\" >nul || goto :failed
mkdir "%RELEASE%\raw-decoder" || goto :failed
for %%F in (PhotoRawDecoder.exe COPYRIGHT LICENSE.CDDL LICENSE.LGPL LibRaw-source.zip) do (
    copy "%CD%\build\raw-decoder\%%F" "%RELEASE%\raw-decoder\" >nul || goto :failed
)
if defined QUICK_BUILD goto :publish_app
goto :complete

:publish_app
"%BUILD_PYTHON%" scripts\package_app.py "%RELEASE%\app.zip" || goto :failed
type nul > "%RELEASE%\.quick-runtime-ready" || goto :failed

:complete
echo Build complete: "%RELEASE%\PhotoManager.exe"
popd
if defined PAUSE_ON_EXIT pause
exit /b 0

:missing
echo Missing local model: "%MODEL%"
echo See README.md for the two files needed to build.
:failed
echo PhotoManager build failed.
popd
if defined PAUSE_ON_EXIT pause
exit /b 1
