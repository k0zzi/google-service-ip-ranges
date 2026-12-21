FROM python:3.13-slim

RUN apt-get update && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
    && mkdir /data && chown app:app /data

WORKDIR /app
# netaddr: the library Google's own script uses for the subtraction
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY google_sync.py .

USER app
ENV DATA_DIR=/data PYTHONUNBUFFERED=1
VOLUME ["/data"]

# "unhealthy" if the last successful sync is older than HEALTH_MAX_AGE_MINUTES
HEALTHCHECK --interval=10m --timeout=10s --start-period=5m --retries=1 \
    CMD python -c "import json,os,sys,time,datetime as d; p='/data/status.json'; m=int(os.environ.get('HEALTH_MAX_AGE_MINUTES','1560')); s=json.load(open(p)) if os.path.exists(p) else {}; t=s.get('last_success'); sys.exit(0 if t and time.time()-d.datetime.fromisoformat(t).timestamp() < m*60 else 1)"

CMD ["python", "google_sync.py"]
