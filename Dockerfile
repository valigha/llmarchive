FROM python:3.12-alpine

LABEL org.opencontainers.image.title="LLM Archive" \
      org.opencontainers.image.description="Web UI to download LLMs from Hugging Face (pick the GGUF quant / bit size) to your server" \
      org.opencontainers.image.source="https://github.com/valigha/llmarchive" \
      org.opencontainers.image.licenses="MIT"

# No third-party Python packages: the app only uses the standard library.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MODELS_DIR=/models \
    CONFIG_DIR=/config \
    WEBUI_PORT=8585 \
    PUID=99 \
    PGID=100 \
    UMASK=000 \
    MAX_CONCURRENT=1 \
    VERIFY_SHA256=true \
    AUTO_RESUME=true

ARG APP_VERSION=dev
ENV APP_VERSION=${APP_VERSION}

WORKDIR /app
COPY app/ /app/

VOLUME ["/models", "/config"]
EXPOSE 8585

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/api/settings' % os.environ.get('WEBUI_PORT','8585'), timeout=4)" || exit 1

CMD ["python", "/app/server.py"]
