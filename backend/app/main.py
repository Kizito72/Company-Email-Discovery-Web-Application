import asyncio
import contextlib
import csv
import io
import json
import os
import re
import socket
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import quote_plus, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import JSON, Column, DateTime, Integer, String, Text, create_engine, func
from sqlalchemy.orm import Session, declarative_base, sessionmaker
from xhtml2pdf import pisa
from openpyxl import Workbook

BASE_DIR = Path(__file__).resolve().parents[2]
PUBLIC_DIR = BASE_DIR / "public"
DB_PATH = BASE_DIR / "backend" / "app" / "scanner.db"
EXPORT_DIR = BASE_DIR / "backend" / "exports"
EXPORT_DIR.mkdir(parents=True, exist_ok=True)

DATABASE_URL = f"sqlite:///{DB_PATH}"
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine)
Base = declarative_base()

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 13_6) AppleWebKit/605.1.15 Version/17.0 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/123.0.0.0 Safari/537.36",
]

BUSINESS_EMAIL_EXCLUDE_PREFIXES = ("noreply", "no-reply", "donotreply", "example", "test")
THIRD_PARTY_EMAIL_DOMAINS = {"facebook.com", "instagram.com", "linkedin.com", "twitter.com", "youtube.com"}
ALLOWED_PATH_HINTS = ["", "/contact", "/about", "/impressum", "/legal"]
EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")


class SearchSession(Base):
    __tablename__ = "search_sessions"
    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    params = Column(JSON, nullable=False)
    status = Column(String, nullable=False, default="running")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class CompanyResult(Base):
    __tablename__ = "company_results"
    id = Column(Integer, primary_key=True, autoincrement=True)
    search_id = Column(String, nullable=False, index=True)
    company_name = Column(String, nullable=False)
    website = Column(String, nullable=True)
    email = Column(String, nullable=True)
    country = Column(String, nullable=True)
    city = Column(String, nullable=True)
    status = Column(String, nullable=False)
    reason = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


Base.metadata.create_all(bind=engine)


class SearchRequest(BaseModel):
    keyword: str = Field(min_length=2)
    country: str = Field(min_length=2)
    city: str = Field(min_length=1)
    scope: str = Field(pattern="^(google_only|internet_only|all)$")


class ProgressBroker:
    def __init__(self) -> None:
        self.queues: Dict[str, List[asyncio.Queue]] = defaultdict(list)

    async def publish(self, search_id: str, payload: Dict[str, Any]) -> None:
        for q in self.queues.get(search_id, []):
            await q.put(payload)

    async def subscribe(self, search_id: str):
        q: asyncio.Queue = asyncio.Queue()
        self.queues[search_id].append(q)
        try:
            while True:
                item = await q.get()
                yield item
                if item.get("event") == "done":
                    break
        finally:
            self.queues[search_id].remove(q)


broker = ProgressBroker()

app = FastAPI(title="Company Email Discovery")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount("/public", StaticFiles(directory=str(PUBLIC_DIR)), name="public")


@dataclass
class BusinessCandidate:
    name: str
    website: Optional[str]
    city: str
    country: str


def normalize_domain(website: str) -> str:
    parsed = urlparse(website)
    return parsed.netloc.lower().replace("www.", "")


def best_headers() -> Dict[str, str]:
    return {
        "User-Agent": USER_AGENTS[int(time.time()) % len(USER_AGENTS)],
        "Accept-Language": "en-US,en;q=0.9",
    }


async def robots_allows(client: httpx.AsyncClient, website: str) -> bool:
    try:
        parsed = urlparse(website)
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        res = await client.get(robots_url, timeout=7.0)
        if res.status_code != 200:
            return True
        disallow = []
        for line in res.text.splitlines():
            if line.lower().startswith("disallow:"):
                disallow.append(line.split(":", 1)[1].strip())
        return not any(path in ["/", "/*"] for path in disallow)
    except Exception:
        return True


async def google_places_candidates(req: SearchRequest, client: httpx.AsyncClient) -> List[BusinessCandidate]:
    api_key = os.getenv("GOOGLE_PLACES_API_KEY")
    if not api_key:
        return []

    query = f"{req.keyword} in {req.city}, {req.country}"
    url = "https://maps.googleapis.com/maps/api/place/textsearch/json"
    params = {"query": query, "key": api_key}
    resp = await client.get(url, params=params, timeout=20.0)
    resp.raise_for_status()
    data = resp.json()

    candidates: List[BusinessCandidate] = []
    for item in data.get("results", []):
        place_id = item.get("place_id")
        if not place_id:
            continue
        details_resp = await client.get(
            "https://maps.googleapis.com/maps/api/place/details/json",
            params={"place_id": place_id, "fields": "name,website,formatted_address", "key": api_key},
            timeout=20.0,
        )
        details_resp.raise_for_status()
        details = details_resp.json().get("result", {})
        website = details.get("website")
        if not website:
            continue
        candidates.append(BusinessCandidate(name=details.get("name", "Unknown"), website=website, city=req.city, country=req.country))
        await asyncio.sleep(0.15)
    return candidates


async def internet_candidates(req: SearchRequest, client: httpx.AsyncClient) -> List[BusinessCandidate]:
    query = quote_plus(f"{req.keyword} {req.city} {req.country} official website")
    url = f"https://duckduckgo.com/html/?q={query}"
    resp = await client.get(url, headers=best_headers(), timeout=20.0)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    seen: Set[str] = set()
    candidates: List[BusinessCandidate] = []
    for res in soup.select(".result")[:25]:
        title = res.select_one(".result__title")
        href_tag = res.select_one("a.result__a")
        if not href_tag:
            continue
        href = href_tag.get("href")
        if not href or not href.startswith("http"):
            continue
        domain = normalize_domain(href)
        if domain in seen:
            continue
        seen.add(domain)
        name = title.get_text(strip=True) if title else domain
        candidates.append(BusinessCandidate(name=name, website=href, city=req.city, country=req.country))
    return candidates


def is_valid_business_email(email: str, domain: str) -> bool:
    local, _, host = email.lower().partition("@")
    if not host or local.startswith(BUSINESS_EMAIL_EXCLUDE_PREFIXES):
        return False
    if host in THIRD_PARTY_EMAIL_DOMAINS:
        return False
    return host.endswith(domain)


def has_mx_record(domain: str) -> bool:
    try:
        socket.getaddrinfo(domain, 25)
        return True
    except socket.gaierror:
        return False


async def extract_business_email(client: httpx.AsyncClient, website: str) -> Tuple[Optional[str], str]:
    domain = normalize_domain(website)
    if not await robots_allows(client, website):
        return None, "robots_disallow"

    emails_found: Set[str] = set()
    for path in ALLOWED_PATH_HINTS:
        target = urljoin(website.rstrip("/") + "/", path.lstrip("/")) if path else website
        try:
            resp = await client.get(target, headers=best_headers(), timeout=15.0, follow_redirects=True)
            if resp.status_code >= 400:
                continue
            for email in set(EMAIL_REGEX.findall(resp.text)):
                email = email.strip().lower()
                if is_valid_business_email(email, domain):
                    emails_found.add(email)
        except Exception:
            continue
        await asyncio.sleep(0.1)

    if not emails_found:
        return None, "no_email_found"

    sorted_emails = sorted(emails_found)
    for email in sorted_emails:
        host = email.split("@", 1)[1]
        if has_mx_record(host):
            return email, "success"
    return sorted_emails[0], "mx_unverified"


async def persist_result(db: Session, search_id: str, candidate: BusinessCandidate, email: Optional[str], status: str, reason: Optional[str]) -> None:
    item = CompanyResult(
        search_id=search_id,
        company_name=candidate.name,
        website=candidate.website,
        email=email,
        country=candidate.country,
        city=candidate.city,
        status=status,
        reason=reason,
    )
    db.add(item)
    db.commit()


async def run_scan(search_id: str, req: SearchRequest) -> None:
    db = SessionLocal()
    counters = {"total_businesses": 0, "websites_visited": 0, "emails_extracted": 0, "failed_or_skipped": 0}

    try:
        async with httpx.AsyncClient() as client:
            candidates: List[BusinessCandidate] = []
            if req.scope in {"google_only", "all"}:
                with contextlib.suppress(Exception):
                    candidates.extend(await google_places_candidates(req, client))
            if req.scope in {"internet_only", "all"}:
                with contextlib.suppress(Exception):
                    candidates.extend(await internet_candidates(req, client))

            unique_domains: Set[str] = set()
            filtered: List[BusinessCandidate] = []
            for c in candidates:
                if not c.website:
                    continue
                domain = normalize_domain(c.website)
                if domain in unique_domains:
                    continue
                unique_domains.add(domain)
                filtered.append(c)

            counters["total_businesses"] = len(filtered)
            await broker.publish(search_id, {"event": "progress", **counters})

            for candidate in filtered:
                if not candidate.website:
                    counters["failed_or_skipped"] += 1
                    continue
                counters["websites_visited"] += 1
                try:
                    email, reason = await extract_business_email(client, candidate.website)
                    if email:
                        counters["emails_extracted"] += 1
                        status = "success"
                    else:
                        status = "no_email"
                        counters["failed_or_skipped"] += 1
                    await persist_result(db, search_id, candidate, email, status, reason)
                except Exception as exc:
                    counters["failed_or_skipped"] += 1
                    await persist_result(db, search_id, candidate, None, "inaccessible", str(exc))

                await broker.publish(search_id, {"event": "progress", **counters})
                await asyncio.sleep(0.25)

            session = db.query(SearchSession).filter(SearchSession.id == search_id).first()
            if session:
                session.status = "done"
                db.commit()

            await broker.publish(search_id, {"event": "done", **counters})
    finally:
        db.close()


@app.get("/", response_class=HTMLResponse)
async def home() -> HTMLResponse:
    return HTMLResponse((PUBLIC_DIR / "index.html").read_text())


@app.post("/api/scans")
async def create_scan(req: SearchRequest) -> Dict[str, str]:
    search_id = str(uuid.uuid4())
    name = f"{req.city}_{datetime.utcnow().date().isoformat()}"

    db = SessionLocal()
    db.add(SearchSession(id=search_id, name=name, params=req.model_dump(), status="running"))
    db.commit()
    db.close()

    asyncio.create_task(run_scan(search_id, req))
    return {"search_id": search_id, "search_name": name}


@app.get("/api/scans/{search_id}/progress")
async def scan_progress(search_id: str):
    async def event_stream():
        async for event in broker.subscribe(search_id):
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/api/scans/{search_id}/results")
async def scan_results(search_id: str, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=50)):
    db = SessionLocal()
    total = db.query(func.count(CompanyResult.id)).filter(CompanyResult.search_id == search_id).scalar()
    rows = (
        db.query(CompanyResult)
        .filter(CompanyResult.search_id == search_id)
        .order_by(CompanyResult.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    db.close()
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [
            {
                "id": r.id,
                "company_name": r.company_name,
                "website": r.website,
                "email": r.email,
                "country": r.country,
                "city": r.city,
                "status": r.status,
                "reason": r.reason,
            }
            for r in rows
        ],
    }


@app.get("/api/scans")
async def list_scans():
    db = SessionLocal()
    rows = db.query(SearchSession).order_by(SearchSession.created_at.desc()).all()
    db.close()
    return [
        {
            "id": r.id,
            "name": r.name,
            "params": r.params,
            "status": r.status,
            "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]


@app.delete("/api/scans/{search_id}")
async def delete_scan(search_id: str):
    db = SessionLocal()
    db.query(CompanyResult).filter(CompanyResult.search_id == search_id).delete()
    deleted = db.query(SearchSession).filter(SearchSession.id == search_id).delete()
    db.commit()
    db.close()
    if not deleted:
        raise HTTPException(status_code=404, detail="Search not found")
    return {"status": "deleted"}


@app.get("/api/scans/{search_id}/export.xlsx")
async def export_xlsx(search_id: str):
    db = SessionLocal()
    rows = db.query(CompanyResult).filter(CompanyResult.search_id == search_id).all()
    db.close()

    wb = Workbook()
    ws = wb.active
    ws.title = "Results"
    ws.append(["Company Name", "Website", "Email", "Country", "City", "Status"])
    for r in rows:
        ws.append([r.company_name, r.website, r.email, r.country, r.city, r.status])

    out_file = EXPORT_DIR / f"{search_id}.xlsx"
    wb.save(out_file)
    return FileResponse(out_file, filename=f"{search_id}.xlsx")


@app.get("/api/scans/{search_id}/export.pdf")
async def export_pdf(search_id: str):
    db = SessionLocal()
    rows = db.query(CompanyResult).filter(CompanyResult.search_id == search_id).all()
    db.close()

    html = ["<h2>Company Email Discovery Results</h2>", "<table border='1' cellpadding='4' cellspacing='0'>"]
    html.append("<tr><th>Company</th><th>Website</th><th>Email</th><th>Country</th><th>City</th><th>Status</th></tr>")
    for r in rows:
        html.append(f"<tr><td>{r.company_name}</td><td>{r.website or ''}</td><td>{r.email or ''}</td><td>{r.country or ''}</td><td>{r.city or ''}</td><td>{r.status}</td></tr>")
    html.append("</table>")

    out_file = EXPORT_DIR / f"{search_id}.pdf"
    with open(out_file, "wb") as f:
        pisa.CreatePDF("".join(html), dest=f)
    return FileResponse(out_file, filename=f"{search_id}.pdf")
