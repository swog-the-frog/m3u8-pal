FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1000 app \
    && useradd --uid 1000 --gid app --no-create-home app \
    && mkdir -p /stage \
    && chown app:app /stage

WORKDIR /app
COPY companion/server.py /app/server.py

USER app
EXPOSE 8765
VOLUME ["/stage"]

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=2)" || exit 1

CMD ["python", "/app/server.py", "--host", "0.0.0.0", "--port", "8765", "--output-dir", "/stage"]
