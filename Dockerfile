# Run the archive manager in a container, for example on a NAS.
#   docker build -t ai-archive .
#   docker run -p 127.0.0.1:8765:8765 -v /path/to/archive:/archive -v ai-archive-data:/app/data ai-archive
# Publish the port on 127.0.0.1 only. The app has no login, so it must not be reachable from the network.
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
COPY data/catalog.json ./data/catalog.json
RUN chown -R archive:archive /app
USER archive

ENV AI_ARCHIVE_BASE=/archive \
    AI_ARCHIVE_AUTOSTART=1
EXPOSE 8765
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8765"]
