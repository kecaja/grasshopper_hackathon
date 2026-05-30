# FlatWise MVP

A small local web app for checking a Polish developer flat listing with OpenRouter.

## Run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Add your OPENROUTER_API_KEY to .env
uvicorn app:app --host 127.0.0.1 --port 8001 --reload
```

Then open `http://127.0.0.1:8001`.

## What the MVP does

- accepts a developer listing URL
- scrapes visible listing text and likely floor-plan image links
- accepts an uploaded PNG/JPG/WebP/PDF floor plan
- asks an OpenRouter model for a structured, skeptical buyer report over OpenRouter's Chat Completions API
- supports image floor plans when the selected OpenRouter model accepts vision input

## OpenRouter config

Use `OPENROUTER_MODEL` for the model ID, for example:

```bash
OPENROUTER_MODEL=openai/gpt-4o-mini
```

## Known MVP limits

- Some developer websites block scraping or render all listing data client-side.
- PDF floor plans are text-extracted only; image-heavy PDFs should be uploaded as images.
- Location quality depends on whether the listing exposes an address or the model can search around the development name.
