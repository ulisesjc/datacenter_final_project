FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir google-cloud-storage==2.18.2
COPY sidecar/worldstore.py sidecar/worldsync.py ./
ENTRYPOINT ["python", "/app/worldsync.py"]
CMD ["idle"]
