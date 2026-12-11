FROM python:3.11-slim

# tesseract-ocr: local OCR for image attachments (no LLM call)
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates unzip tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY mcp_servers ./mcp_servers
COPY config ./config

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
