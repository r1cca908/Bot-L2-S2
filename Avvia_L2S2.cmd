@echo off
setlocal
pushd "%~dp0" || exit /b 1
python -m uvicorn app:app --host 127.0.0.1 --port 8003
popd
pause
