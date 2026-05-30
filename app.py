import base64
import json
import mimetypes
import re
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
import fitz
from bs4 import BeautifulSoup
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageFilter, ImageOps
from pypdf import PdfReader

from config import settings


BASE_DIR = Path(__file__).resolve().parent
ONBOARDING_SPEC_PATH = BASE_DIR / "kart.json"
NANOBANANA_PROMPT = (
    "Create a 3d interior visualization from this architectural floor plan. "
    "Show the apartment interior as an isometric cutaway or top-down 3d view, "
    "with rooms, walls, furniture, finishes, and natural light visible. "
    "Do not create an exterior building facade or outside view."
)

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
        raise HTTPException(status_code=500, detail="Nie udało się wczytać konfiguracji onboardingu.") from exc


@app.post("/api/analyze")
async def analyze_flat(
    url: str = Form(...),
    notes: str = Form(""),
    floor_plan: UploadFile | None = File(None),
) -> dict[str, Any]:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(status_code=400, detail="Podaj poprawny adres URL zaczynający się od http(s).")

    openrouter_api_key = sanitize_openrouter_api_key(settings.openrouter_api_key)
    if not openrouter_api_key:
        raise HTTPException(
            status_code=400,
            detail="Brakuje OPENROUTER_API_KEY. Dodaj klucz do .env i uruchom serwer ponownie.",
        )
    if openrouter_api_key in {"sk-your-key", "sk-or-your-key"} or len(openrouter_api_key) < 32:
        raise HTTPException(
            status_code=400,
            detail="OPENROUTER_API_KEY wygląda jak placeholder albo jest za krótki. Wklej prawdziwy klucz do .env i uruchom serwer ponownie.",
        )

    listing = await extract_listing(url)
    uploaded_file = await read_uploaded_file(floor_plan)
    visualization = await create_floor_plan_visualization(uploaded_file)

    report = await create_openrouter_report(url, listing, notes, uploaded_file, openrouter_api_key)
    return {"listing": listing, "report": report, "visualization": visualization}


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
        raise HTTPException(status_code=422, detail=f"Nie udało się pobrać oferty: {exc}") from exc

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
        raise HTTPException(status_code=413, detail="Plik z rzutem jest za duży.")

    content_type = upload.content_type or "application/octet-stream"
    result: dict[str, Any] = {
        "filename": upload.filename,
        "content_type": content_type,
        "size_bytes": len(content),
    }

    if content_type.startswith("image/"):
        image = prepare_uploaded_plan_image(content)
        encoded = base64.b64encode(image["data"]).decode("ascii")
        result["image_data_url"] = f"data:{content_type};base64,{base64.b64encode(content).decode('ascii')}"
        result["floor_plan_image_data_url"] = f"data:{image['mime_type']};base64,{encoded}"
        result["floor_plan_image_source"] = image["source"]
        result["floor_plan_image_name"] = image["name"]
        result["floor_plan_image_size_bytes"] = len(image["data"])
    elif content_type == "application/pdf" or (upload.filename or "").lower().endswith(".pdf"):
        pdf_result = extract_pdf_content(content)
        result.update(pdf_result)
    else:
        raise HTTPException(
            status_code=400,
            detail="Dodaj rzut jako PNG, JPG, WebP albo PDF.",
        )

    return result


def prepare_uploaded_plan_image(content: bytes) -> dict[str, Any]:
    try:
        image = Image.open(BytesIO(content))
        image = ImageOps.exif_transpose(image).convert("RGB")
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Nie udało się odczytać przesłanego obrazu rzutu.") from exc

    cropped = crop_architectural_drawing(image)
    normalized = normalize_plan_image(cropped)
    return {
        "data": image_to_png_bytes(normalized),
        "mime_type": "image/png",
        "name": "uploaded-plan-crop.png",
        "source": "uploaded_image_crop",
    }


def extract_pdf_content(content: bytes) -> dict[str, Any]:
    try:
        reader = PdfReader(BytesIO(content))
    except Exception:
        return {"pdf_text": "", "floor_plan_image_error": "Nie udało się odczytać PDF."}

    pages = []
    for page in reader.pages[:6]:
        pages.append(page.extract_text() or "")

    result: dict[str, Any] = {"pdf_text": clean_text("\n".join(pages))[:8000]}
    image = render_likely_floor_plan_page(content)

    if image:
        encoded = base64.b64encode(image["data"]).decode("ascii")
        result.update(
            {
                "floor_plan_image_data_url": f"data:{image['mime_type']};base64,{encoded}",
                "floor_plan_image_source": image["source"],
                "floor_plan_image_name": image["name"],
                "floor_plan_image_page": image["page"],
                "floor_plan_image_size_bytes": len(image["data"]),
            }
        )
    else:
        result["floor_plan_image_error"] = "Nie udało się wyrenderować i przyciąć grafiki rzutu z PDF."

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


def extract_likely_floor_plan_image(reader: PdfReader) -> dict[str, Any] | None:
    best: dict[str, Any] | None = None
    for page_index, page in enumerate(reader.pages[:6], start=1):
        try:
            page_images = list(getattr(page, "images", []) or [])
        except Exception:
            continue

        for image_index, image in enumerate(page_images, start=1):
            data = getattr(image, "data", b"") or b""
            if len(data) < 8000:
                continue

            name = getattr(image, "name", "") or f"page-{page_index}-image-{image_index}"
            mime_type = image_mime_type(name)
            score = len(data) + floor_plan_score(name, "") * 100000
            candidate = {
                "data": data,
                "mime_type": mime_type,
                "name": name,
                "page": page_index,
                "score": score,
                "source": "pdf_embedded_image",
            }
            if not best or candidate["score"] > best["score"]:
                best = candidate

    return best


def render_likely_floor_plan_page(content: bytes) -> dict[str, Any] | None:
    try:
        document = fitz.open(stream=content, filetype="pdf")
    except Exception:
        return None

    best: dict[str, Any] | None = None
    for page_index in range(min(document.page_count, 6)):
        page = document.load_page(page_index)
        text = clean_text(page.get_text("text") or "")
        pixmap = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
        rendered = Image.open(BytesIO(pixmap.tobytes("png"))).convert("RGB")
        cropped = crop_architectural_drawing(rendered)
        normalized = normalize_plan_image(cropped)
        data = image_to_png_bytes(normalized)

        crop_area = cropped.width * cropped.height
        page_area = rendered.width * rendered.height
        score = (
            floor_plan_score("", text) * 1_000_000
            + len(page.get_images(full=True)) * 100_000
            + int((crop_area / max(page_area, 1)) * 100_000)
            + crop_area
        )
        candidate = {
            "data": data,
            "mime_type": "image/png",
            "name": f"architectural-drawing-page-{page_index + 1}.png",
            "page": page_index + 1,
            "score": score,
            "source": "pdf_rendered_cropped_page",
        }
        if not best or candidate["score"] > best["score"]:
            best = candidate

    document.close()
    return best


def crop_architectural_drawing(image: Image.Image) -> Image.Image:
    image = image.convert("RGB")
    detection = image.copy()
    detection.thumbnail((900, 900), Image.Resampling.LANCZOS)
    grayscale = ImageOps.grayscale(detection)
    threshold = estimate_plan_threshold(grayscale)
    mask = grayscale.point(lambda pixel: 255 if pixel < threshold else 0, mode="L")
    mask = mask.filter(ImageFilter.MaxFilter(11))
    component_bbox = largest_mask_component_bbox(mask)
    bbox = component_bbox or mask.getbbox()
    if not bbox:
        return normalize_plan_image(image)

    scale_x = image.width / detection.width
    scale_y = image.height / detection.height
    left, top, right, bottom = bbox
    mapped = (
        int(left * scale_x),
        int(top * scale_y),
        int(right * scale_x),
        int(bottom * scale_y),
    )
    return image.crop(expand_bbox(mapped, image.size, 0.04))


def estimate_plan_threshold(grayscale: Image.Image) -> int:
    histogram = grayscale.histogram()
    total = max(sum(histogram), 1)
    cumulative = 0
    percentile_88 = 245
    for value, count in enumerate(histogram):
        cumulative += count
        if cumulative / total >= 0.88:
            percentile_88 = value
            break
    return max(170, min(245, percentile_88 - 8))


def largest_mask_component_bbox(mask: Image.Image) -> tuple[int, int, int, int] | None:
    width, height = mask.size
    data = mask.load()
    visited: set[tuple[int, int]] = set()
    best_bbox: tuple[int, int, int, int] | None = None
    best_area = 0

    for y in range(height):
        for x in range(width):
            if data[x, y] == 0 or (x, y) in visited:
                continue

            stack = [(x, y)]
            visited.add((x, y))
            min_x = max_x = x
            min_y = max_y = y
            count = 0

            while stack:
                current_x, current_y = stack.pop()
                count += 1
                min_x = min(min_x, current_x)
                max_x = max(max_x, current_x)
                min_y = min(min_y, current_y)
                max_y = max(max_y, current_y)

                for next_x, next_y in (
                    (current_x + 1, current_y),
                    (current_x - 1, current_y),
                    (current_x, current_y + 1),
                    (current_x, current_y - 1),
                ):
                    if (
                        next_x < 0
                        or next_y < 0
                        or next_x >= width
                        or next_y >= height
                        or (next_x, next_y) in visited
                        or data[next_x, next_y] == 0
                    ):
                        continue
                    visited.add((next_x, next_y))
                    stack.append((next_x, next_y))

            bbox_area = (max_x - min_x + 1) * (max_y - min_y + 1)
            if count > 120 and bbox_area > best_area:
                best_area = bbox_area
                best_bbox = (min_x, min_y, max_x + 1, max_y + 1)

    if not best_bbox:
        return None
    if best_area < width * height * 0.04:
        return None
    return best_bbox


def expand_bbox(
    bbox: tuple[int, int, int, int],
    image_size: tuple[int, int],
    margin_ratio: float,
) -> tuple[int, int, int, int]:
    left, top, right, bottom = bbox
    width, height = image_size
    margin = int(max(right - left, bottom - top) * margin_ratio)
    return (
        max(0, left - margin),
        max(0, top - margin),
        min(width, right + margin),
        min(height, bottom + margin),
    )


def normalize_plan_image(image: Image.Image) -> Image.Image:
    image = image.convert("RGB")
    max_side = 1800
    if max(image.size) > max_side:
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    return image


def image_to_png_bytes(image: Image.Image) -> bytes:
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


def image_mime_type(filename: str) -> str:
    guessed, _ = mimetypes.guess_type(filename)
    if guessed and guessed.startswith("image/"):
        return guessed
    return "image/png"


async def create_openrouter_report(
    url: str,
    listing: dict[str, Any],
    notes: str,
    uploaded_file: dict[str, Any] | None,
    api_key: str,
) -> dict[str, Any]:
    prompt = build_prompt(url, listing, notes, uploaded_file)

    content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    floor_plan_image_data_url = uploaded_file.get("floor_plan_image_data_url") if uploaded_file else None
    if floor_plan_image_data_url:
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": floor_plan_image_data_url},
            }
        )

    messages = [
        {
            "role": "system",
            "content": (
                "Jesteś rzetelnym analitykiem polskiego rynku mieszkaniowego. "
                "Oddzielasz fakty od oceny, nie zmyślasz danych i jasno mówisz, gdy dowody są słabe."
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


async def create_floor_plan_visualization(uploaded_file: dict[str, Any] | None) -> dict[str, Any]:
    if not uploaded_file:
        return {
            "status": "skipped",
            "message": "Nie dodano rzutu, więc nie można przygotować wizualizacji 3D.",
        }

    floor_plan_image_data_url = uploaded_file.get("floor_plan_image_data_url")
    if not floor_plan_image_data_url:
        return {
            "status": "skipped",
            "message": uploaded_file.get("floor_plan_image_error")
            or "Nie udało się zidentyfikować grafiki rzutu w przesłanym pliku.",
        }

    api_key = sanitize_openrouter_api_key(settings.openrouter_api_key)
    if not api_key:
        return {
            "status": "not_configured",
            "message": "Brakuje OPENROUTER_API_KEY, więc wizualizacja Nano Banana nie została wygenerowana.",
            "source_image_data_url": floor_plan_image_data_url,
        }

    try:
        mime_type, image_base64 = split_data_url(floor_plan_image_data_url)
        generated = await call_nanobanana_via_openrouter(api_key, mime_type, image_base64)
        return {
            "status": "ready",
            "prompt": NANOBANANA_PROMPT,
            "image_data_url": generated["image_data_url"],
            "text": generated.get("text", ""),
            "source_image_data_url": floor_plan_image_data_url,
            "source": uploaded_file.get("floor_plan_image_source"),
        }
    except Exception as exc:
        return {
            "status": "error",
            "message": f"Nie udało się wygenerować wizualizacji 3D: {exc}",
            "source_image_data_url": floor_plan_image_data_url,
        }


async def call_nanobanana_via_openrouter(
    api_key: str,
    mime_type: str,
    image_base64: str,
) -> dict[str, str]:
    url = f"{settings.openrouter_base_url.rstrip('/')}/chat/completions"
    source_image_data_url = f"data:{mime_type};base64,{image_base64}"
    payload = {
        "model": settings.nanobanana_model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": NANOBANANA_PROMPT},
                    {
                        "type": "image_url",
                        "image_url": {"url": source_image_data_url},
                    },
                ],
            }
        ],
        "modalities": ["image", "text"],
        "image_config": {
            "aspect_ratio": "16:9",
            "image_size": "1K",
        },
        "stream": False,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": settings.app_url,
        "X-Title": settings.app_name,
        "Content-Type": "application/json",
    }

    async with httpx.AsyncClient(timeout=90) as client:
        response = await client.post(url, headers=headers, json=payload)

    if response.status_code >= 400:
        raise RuntimeError(f"OpenRouter Nano Banana zwrócił {response.status_code}: {response.text}")

    data = response.json()
    message = data.get("choices", [{}])[0].get("message", {})
    for image in message.get("images", []) or []:
        image_url = image.get("image_url", {}).get("url")
        if image_url:
            return {
                "image_data_url": image_url,
                "text": message.get("content") or "",
            }

    raise RuntimeError("OpenRouter Nano Banana nie zwrócił obrazu.")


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
            detail=f"Zapytanie do OpenRouter nie powiodło się: {response.status_code} - {response.text}",
        )

    try:
        return response.json()
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=502,
            detail="OpenRouter zwrócił odpowiedź, której nie da się odczytać jako JSON.",
        ) from exc


def build_prompt(
    url: str,
    listing: dict[str, Any],
    notes: str,
    uploaded_file: dict[str, Any] | None,
) -> str:
    uploaded_summary = "Nie dodano rzutu mieszkania."
    if uploaded_file:
        if uploaded_file.get("image_data_url"):
            uploaded_summary = (
                f"Użytkownik dodał rzut mieszkania jako obraz: {uploaded_file.get('filename')}."
            )
        elif uploaded_file.get("pdf_text"):
            uploaded_summary = (
                f"Użytkownik dodał PDF: {uploaded_file.get('filename')}. "
                f"Tekst wyodrębniony z PDF:\n{uploaded_file.get('pdf_text')}"
            )
            if uploaded_file.get("floor_plan_image_data_url"):
                uploaded_summary += (
                    "\nZ PDF wyodrębniono także grafikę, która najprawdopodobniej przedstawia rzut mieszkania."
                )
        else:
            uploaded_summary = (
                f"Użytkownik dodał {uploaded_file.get('filename')}, ale nie udało się odczytać treści."
            )

    return f"""
Przeanalizuj tę polską ofertę mieszkania od dewelopera dla osoby kupującej.

Adres oferty:
{url}

Notatki i priorytety użytkownika:
{notes or "Brak"}

Dowody pobrane ze strony oferty:
{json.dumps(listing, ensure_ascii=False, indent=2)}

Dowody z dodanego rzutu:
{uploaded_summary}

Zwróć WYŁĄCZNIE poprawny JSON w poniższym kształcie. Klucze zostaw po angielsku, ale wszystkie wartości tekstowe pisz po polsku:
{{
  "verdict": "Dobry wybór | Do rozważenia | Unikać | Wymaga dalszego sprawdzenia",
  "confidence": 0-100,
  "one_sentence": "krótka rekomendacja po polsku",
  "facts_found": ["weryfikowalny fakt z dowodów"],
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
  "source_notes": ["wskaż, które twierdzenia pochodzą ze strony oferty, rzutu albo samego adresu URL"]
}}

Zasady:
- Pisz po polsku, konkretnie i sceptycznie.
- Oddzielaj fakty od oceny. Nie dopowiadaj szczegółów, których nie ma w źródłach.
- Nie zakładaj, że mieszkanie jest dobre tylko dlatego, że opis sprzedażowy brzmi pozytywnie.
- Lokalizację oceniaj tylko na podstawie tekstu oferty i adresu URL. Jeśli brakuje adresu, nazwij niepewność.
- Układ oceniaj na podstawie rzutu, jeśli został dodany. Jeśli go nie ma, jasno opisz ograniczenie analizy.
- Uwzględnij polskie checklisty kupującego: KW, umowa deweloperska, rachunek powierniczy, koszty parkingu/komórki, hałas, nasłonecznienie, czynsz/opłaty administracyjne, standard wykończenia i planowane inwestycje w okolicy.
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
        "verdict": "Wymaga dalszego sprawdzenia",
        "confidence": 25,
        "one_sentence": "Nie udało się odczytać odpowiedzi modelu jako uporządkowanego JSON.",
        "raw_response": text,
    }


def split_data_url(data_url: str) -> tuple[str, str]:
    match = re.match(r"^data:([^;]+);base64,(.+)$", data_url, flags=re.DOTALL)
    if not match:
        raise ValueError("Niepoprawny format obrazu źródłowego.")
    return match.group(1), match.group(2)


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
