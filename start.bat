@echo off
REM Skip chcp 65001 on Windows XP / Server 2003 (NT 5.x) where it aborts cmd.exe batch parsing
ver | find " 5." >nul 2>&1
if errorlevel 1 chcp 65001 >nul 2>&1
cd /d "%~dp0"
title Legacy Agent

echo Starting Legacy Agent (legacy-agent)...

REM 1. Check for standard Python executable in PATH
python --version >nul 2>&1
if %errorlevel% equ 0 (
    python legacy_agent.py %*
    goto finish
)

REM 2. Check for Windows Python launcher (py.exe)
py -3 --version >nul 2>&1
if %errorlevel% equ 0 (
    py -3 legacy_agent.py %*
    goto finish
)

REM 3. Check user local bin (e.g. uv, portable python)
for %%F in ("%USERPROFILE%\.local\bin\python3*.exe" "%USERPROFILE%\.local\bin\python.exe") do (
    if exist "%%~F" (
        "%%~F" legacy_agent.py %*
        goto finish
    )
)

REM 4. Check uv python toolchain
for /d %%D in ("%LOCALAPPDATA%\uv\python\cpython*") do (
    if exist "%%D\python.exe" (
        "%%D\python.exe" legacy_agent.py %*
        goto finish
    )
)

REM 5. Check common local AppData Python install locations (Vista/7/8/10/11 and XP per-user)
if defined LOCALAPPDATA (
    for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do (
        if exist "%%D\python.exe" (
            "%%D\python.exe" legacy_agent.py %*
            goto finish
        )
    )
)
for /d %%D in ("%USERPROFILE%\Local Settings\Application Data\Programs\Python\Python3*") do (
    if exist "%%D\python.exe" (
        "%%D\python.exe" legacy_agent.py %*
        goto finish
    )
)

REM 4. Check root drive Python installs (e.g. C:\Python310, C:\Python39)
for /d %%D in ("%SystemDrive%\Python3*") do (
    if exist "%%D\python.exe" (
        "%%D\python.exe" legacy_agent.py %*
        goto finish
    )
)

REM 5. Check Program Files Python installs
for /d %%D in ("%ProgramFiles%\Python3*") do (
    if exist "%%D\python.exe" (
        "%%D\python.exe" legacy_agent.py %*
        goto finish
    )
)

REM 6. Check Program Files (x86) 32-bit Python installs
for /d %%D in ("%ProgramFiles(x86)%\Python3*") do (
    if exist "%%D\python.exe" (
        "%%D\python.exe" legacy_agent.py %*
        goto finish
    )
)

echo.
echo ============================================================
echo [ERROR] Python is not installed or not in your PATH.
echo ============================================================
echo Please install Python (32-bit recommended for legacy systems).
echo Download from: https://www.python.org/downloads/
echo Make sure to check "Add Python to PATH" during installation.
echo.

:finish
if %errorlevel% neq 0 (
    echo.
    echo Process exited with code %errorlevel%.
)
pause
