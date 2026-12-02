# The opening engine's image (docs/OPENING-ENGINE.md "The engine image"). Build from clearstream-nas/, reproducibly:
#   scripts/ci/build-engine-image.sh            # the pinned build, twice, and the two image IDs compared
# or by hand:
#   SOURCE_DATE_EPOCH=$(git log -1 --format=%ct -- opening_engine) docker buildx build --load \
#     --build-arg SOURCE_DATE_EPOCH --output type=docker,rewrite-timestamp=true -f opening_engine/Dockerfile .
# The same pinned base as the app (python:3.12.16-slim-bookworm, the multi-arch index digest of 2026-11-05: amd64 and
# arm64; re-pin both together).
ARG PYTHON_IMAGE=python:3.12.16-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df

FROM ${PYTHON_IMAGE} AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY opening_engine/requirements.txt /build/requirements.txt
# One dependency, libtorrent 2.0.11, pinned by SHA-256 for aarch64 and x86_64 (a self-contained manylinux wheel:
# libtorrent, Boost and OpenSSL linked in). No .pyc files (their timestamps would differ build to build), and pip
# leaves the venv once it has installed it.
RUN python -m venv --without-pip /opt/venv \
    && python -m pip --python /opt/venv/bin/python install --no-compile --require-hashes --only-binary=:all: \
         --no-deps -r /build/requirements.txt \
    && find /opt/venv -name __pycache__ -prune -exec rm -rf {} +

FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.title="Clearstream opening engine"
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# The engine's user and group (10001), written directly: useradd also stamps /etc/shadow with today's date, which
# would make every day's build differ. The compose file runs it as PUID:PGID anyway (qBittorrent's owner). Then no
# pip, no setuptools and no shell: nothing in the image runs one (the healthcheck is python), so an attacker who got
# code running in the engine has no shell to hand. This RUN is the last that needs /bin/sh.
RUN /usr/local/bin/python -m pip uninstall --yes --no-input pip setuptools wheel \
    && echo 'engine:x:10001:' >> /etc/group \
    && echo 'engine:x:10001:10001::/nonexistent:/usr/sbin/nologin' >> /etc/passwd \
    && mkdir -p /state /downloads /run/engine && chown 10001:10001 /state /run/engine \
    && rm -f /bin/sh /bin/bash /bin/dash /bin/rbash /usr/bin/sh /usr/bin/bash /usr/bin/dash /usr/bin/rbash
COPY --from=build /opt/venv /opt/venv
WORKDIR /srv
COPY opening_engine ./opening_engine
USER 10001:10001
ENTRYPOINT ["python", "-m", "opening_engine"]
