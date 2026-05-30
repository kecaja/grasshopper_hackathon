import base64
import json
import re
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pypdf import PdfReader

from config import settings


BASE_DIR = Path(__file__).resolve().parent
ONBOARDING_SPEC_PATH = BASE_DIR / "kart.json"

app = FastAPI(title="FlatWise MVP")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
def home() -> FileResponse:
    return FileResponse("static/index.html")


@app.get("/api/onboarding-spec")
def onboarding_spec() -> dict[str, Any]:
    try:
        return json.loads(ONBOARDING_SPEC_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=500, detail="Could not load onboarding specification.") from exc


@app.post("/api/analyze")
async def analyze_flat(
    url: str = Form(...),
    notes: str = Form(""),
    floor_plan: UploadFile | None = File(None),
) -> dict[str, Any]:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(status_code=400, detail="Please provide a valid http(s) URL.")

    openrouter_api_key = sanitize_openrouter_api_key(settings.openrouter_api_key)
    if not openrouter_api_key:
        raise HTTPException(
            status_code=400,
            detail="OPENROUTER_API_KEY is not set. Add it to your .env and restart the server.",
        )
    if openrouter_api_key in {"sk-your-key", "sk-or-your-key"} or len(openrouter_api_key) < 32:
        raise HTTPException(
            status_code=400,
            detail="OPENROUTER_API_KEY looks like a placeholder or is too short. Paste a real OpenRouter key into .env and restart the server.",
        )

    listing = await extract_listing(url)
    uploaded_file = await read_uploaded_file(floor_plan)

    report = await create_openrouter_report(url, listing, notes, uploaded_file, openrouter_api_key)
    return {"listing": listing, "report": report}


async def extract_listing(url: str) -> dict[str, Any]:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
        ),
        "Accept-Language": "pl-PL,pl;q=0.9,en;q=0.8",
    }

    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=settings.request_timeout_seconds,
            headers=headers,
        ) as client:
            response = await client.get(url)
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=422, detail=f"Could not fetch listing: {exc}") from exc

    soup = BeautifulSoup(response.text, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "iframe", "header", "footer", "nav"]):
        tag.decompose()

    title = clean_text(soup.title.get_text(" ", strip=True) if soup.title else "")
    description = ""
    meta_description = soup.find("meta", attrs={"name": "description"})
    if meta_description and meta_description.get("content"):
        description = clean_text(meta_description["content"])

    text_parts: list[str] = []
    for selector in ["h1", "h2", "h3", "p", "li", "td", "th"]:
        for node in soup.select(selector):
            value = clean_text(node.get_text(" ", strip=True))
            if value and len(value) > 2:
                text_parts.append(value)

    deduped_text = dedupe_preserve_order(text_parts)
    page_text = "\n".join(deduped_text)
    page_text = page_text[:18000]

    images = []
    for image in soup.find_all("img"):
        src = image.get("src") or image.get("data-src") or image.get("data-lazy-src")
        if not src:
            continue
        image_url = urljoin(url, src)
        alt = clean_text(image.get("alt") or "")
        images.append({"url": image_url, "alt": alt, "score": floor_plan_score(image_url, alt)})

    images.sort(key=lambda item: item["score"], reverse=True)

    return {
        "url": url,
        "title": title,
        "description": description,
        "text": page_text,
        "images": images[:18],
        "extraction_quality": assess_extraction_quality(page_text, images),
    }


async def read_uploaded_file(upload: UploadFile | None) -> dict[str, Any] | None:
    if not upload:
        return None

    content = await upload.read()
    if len(content) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="Floor plan file is too large.")

    content_type = upload.content_type or "application/octet-stream"
    result: dict[str, Any] = {
        "filename": upload.filename,
        "content_type": content_type,
        "size_bytes": len(content),
    }

    if content_type.startswith("image/"):
        encoded = base64.b64encode(content).decode("ascii")
        result["image_data_url"] = f"data:{content_type};base64,{encoded}"
    elif content_type == "application/pdf" or (upload.filename or "").lower().endswith(".pdf"):
        result["pdf_text"] = extract_pdf_text(content)
    else:
        raise HTTPException(
            status_code=400,
            detail="Upload a floor plan as PNG, JPG, WebP, or PDF.",
        )

    return result


def extract_pdf_text(content: bytes) -> str:
    try:
        reader = PdfReader(BytesIO(content))
        pages = []
        for page in reader.pages[:6]:
            pages.append(page.extract_text() or "")
        return clean_text("\n".join(pages))[:8000]
    except Exception:
        return ""


async def create_openrouter_report(
    url: str,
    listing: dict[str, Any],
    notes: str,
    uploaded_file: dict[str, Any] | None,
    api_key: str,
) -> dict[str, Any]:
    prompt = build_prompt(url, listing, notes, uploaded_file)

    content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    if uploaded_file and uploaded_file.get("image_data_url"):
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": uploaded_file["image_data_url"]},
            }
        )

    messages = [
        {
            "role": "system",
            "content": (
                "You are an honest Polish residential real-estate analyst. "
                "Separate facts from judgment. Do not invent details. "
                "If evidence is weak, say so directly."
            ),
        },
        {"role": "user", "content": content},
    ]

    payload: dict[str, Any] = {
        "model": settings.openrouter_model,
        "messages": messages,
        "response_format": {"type": "json_object"},
    }

    data = await post_openrouter_chat_completion(payload, api_key)
    output_text = data.get("choices", [{}])[0].get("message", {}).get("content") or ""
    return parse_report(output_text)


async def post_openrouter_chat_completion(
    payload: dict[str, Any],
    api_key: str,
) -> dict[str, Any]:
    url = f"{settings.openrouter_base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": settings.app_url,
        "X-Title": settings.app_name,
        "Content-Type": "application/json",
    }

    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(url, headers=headers, json=payload)
        if response.status_code >= 400 and "response_format" in payload:
            fallback_payload = dict(payload)
            fallback_payload.pop("response_format", None)
            response = await client.post(url, headers=headers, json=fallback_payload)

    if response.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail=f"OpenRouter request failed: {response.status_code} - {response.text}",
        )

    try:
        return response.json()
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=502,
            detail="OpenRouter returned a non-JSON response.",
        ) from exc


def build_prompt(
    url: str,
    listing: dict[str, Any],
    notes: str,
    uploaded_file: dict[str, Any] | None,
) -> str:
    uploaded_summary = "No floor plan uploaded."
    if uploaded_file:
        if uploaded_file.get("image_data_url"):
            uploaded_summary = (
                f"User uploaded an image floor plan named {uploaded_file.get('filename')}."
            )
        elif uploaded_file.get("pdf_text"):
            uploaded_summary = (
                f"User uploaded a PDF named {uploaded_file.get('filename')}. "
                f"Extracted PDF text:\n{uploaded_file.get('pdf_text')}"
            )
        else:
            uploaded_summary = (
                f"User uploaded {uploaded_file.get('filename')}, but no readable content was extracted."
            )

    return f"""
Analyze this Polish new-build flat listing for a buyer.

Listing URL:
{url}

User notes:
{notes or "None"}

Scraped listing evidence:
{json.dumps(listing, ensure_ascii=False, indent=2)}

Uploaded floor plan evidence:
{uploaded_summary}

Return ONLY valid JSON with this shape:
{{
  "verdict": "Good choice | Maybe | Avoid | Needs more due diligence",
  "confidence": 0-100,
  "one_sentence": "short plain-English recommendation",
  "facts_found": ["verifiable fact from the evidence"],
  "layout_analysis": {{
    "score": 0-10,
    "positives": ["..."],
    "risks": ["..."],
    "missing_information": ["..."]
  }},
  "location_analysis": {{
    "score": 0-10,
    "positives": ["..."],
    "risks": ["..."],
    "missing_information": ["..."]
  }},
  "financial_resale_view": {{
    "score": 0-10,
    "positives": ["..."],
    "risks": ["..."],
    "missing_information": ["..."]
  }},
  "deal_breakers": ["..."],
  "questions_for_developer": ["..."],
  "due_diligence_next_steps": ["..."],
  "what_would_change_my_mind": ["..."],
  "source_notes": ["mention which claims came from scraped listing, uploaded floor plan, or listing URL"]
}}

Rules:
- Be direct and skeptical.
- Do not assume the flat is good just because the listing text is positive.
- For location, analyze only what can be inferred from scraped listing text and URL. If address is missing, mark uncertainty.
- For layout, use the uploaded image if present. If only text is available, explain the limitation.
- Include Polish-market buyer checks: KW/land title, developer agreement, rachunek powierniczy, parking/storage costs, noise, sun exposure, HOA/admin fees, handover standard, and surrounding planned development.
""".strip()


def get_response_text(response: Any) -> str:
    if hasattr(response, "output_text") and response.output_text:
        return response.output_text

    chunks: list[str] = []
    for item in getattr(response, "output", []) or []:
        for content in getattr(item, "content", []) or []:
            text = getattr(content, "text", None)
            if text:
                chunks.append(text)
    return "\n".join(chunks)


def parse_report(text: str) -> dict[str, Any]:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                pass
    return {
        "verdict": "Needs more due diligence",
        "confidence": 25,
        "one_sentence": "The model response could not be parsed as structured JSON.",
        "raw_response": text,
    }


def sanitize_openrouter_api_key(value: str | None) -> str:
    if not value:
        return ""
    value = value.strip().strip('"').strip("'")
    if value.lower().startswith("bearer "):
        value = value[7:].strip()
    return value


def clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def dedupe_preserve_order(values: list[str]) -> list[str]:
    seen: set[str] = set()
    output: list[str] = []
    for value in values:
        normalized = value.lower()
        if normalized in seen:
            continue
        seen.add(normalized)
        output.append(value)
    return output


def floor_plan_score(url: str, alt: str) -> int:
    haystack = f"{url} {alt}".lower()
    keywords = ["rzut", "plan", "floor", "mieszkan", "lokal", "rzuty", "karta"]
    return sum(1 for keyword in keywords if keyword in haystack)


def assess_extraction_quality(text: str, images: list[dict[str, Any]]) -> str:
    if len(text) > 2500 and images:
        return "good"
    if len(text) > 800:
        return "partial"
    return "weak"
