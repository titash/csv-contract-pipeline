FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CSV_HOST=0.0.0.0 \
    CSV_PORT=8000 \
    CSV_OUT=/data

RUN useradd --create-home --uid 10001 app \
    && mkdir /data && chown app /data
WORKDIR /app
COPY requirements-db.txt .
RUN pip install --no-cache-dir -r requirements-db.txt
COPY --chown=app csv_contract/ csv_contract/
COPY --chown=app contracts/ contracts/
COPY --chown=app samples/ samples/
COPY --chown=app web/ web/
COPY --chown=app app.py .

USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
CMD ["python", "app.py"]
