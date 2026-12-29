FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
WORKDIR /app
COPY requirements-web.txt .
RUN pip install --no-cache-dir --only-binary=:all: -r requirements-web.txt && groupadd -g 10001 cleaner && useradd -u 10001 -g cleaner -M -s /usr/sbin/nologin cleaner
COPY web_server.py .
COPY web/ web/
COPY tests/ tests/
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=20s --start-period=120s --retries=5 CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=15).close()"]
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--worker-class", "sync", "--backlog", "8", "--timeout", "120", "--max-requests", "100", "--max-requests-jitter", "20", "--worker-tmp-dir", "/tmp", "web_server:app"]
