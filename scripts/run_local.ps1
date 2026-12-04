# Local demo (no AWS): API on :8000, dashboard on :5173
Set-Location (Join-Path $PSScriptRoot "..")
Start-Process powershell -ArgumentList "-NoExit","-Command","cd backend; pip install -r requirements-dev.txt; python -m uvicorn app.api:app --port 8000"
Set-Location frontend; npm install; npm run dev
