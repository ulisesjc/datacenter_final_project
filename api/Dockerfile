# Build from the repo root:  docker build -f api/Dockerfile -t mc-api:dev .
FROM python:3.12-slim
WORKDIR /app
COPY api/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# worldstore/worldsync are shared with the sidecar (used for purge + the fake orchestrator)
COPY sidecar/worldstore.py sidecar/worldsync.py /app/lib/
COPY api/app /app/app
ENV PYTHONPATH=/app:/app/lib \
    DB_PATH=/data/servers.db
EXPOSE 8000
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
