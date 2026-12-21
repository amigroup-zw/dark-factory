# Stage 1A - Exposure

Minimal Stage 1A foundation for the Exposure service.

## Run locally

```bash
python -m venv .venv
. .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
export DATA_PATH=./data/state.json   # Windows PowerShell: $env:DATA_PATH="./data/state.json"
uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}
```

## Run tests

```bash
python -m venv .venv
. .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
pytest -q
```

## Docker

Build:

```bash
docker build -t exposure-stage1 .
```

Run (example):

```bash
docker run --rm -p 8080:8080 -e PORT=8080 -v exposure-data:/data --network none exposure-stage1
```

The service listens on `$PORT` and stores state in `/data/state.json` (override with `DATA_PATH`).

## Implemented in Stage 1A

- `GET /health`
- `POST /_test/reset`
- `GET /_test/export`
- `POST /_test/import`
- `POST /tokens` (ops only, idempotent)
- Auth/permission checks, validation, error shape, stale_time, idempotency framework, durable state.
