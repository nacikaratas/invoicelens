# Build context is the repository root (the image also carries db/migrations).
FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 MIGRATIONS_DIR=/srv/migrations
WORKDIR /srv
COPY api/requirements.txt .
RUN pip install -r requirements.txt
COPY api/invoicelens ./invoicelens
COPY db/migrations ./migrations
RUN useradd -m svc && chown -R svc /srv
USER svc
EXPOSE 8000
HEALTHCHECK --interval=5s --timeout=3s --retries=20 CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8000/health')"
CMD ["python", "-m", "invoicelens", "serve", "--port", "8000"]
