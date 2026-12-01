# PatronPass: keeps library newspaper passes active by themselves.
# Python 3.13 slim; amd64 only (Google Chrome has no arm64 Linux build).
FROM python:3.13-slim

LABEL org.opencontainers.image.title="PatronPass" \
      org.opencontainers.image.description="Keeps library newspaper passes (NYT, WSJ) active by themselves" \
      org.opencontainers.image.source="https://github.com/joyjit/patronpass" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive

# Real Google Chrome (not Debian's Chromium: bot checks treat it more like
# an ordinary visitor). Used with a window on a hidden screen (Xvfb) both
# for the in-dashboard login (streamed via x11vnc + websockify) and for
# renewals and daily visits. amd64 only.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl gnupg gosu \
        xvfb x11vnc fonts-liberation \
    && curl -fsSL https://dl.google.com/linux/linux_signing_key.pub \
        | gpg --dearmor -o /usr/share/keyrings/google-chrome.gpg \
    && echo "deb [arch=amd64 signed-by=/usr/share/keyrings/google-chrome.gpg]" \
        "https://dl.google.com/linux/chrome/deb/ stable main" \
        > /etc/apt/sources.list.d/google-chrome.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends google-chrome-stable \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Exact versions (requirements.lock), so the same code always builds
# the same image.
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock

# Non-root user; UID adjusted at runtime by entrypoint
RUN groupadd -g 1000 appuser && useradd -u 1000 -g appuser -m appuser

COPY . .
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

RUN mkdir -p /app/data /app/logs
ENV HOME=/app
# Docker blocks what Chrome's own sandbox needs; the container is the
# sandbox instead (see capture_session.chrome_sandbox_args).
ENV CHROME_NO_SANDBOX=1

# Ports
#   1851 — web dashboard
#   6100 — websockify (the in-dashboard login browser)
EXPOSE 1851 6100

HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:1851/api/status || exit 1

ENTRYPOINT ["/entrypoint.sh"]
# gunicorn auto-loads gunicorn.conf.py from the working directory.
CMD ["python3", "-m", "gunicorn", "wsgi:app"]
