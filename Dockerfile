# syntax=docker/dockerfile:1
# Pinned base, by tag and digest (python:3.12.16-slim-bookworm, linux/amd64 index digest of 2026-11-05). Bookworm
# keeps ffmpeg 5.1, which the GPU path was validated with. To update: docker buildx imagetools inspect <tag>.
ARG PYTHON_IMAGE=python:3.12.16-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df

FROM ${PYTHON_IMAGE} AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.txt requirements.lock ./
# requirements.lock pins every package with its SHA-256 (docs/SECURITY.md "Dependencies"); a tampered or
# substituted download fails the build. pip itself is removed from the venv once it has done its job.
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --require-virtualenv --require-hashes --only-binary=:all: -r requirements.lock \
    && /opt/venv/bin/pip uninstall --yes pip

FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.title="Clearstream NAS" \
      org.opencontainers.image.description="Lawful torrent discovery, qBittorrent management and media streaming" \
      org.opencontainers.image.licenses="MIT"
# The ffmpeg jail (app/ffjail.py, docs/SECURITY.md "ffmpeg jail") sits first on PATH: every ffmpeg/ffprobe the app
# starts runs without network, secrets or the app's environment, and writes only to its caches.
ENV PATH=/usr/local/lib/clearstream/ffjail:/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000
# Fixed non-root identity; override at runtime with `user:` in compose to match NAS share ownership.
# ffmpeg converts MKV/HEVC/AC-3 etc. into browser-playable MP4 on the fly (see app/transcode.py).
# The base image's own pip (and setuptools/wheel where present) is not needed at run time: removed, so a
# foothold in the container has no package installer at hand (audit round 2, Low).
# Security patch cadence (docs/SECURITY.md "Image patch cadence"): Docker's build cache would otherwise keep
# this apt layer forever (release-9f4312f carried 21 pending Debian security fixes from a 2026-11-20 layer).
# The remote ADD below is checksummed on every build, so the layer re-runs exactly when Debian publishes a
# new bookworm-security index, and `apt-get upgrade` then pulls those fixes (the ffmpeg 5.1 ones included).
ADD https://deb.debian.org/debian-security/dists/bookworm-security/InRelease /usr/local/share/clearstream/debian-security.InRelease
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && /usr/local/bin/python -m pip uninstall --yes pip setuptools wheel
RUN groupadd --system --gid 10001 clearstream \
    && useradd --system --uid 10001 --gid clearstream --home-dir /nonexistent --shell /usr/sbin/nologin clearstream \
    && mkdir -p /config /data /downloads \
    && chown clearstream:clearstream /config /data /downloads
COPY --from=build /opt/venv /opt/venv
WORKDIR /srv
COPY app ./app
COPY scripts/intro_worker.py scripts/intro_match.py scripts/intro_chapters.py ./scripts/
# Jail shims, plus bytecode for the few stdlib modules the jail imports (the slim image ships none, and compiling
# them on every launch would add ~12 ms to each ffmpeg start).
RUN mkdir -p /usr/local/lib/clearstream/ffjail \
    && ln -s /srv/app/ffjail.py /usr/local/lib/clearstream/ffjail/ffmpeg \
    && ln -s /srv/app/ffjail.py /usr/local/lib/clearstream/ffjail/ffprobe \
    && stdlib="$(/usr/local/bin/python3 -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')" \
    && /usr/local/bin/python3 -m compileall -q -o 0 "$stdlib/ctypes" "$stdlib/encodings" "$stdlib/struct.py" \
    && /usr/local/lib/clearstream/ffjail/ffprobe -version >/dev/null
# The LG/Samsung TV app (apps/tv-web/README.md), served at /tv/.
COPY apps/tv-web/www ./apps/tv-web/www
USER clearstream:clearstream
EXPOSE 8000
VOLUME ["/config", "/data"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-m", "app.cli", "healthcheck"]
# FORWARDED_ALLOW_IPS: the proxy hop allowed to set X-Forwarded-For/Proto. Behind a host proxy (Tailscale Serve,
# cloudflared) that is the Docker network's gateway, e.g. 172.18.0.1; otherwise every visitor looks like that
# gateway to rate limits and sign-in protection (docs/SECURITY.md). app/serve.py honours those headers only on
# PORT (published on 127.0.0.1); the optional CLEARSTREAM_DIRECT_PORT (LAN, TVs) never does.
CMD ["python", "-m", "app.serve"]
