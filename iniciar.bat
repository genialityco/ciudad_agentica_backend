@echo off
REM Inicia el servidor de Ciudad Agentica en el puerto 8000, visible en la red local.
cd /d "%~dp0"
if not exist .venv (
  echo Creando entorno virtual...
  py -3 -m venv .venv
  .venv\Scripts\python.exe -m pip install -r requirements.txt
)
if not exist .env copy .env.example .env
echo.
echo  Formulario QR:  http://localhost:8000/sembrar
echo  Codigos QR:     http://localhost:8000/qr
echo  Bitacora:       http://localhost:8000/bitacora
echo  Estacion 1:     http://localhost:8000/estacion?n=1
echo  API (docs):     http://localhost:8000/docs
echo.
.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
