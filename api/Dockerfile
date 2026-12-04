# Build from the repo root:  docker build -f api/Dockerfile -t mc-api:dev .
FROM python:3.12-slim
WORKDIR /app
COPY api/requirements.txt api/constraints.txt ./
# constraints.txt pins every package (incl. transitive) to versions known to work together,
# so a new upstream release can't break a rebuild. Regenerate deliberately with `pip freeze`.
RUN pip install --no-cache-dir -r requirements.txt -c constraints.txt
# worldstore/worldsync are shared with the sidecar (used for purge + the fake orchestrator)
COPY sidecar/worldstore.py sidecar/worldsync.py /app/lib/
COPY api/app /app/app
ENV PYTHONPATH=/app:/app/lib \
    DB_PATH=/data/servers.db
EXPOSE 8000
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
