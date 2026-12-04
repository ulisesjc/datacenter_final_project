FROM python:3.12-slim
WORKDIR /app
COPY api/constraints.txt /tmp/constraints.txt
RUN pip install --no-cache-dir google-cloud-storage -c /tmp/constraints.txt
COPY sidecar/worldstore.py sidecar/worldsync.py ./
ENTRYPOINT ["python", "/app/worldsync.py"]
CMD ["idle"]
