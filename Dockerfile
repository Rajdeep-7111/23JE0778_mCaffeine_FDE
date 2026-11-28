FROM python:3.12-slim

# Tesseract is only needed for the OCR fallback (scanned / garbled PDFs).
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OMP_THREAD_LIMIT=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY potrack ./potrack

RUN useradd --system --create-home potrack
USER potrack
EXPOSE 8000
# Render passes $PORT. Proxy headers so the app sees https and the real client IP (login throttling).
CMD ["sh", "-c", "exec uvicorn potrack.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips '*'"]
