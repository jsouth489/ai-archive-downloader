# Run the archive manager in a container, for example on a NAS.
#   docker build -t ai-archive .
#   docker run -p 127.0.0.1:8765:8765 -v /path/to/archive:/archive -v ai-archive-data:/app/data ai-archive
# Release builds are also published as ghcr.io/<owner>/<repo>:<version> (see packaging/README.md).
# Publish the port on 127.0.0.1 only. Anyone who can reach the port can drive the app,
# so it must not be reachable from the network unless team mode and a reverse proxy protect it.
FROM python:3.13-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends git curl \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home archive
WORKDIR /app
COPY requirements.lock ./
RUN python -m pip install --no-cache-dir --require-hashes -r requirements.lock \
    && python -m pip install --no-cache-dir "huggingface_hub[cli]>=2.7,<3" "hf_xet>=1.8,<2"
COPY app ./app
COPY static ./static
# The shipped catalog lives with the code, not in the data volume, so an upgrade is never
# hidden by an old copy left in /app/data.
COPY data/catalog.json ./app/shipped/catalog.json
RUN mkdir -p /app/data && chown -R archive:archive /app
USER archive

ENV AI_ARCHIVE_BASE=/archive \
    AI_ARCHIVE_DATA_DIR=/app/data \
    AI_ARCHIVE_AUTOSTART=1
EXPOSE 8765
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8765/api/health', timeout=4).status == 200 else 1)"
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8765"]
