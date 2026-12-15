FROM python:3.13-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

ENV DATA_DIR=/data PORT=8080 PYTHONUNBUFFERED=1 XDG_CACHE_HOME=/data/cache
VOLUME /data
EXPOSE 8080
CMD ["python", "-m", "app.main"]
