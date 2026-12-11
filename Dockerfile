FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/models/hf

WORKDIR /app

# OCR untuk PDF hasil pindai (halaman tanpa lapisan teks): Tesseract + bahasa Inggris dan
# Indonesia. Dipanggil lewat PyMuPDF (screening/pdf_reader.py).
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-ind \
    && rm -rf /var/lib/apt/lists/*

# PyTorch versi CPU (tanpa CUDA) supaya image tetap kecil.
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch==2.15.0

COPY requirements.txt requirements-embed.txt ./
RUN pip install -r requirements.txt -r requirements-embed.txt

COPY screening ./screening
COPY app ./app
COPY criteria ./criteria
COPY sql ./sql

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
