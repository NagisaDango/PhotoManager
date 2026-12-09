@echo off
call "%~dp0build-exe.cmd" --quick %*
exit /b %ERRORLEVEL%
