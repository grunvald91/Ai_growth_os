FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core poppler-utils tesseract-ocr tesseract-ocr-rus tesseract-ocr-eng && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
RUN pip install --no-cache-dir .[test]
COPY app ./app
COPY scripts/diagnostics/motion_baseline.py ./scripts/diagnostics/motion_baseline.py
COPY alembic ./alembic
COPY alembic.ini ./
COPY products ./products
COPY README.md ./

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
