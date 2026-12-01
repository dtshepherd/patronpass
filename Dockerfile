# Python 3.13 slim — aligned with the venv dev runtime
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive

# Camoufox (a Firefox build that hides automation from bot checks) runs
# with a window on a hidden screen (Xvfb), both for the in-dashboard login
# (streamed via x11vnc + websockify) and for renewals and daily visits.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl gosu xvfb x11vnc \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# The libraries Firefox needs, then the Camoufox browser itself. It lives
# outside /app on purpose: the entrypoint chowns /app on every start, and
# chowning 2+ GB of image files would copy them all into the container.
# The cache folder stays writable (Camoufox writes a font config there).
ENV XDG_CACHE_HOME=/opt/cache
RUN python -m playwright install-deps firefox \
    && rm -rf /var/lib/apt/lists/* \
    && python -m camoufox fetch \
    && rm -rf /opt/cache/camoufox/geoip \
    && chmod -R a+rX /opt/cache && chmod 1777 /opt/cache/camoufox

# Non-root user; UID adjusted at runtime by entrypoint
RUN groupadd -g 1000 appuser && useradd -u 1000 -g appuser -m appuser

COPY . .
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

RUN mkdir -p /app/data /app/logs
ENV HOME=/app

# Ports
#   1851 — web dashboard
#   6100 — websockify (noVNC bridge for the in-dashboard capture flow)
EXPOSE 1851 6100

HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:1851/api/status || exit 1

ENTRYPOINT ["/entrypoint.sh"]
# gunicorn auto-loads gunicorn.conf.py from the working directory.
CMD ["python3", "-m", "gunicorn", "wsgi:app"]
