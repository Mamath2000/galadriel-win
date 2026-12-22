FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends libimage-exiftool-perl libgl1 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY server/pyproject.toml ./
COPY server/app ./app
RUN pip install --no-cache-dir .
# Deux interfaces séparées : le processus de Galadriel, exposé, ne sert rien de la console
COPY --from=web /web/dist /app/static
COPY --from=web /web/dist-console /app/static-console
LABEL org.opencontainers.image.source="https://github.com/Mamath2000/galadriel" \
      org.opencontainers.image.licenses="PolyForm-Noncommercial-1.0.0"
# Le conteneur peut tourner avec un autre uid (user: "99:100" sur Unraid) et un système de fichiers en lecture seule :
# rien n'est écrit hors de /data et /tmp (HOME et bytecode compris).
# /data : console/core.db, shared/geonames/, instances/<id>/
ENV GALADRIEL_STATIC=/app/static \
    GALADRIEL_CONSOLE_STATIC=/app/static-console \
    GALADRIEL_DATA=/data \
    HOME=/tmp \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
# 8000 : Galadriel. 8010 : la console, à lancer comme un second service (voir docker-compose.yml) et à garder sur le
# réseau local.
EXPOSE 8000 8010
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
