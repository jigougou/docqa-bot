FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DOCQA_DB_PATH=/app/data/kb.sqlite
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home --uid 10001 docqa \
    && mkdir -p /app/data \
    && chown docqa:docqa /app/data
COPY --chown=docqa:docqa docqa ./docqa
COPY --chown=docqa:docqa sample_docs ./sample_docs
USER docqa
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/', timeout=3)"]
CMD ["uvicorn", "docqa.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
