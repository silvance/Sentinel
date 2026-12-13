@echo off
setlocal EnableExtensions DisableDelayedExpansion
title Sentinel update rehearsal - step 1: install the old version
rem ------------------------------------------------------------------------------------------------
rem Rehearsal of the Sentinel update as administrator, step 1 (development computer only).
rem
rem Copies the old program folder that went to the laptop (releases\<version>\for-the-laptop\Sentinel)
rem to "C:\Program Files\Sentinel", as it is installed on the laptop, checks it, and opens it.
rem
rem It refuses, and changes nothing, when:
rem   * a folder "C:\Program Files\Sentinel" or "C:\Program Files\Sentinel.<anything>" exists already
rem     (it never touches a Sentinel that is installed here);
rem   * C:\ProgramData\Sentinel is not the rehearsal's test site (prepare_site.py makes it);
rem   * a Sentinel program is running, or the test camera does not answer.
rem
rem Use:   right-click this file, Run as administrator.
rem   or:  1-INSTALL-OLD-VERSION.cmd 0.3.27      (the other old version; default 0.3.28)
rem 9-RESTORE.cmd removes everything this rehearsal put on the computer.
rem ------------------------------------------------------------------------------------------------
set "OLDVER=%~1"
if not defined OLDVER set "OLDVER=0.3.28"
for %%i in ("%~dp0..\..\..") do set "REPO=%%~fi"
set "SRC=%REPO%\releases\%OLDVER%\for-the-laptop\Sentinel"
set "ROOT=%ProgramFiles%"
set "DRY="
rem (a trial of this script itself, without administrator rights, in another folder)
if defined SENTINEL_REHEARSAL_ROOT set "ROOT=%SENTINEL_REHEARSAL_ROOT%"
if defined SENTINEL_REHEARSAL_ROOT set "DRY=1"
set "APP=%ROOT%\Sentinel"
set "MARK=%ROOT%\Sentinel-REHEARSAL.txt"
set "SITE=%ProgramData%\Sentinel"
set "SYS=%SystemRoot%\System32"
set "CHECK=%TEMP%\sentinel-rehearsal-check.txt"
cd /d "%SystemRoot%"

echo.
echo  Sentinel update rehearsal - step 1: install Sentinel %OLDVER% as on the laptop
echo  ============================================================================
echo.

if defined DRY goto admin_ok
"%SYS%\whoami.exe" /groups | "%SYS%\find.exe" "S-1-16-12288" >nul
if errorlevel 1 goto not_admin
:admin_ok
if not exist "%SRC%\Sentinel.exe" goto no_src
if exist "%APP%\" goto exists
if exist "%MARK%" goto exists
dir /b /ad "%ROOT%\Sentinel.*" >nul 2>&1
if not errorlevel 1 goto exists
if not exist "%SITE%\REHEARSAL-SITE.txt" goto not_prepared
"%SYS%\tasklist.exe" /FI "IMAGENAME eq Sentinel.exe" /NH | "%SYS%\find.exe" /i "Sentinel.exe" >nul
if not errorlevel 1 goto running
"%SYS%\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -Command "try { $c = New-Object Net.Sockets.TcpClient('127.0.0.1', 18554); $c.Close(); exit 0 } catch { exit 1 }"
if errorlevel 1 goto no_camera

echo  From:  "%SRC%"
echo  To:    "%APP%"
echo.
>"%MARK%" echo This Sentinel was installed here by the update rehearsal (tests\upgrade\admin-rehearsal). 9-RESTORE.cmd removes it.
if not exist "%MARK%" goto mark_failed

echo  Copying the program folder (about 360 MB)...
"%SYS%\robocopy.exe" "%SRC%" "%APP%" /E /R:2 /W:2 /NFL /NDL /NJH /NJS /NP
if errorlevel 8 goto copy_failed

echo  Checking the copy (about a minute)...
"%APP%\Sentinel.exe" about --verify >"%CHECK%" 2>&1
"%SYS%\find.exe" "Sentinel %OLDVER% " "%CHECK%" >nul
if errorlevel 1 goto copy_bad
"%SYS%\find.exe" "installed files match the build manifest" "%CHECK%" >nul
if errorlevel 1 goto copy_bad

echo.
echo  DONE: Sentinel %OLDVER% is installed in "%APP%",
echo        and every file matches its build manifest.
echo.
echo  Sentinel opens now, as when someone starts it on the laptop. It starts recording the test
echo  camera. (If no Sentinel window appears: double-click "%APP%\Sentinel.exe".)
echo.
echo  Go on with STEP 2 of STEPS.txt.
if not defined DRY "%SystemRoot%\explorer.exe" "%APP%\Sentinel.exe"
set "RC=0"
goto end

:not_admin
echo  This needs an administrator: right-click %~nx0, Run as administrator.
goto fail
:no_src
echo  The old program folder was not found:
echo    "%SRC%"
goto fail
:exists
echo  There is already a Sentinel in "%ROOT%"
echo  (a folder "Sentinel" or "Sentinel.<something>", or the rehearsal's marker file).
echo  This rehearsal never touches an installed Sentinel. If it is left from an earlier
echo  rehearsal, run 9-RESTORE.cmd first.
goto fail
:not_prepared
echo  "%SITE%" is not the rehearsal's test site.
echo  It is prepared first, without administrator rights (prepare_site.py). Ask Claude to do it.
goto fail
:running
echo  A Sentinel program is running. Close its windows and stop the recorder first.
goto fail
:no_camera
echo  The test camera does not answer (127.0.0.1, port 18554). Ask Claude to start the test
echo  cameras, then run this again.
goto fail
:mark_failed
echo  Could not write "%MARK%".
goto fail
:copy_failed
echo  The program folder could not be copied. Run 9-RESTORE.cmd to remove what was copied.
goto fail_changed
:copy_bad
echo  The copy does not check out:
type "%CHECK%"
echo  Run 9-RESTORE.cmd to remove it.
goto fail_changed

:fail
echo.
echo  Nothing was changed.
:fail_changed
set "RC=1"
:end
echo.
if not defined DRY pause
endlocal & exit /b %RC%
