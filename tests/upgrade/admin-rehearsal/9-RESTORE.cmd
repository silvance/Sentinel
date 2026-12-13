@echo off
setlocal EnableExtensions DisableDelayedExpansion
title Sentinel update rehearsal - put everything back
rem ------------------------------------------------------------------------------------------------
rem Rehearsal of the Sentinel update as administrator: puts this computer back as it was.
rem
rem 1. Stops the rehearsal's Sentinel programs and removes "C:\Program Files\Sentinel" and the folders
rem    the updates made beside it ("Sentinel.previous", "Sentinel.updates", ...). Only when the
rem    rehearsal's own marker file "C:\Program Files\Sentinel-REHEARSAL.txt" is there: step 1 writes it
rem    after making sure no Sentinel was installed.
rem 2. Renames the rehearsal's test site C:\ProgramData\Sentinel to "Sentinel.rehearsal-site" (kept, so
rem    that its recording log can be looked at; it holds test-camera recordings only), and renames this
rem    computer's own folder "Sentinel.aside-for-rehearsal" back to "Sentinel".
rem
rem It can be run again; each part does only what is still to be done.
rem
rem Use:   right-click this file, Run as administrator.          (9-RESTORE.cmd --yes: do not ask)
rem ------------------------------------------------------------------------------------------------
set "ROOT=%ProgramFiles%"
set "DRY="
rem (a trial of this script itself, without administrator rights, in another folder)
if defined SENTINEL_REHEARSAL_ROOT set "ROOT=%SENTINEL_REHEARSAL_ROOT%"
if defined SENTINEL_REHEARSAL_ROOT set "DRY=1"
set "APP=%ROOT%\Sentinel"
set "MARK=%ROOT%\Sentinel-REHEARSAL.txt"
set "SITE=%ProgramData%\Sentinel"
set "ASIDE=%ProgramData%\Sentinel.aside-for-rehearsal"
set "KEPT=%ProgramData%\Sentinel.rehearsal-site"
set "SYS=%SystemRoot%\System32"
set "RC=0"
cd /d "%SystemRoot%"

echo.
echo  Sentinel update rehearsal - put everything back
echo  ================================================
echo.

if defined DRY goto admin_ok
"%SYS%\whoami.exe" /groups | "%SYS%\find.exe" "S-1-16-12288" >nul
if errorlevel 1 goto not_admin
:admin_ok

echo  This will:
if exist "%MARK%" echo    * stop the Sentinel programs running from "%APP%"
if exist "%MARK%" echo    * remove "%APP%" and the folders named "Sentinel.<something>" beside it
if not exist "%MARK%" echo    * leave "%ROOT%" alone (no rehearsal marker there)
if exist "%SITE%\REHEARSAL-SITE.txt" echo    * rename the test site "%SITE%" to "Sentinel.rehearsal-site"
if exist "%ASIDE%\" echo    * rename "%ASIDE%" back to "Sentinel"
echo.
if /i "%~1"=="--yes" goto go
set "GO="
set /p "GO=  Type YES and press Enter to go on: "
if /i not "%GO%"=="YES" goto not_confirmed
:go
echo.

rem ---------------------------------------------------------------- 1. the program folders
if not exist "%MARK%" goto programs_done
if not exist "%APP%\Sentinel.exe" goto kill
echo  Stopping the recorder properly...
"%APP%\Sentinel.exe" stop --timeout 120
:kill
set "RROOT=%ROOT%\Sentinel"
"%SYS%\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -Command "$r = $env:RROOT; $p = @(Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and ($_.ExecutablePath.StartsWith($r + '\', [StringComparison]::OrdinalIgnoreCase) -or $_.ExecutablePath.StartsWith($r + '.', [StringComparison]::OrdinalIgnoreCase)) }); foreach ($x in $p) { Write-Host ('  ending ' + $x.Name + ' (' + $x.ProcessId + ')'); Stop-Process -Id $x.ProcessId -Force -ErrorAction SilentlyContinue }"
"%SYS%\ping.exe" -n 4 127.0.0.1 >nul
echo  Removing the program folders...
if exist "%APP%\" rmdir /s /q "%APP%"
for /d %%d in ("%ROOT%\Sentinel.*") do rmdir /s /q "%%d"
if exist "%APP%\" goto programs_left
dir /b /ad "%ROOT%\Sentinel.*" >nul 2>&1
if not errorlevel 1 goto programs_left
del "%MARK%"
echo    removed.
goto programs_done
:programs_left
echo    NOT everything could be removed (a program still running from there, or a window showing
echo    the folder). Close them and run this again. Still there:
if exist "%APP%\" echo      "%APP%"
dir /b /ad "%ROOT%\Sentinel.*" 2>nul
set "RC=1"
:programs_done

rem ---------------------------------------------------------------- 2. the data folder
if not exist "%SITE%\REHEARSAL-SITE.txt" goto site_done
if exist "%KEPT%\" goto kept_exists
ren "%SITE%" "Sentinel.rehearsal-site"
if errorlevel 1 goto ren_failed
echo  The test site is now "%KEPT%".
:site_done
if not exist "%ASIDE%\" goto no_aside
if exist "%SITE%\" goto site_in_way
ren "%ASIDE%" "Sentinel"
if errorlevel 1 goto ren_failed
echo  This computer's own "%SITE%" is back.
goto end
:no_aside
echo  Nothing was set aside (no "%ASIDE%").
goto end

:not_admin
echo  This needs an administrator: right-click %~nx0, Run as administrator.
set "RC=1"
goto end
:not_confirmed
echo  Not confirmed. Nothing was changed.
set "RC=1"
goto end
:kept_exists
echo  "%KEPT%" exists already (from an earlier rehearsal).
echo  Remove or rename it, then run this again. The data folders were not changed.
set "RC=1"
goto end
:site_in_way
echo  "%SITE%" exists and is not the rehearsal's test site, and
echo  "%ASIDE%" exists as well. Neither was changed; look at both.
set "RC=1"
goto end
:ren_failed
echo  A folder could not be renamed (a program or window is using it). Close it and run this again.
set "RC=1"
:end
echo.
if "%RC%"=="0" echo  DONE.
if not "%RC%"=="0" echo  NOT FINISHED: see above.
echo.
if not defined DRY pause
endlocal & exit /b %RC%
