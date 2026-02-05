# Company Email Discovery Web Application

A browser-based application focused on discovering real company emails from official websites, prioritizing Google Business Profile data when configured.

## Quick Start

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
cp .env.example .env
uvicorn backend.app.main:app --reload --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000`.

For complete documentation, see [docs/PROJECT_DOCUMENTATION.md](docs/PROJECT_DOCUMENTATION.md).
