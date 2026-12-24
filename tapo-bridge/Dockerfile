FROM python:3.13-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY tapo_bridge tapo_bridge

RUN useradd --uid 1000 bridge && mkdir /data && chown bridge /data
USER bridge

CMD ["python", "-m", "tapo_bridge", "/config.yml", "/data"]
