# Apply only the reviewed repair to the inspected running image. Existing deployed
# fullscreen presentation and unrelated application changes remain in that image.
# Supply BASE_IMAGE as a local tag verified against the recorded image ID, or a
# registry digest. BuildKit interprets a bare image ID as a registry image name.
# Prepare
# app.js by applying this change's app/static/app.js diff to that image's app.js.
# Copy the reviewed transcode.py and media.py after verifying their base versions
# match the running image. No other application files are replaced.
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG REVISION
LABEL org.opencontainers.image.revision=${REVISION}
COPY app.js /srv/app/static/app.js
COPY transcode.py /srv/app/transcode.py
COPY media.py /srv/app/routers/media.py
