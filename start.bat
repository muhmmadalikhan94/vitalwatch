@echo off
rem VitalWatch launcher for Windows.
rem
rem   start.bat                 demo: everything in one process, dashboard opens at http://localhost:8000
rem   start.bat docker          full stack with Kafka and MongoDB (needs Docker Desktop)
rem   start.bat --patients 40   any other arguments go to "vitalwatch demo"
rem
rem The first run creates .venv and installs the project into it; later runs reuse it.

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
echo Starting the VitalWatch demo, the dashboard opens in your browser (Ctrl+C to stop)
".venv\Scripts\python.exe" -m vitalwatch demo --open %*
goto end

:docker
where docker >nul 2>&1 || (
    echo Docker was not found. Install Docker Desktop, or run start.bat without "docker" for the in-memory demo.
    goto fail
)
echo Starting the full stack: dashboard http://localhost:8000, Kafka UI http://localhost:8080 (Ctrl+C to stop)
docker compose up --build
goto end

:fail
echo.
echo VitalWatch did not start.
pause
exit /b 1

:end
endlocal
