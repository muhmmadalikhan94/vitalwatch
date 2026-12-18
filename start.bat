@echo off
rem VitalWatch launcher for Windows.
rem
rem   start.bat                 demo: everything in one process, dashboard opens at http://localhost:8000
rem   start.bat docker          full stack with Kafka and MongoDB (needs Docker Desktop)
rem   start.bat --patients 40   any other arguments go to "vitalwatch demo"
rem
rem The first run creates .venv and installs the project into it; later runs reuse it.
rem If port 8000 is taken, the dashboard moves to the next free port (8001, 8002, ...).

setlocal
cd /d "%~dp0"

if /i "%~1"=="docker" goto docker

if exist ".venv\Scripts\python.exe" goto installed

rem Find a Python 3.11+ (scikit-learn 1.9 has wheels for 3.11-3.13, so prefer those).
set "PY="
for %%V in (3.12 3.11 3.13) do (
    if not defined PY (
        py -%%V -c "pass" >nul 2>&1 && set "PY=py -%%V"
    )
)
if not defined PY (
    python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1 && set "PY=python"
)
if not defined PY (
    echo Python 3.11 or newer was not found. Install it from https://www.python.org/downloads/ and try again.
    goto fail
)

echo Creating virtual environment with %PY% ...
%PY% -m venv .venv || goto fail

:installed
".venv\Scripts\python.exe" -c "import vitalwatch" >nul 2>&1 && goto run
echo Installing VitalWatch and its dependencies (first run only) ...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
".venv\Scripts\python.exe" -m pip install -e ".[all]" || goto fail

:run
set "PORTARG="
echo(%* | findstr /c:"--port" >nul
if not errorlevel 1 goto launch
call :freeport 8000
set "PORTARG=--port %FREEPORT%"
if not "%FREEPORT%"=="8000" echo Port 8000 is in use, so the dashboard will use port %FREEPORT%.

:launch
echo Starting the VitalWatch demo, the dashboard opens in your browser (Ctrl+C to stop)
".venv\Scripts\python.exe" -m vitalwatch demo --open %PORTARG% %*
goto end

:docker
where docker >nul 2>&1 || (
    echo Docker was not found. Install Docker Desktop, or run start.bat without "docker" for the in-memory demo.
    goto fail
)
docker info >nul 2>&1 || (
    echo Docker Desktop is not running. Start it, wait until it says "Engine running", then run start.bat docker again.
    goto fail
)
if defined DASHBOARD_PORT goto compose
rem a port chosen in .env wins; otherwise take the first free one from 8000
if exist ".env" for /f "tokens=1,* delims==" %%A in ('findstr /b /c:"DASHBOARD_PORT=" ".env"') do set "DASHBOARD_PORT=%%B"
if defined DASHBOARD_PORT goto compose
call :freeport 8000
set "DASHBOARD_PORT=%FREEPORT%"

:compose
echo Starting the full stack: dashboard http://localhost:%DASHBOARD_PORT%, Kafka UI http://localhost:8080 (Ctrl+C to stop)
docker compose up --build
goto end

:fail
echo.
echo VitalWatch did not start.
pause
exit /b 1

:end
endlocal
exit /b 0

rem Sets FREEPORT to the first port from %1 upwards that nothing is listening on.
:freeport
set /a FREEPORT=%~1
:freeport_next
netstat -ano | findstr /r /c:":%FREEPORT% .*LISTENING" >nul
if errorlevel 1 goto :eof
set /a FREEPORT+=1
goto freeport_next
