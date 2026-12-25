FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 1000 wedding \
    && useradd --uid 1000 --gid 1000 --no-create-home wedding \
    && mkdir /data /photos \
    && chown wedding:wedding /data /photos
COPY --chown=wedding:wedding app.py wsgi.py printing.py ./
COPY --chown=wedding:wedding templates ./templates
COPY --chown=wedding:wedding static ./static
USER wedding
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3)"
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "2", "--timeout", "180", "--no-control-socket", "--access-logfile", "-", "--error-logfile", "-", "wsgi:app"]
