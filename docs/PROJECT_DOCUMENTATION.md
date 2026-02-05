# Company Email Discovery Web Application — Documentation

## a) Project Overview
This project is a full-stack web application that scans company sources and extracts **real business emails** from official websites.

Key principles:
- Prioritize Google Business Profile sources when selected.
- Never generate or guess emails.
- Crawl only official company website pages (`/`, `/contact`, `/about`, `/impressum`, `/legal`).
- Validate extracted emails against website domain and exclude known non-business patterns.

## b) Architecture Diagram (Textual)

### Components
1. **Frontend (Static Web App)**
   - `public/index.html`, `public/app.js`, `public/styles.css`
   - Renders controls, progress, results table, pagination, search history, and export actions.

2. **Backend API (FastAPI)**
   - `backend/app/main.py`
   - Endpoints:
     - Create scan
     - Stream real-time scan progress (SSE)
     - Fetch paginated results
     - List/delete prior scans
     - Export XLSX/PDF

3. **Acquisition Layer**
   - Google Places Text Search + Place Details (if API key is configured)
   - Internet fallback source (DuckDuckGo HTML search) for non-Google scope
   - Website crawler for approved paths only

4. **Storage Layer**
   - SQLite database (`backend/app/scanner.db`)
   - Tables:
     - `search_sessions`
     - `company_results`

5. **Export Layer**
   - XLSX via OpenPyXL
   - PDF via XHTML2PDF

### Data Flow
1. User submits `keyword + country + city + scope`.
2. Backend creates scan session and starts async worker.
3. Worker fetches candidates from selected source(s).
4. Deduplicates by website domain.
5. Visits approved website paths and extracts valid emails.
6. Stores results and emits live SSE progress updates.
7. Frontend table refreshes in near real time with backend-driven pagination.

## c) Installation Guide

### Prerequisites
- Python 3.11+
- pip
- (Optional) Docker
- (Recommended) Google Places API key

### API keys setup
- Enable Google Places API in Google Cloud.
- Put key in `.env` as `GOOGLE_PLACES_API_KEY`.

### Environment variables
Use `.env.example` as baseline:
- `GOOGLE_PLACES_API_KEY`
- `REQUEST_TIMEOUT_SECONDS`
- `MAX_CONCURRENT_REQUESTS`

### Local setup
```bash
python -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
cp .env.example .env
uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --reload
```
Open `http://localhost:8000`.

### Production deployment
#### Docker
```bash
docker build -t company-email-discovery .
docker run --rm -p 8000:8000 --env-file .env company-email-discovery
```

## d) Configuration Guide

### Google API configuration
- Recommended for Google Business scope.
- If `GOOGLE_PLACES_API_KEY` is missing, Google-only scope may return empty results.

### Proxy setup
- Add proxy support by extending HTTPX client with `proxies` and rotating endpoints.
- Maintain legal compliance and source terms while using proxies.

### Rate limits
- Built-in small delays between API and crawl requests.
- Extend with token bucket / redis limiter in production.

## e) Usage Guide

1. Enter keyword, country, city.
2. Select exactly one scope:
   - Google Business Profiles ONLY
   - Internet only
   - ALL sources
3. Click **Start Scan**.
4. Watch live progress counters.
5. Review color-coded rows:
   - Green: email found
   - Yellow: website reachable, no valid email
   - Red: inaccessible/failed
6. Use pagination controls (`Prev` / `Next`) for 50-row pages.
7. Use history dropdown to reload previous searches.
8. Export data via XLSX or PDF buttons.
9. Delete a search when no longer needed.

## f) Limitations & Best Practices

### Limitations
- Google Business discovery quality depends on Places API access and quota.
- Internet-only mode is lower confidence than Google Business mode.
- MX checks use network DNS reachability and may be blocked by some environments.
- robots.txt handling is basic and conservative.

### Best practices
- Prefer Google-only or ALL mode for highest authenticity.
- Tune delays/timeouts for your infrastructure.
- Add retries with exponential backoff and circuit breakers for scale.
- Store detailed audit logs for compliance.

## g) Future Enhancements
- Move scan jobs to Celery/RQ + Redis queues for scale.
- Add authenticated multi-user tenancy.
- Add stronger robots.txt parser and per-domain crawl policy cache.
- Add advanced email verification integrations.
- Add map/geocode normalization and richer location filters.
- Add Grafana/Prometheus observability and structured logging.

## Security & Compliance Notes
- No hardcoded credentials.
- Input validated with Pydantic.
- Email extraction constrained to official website domains.
- Excludes obvious personal/non-business prefixes and social-media third-party emails.
- No credential collection or personal-data harvesting workflows.
