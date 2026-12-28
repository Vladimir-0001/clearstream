#!/bin/sh
# Which video-encoding case a new server is (docs/SERVER-MOVE.md "Q2"): A = NVIDIA, B = Intel graphics, C = CPU only.
# Read-only; prints the case, the CPU and a rough count of simultaneous CPU streams. Needs no root.
if ! command -v lspci >/dev/null 2>&1; then echo "lspci not found: install pciutils, then run this again"; exit 1; fi
gpu=$(lspci -nn 2>/dev/null | grep -Ei 'vga|3d|display' | sed 's/^[^ ]* //')
cpu=$(grep -m1 'model name' /proc/cpuinfo | cut -d: -f2- | sed 's/^ *//')
cores=$(nproc)
free=$(( cores > 3 ? cores - 2 : 1 ))  # leave 2 threads for the app, qBittorrent and the indexer
echo "graphics: ${gpu:-none found}"
echo "cpu: $cpu ($cores threads)"
if echo "$gpu" | grep -qi nvidia; then
  if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then echo "case: A (NVIDIA, driver loaded)"
  else echo "case: A (NVIDIA card, driver NOT loaded yet: deployment/gpu, docs/GPU-ENCODING.md)"; fi
elif echo "$gpu" | grep -qi intel && [ -e /dev/dri/renderD128 ]; then
  echo "case: B (Intel graphics at /dev/dri/renderD128; Static encodes on the CPU until VAAPI support lands)"
else
  echo "case: C (CPU only)"
fi
# Measured on an 8-core desktop: 0.30 core per 1080p H.264 stream (VOD ultrafast), about 1 core per 4K HEVC source.
echo "rough CPU streams at once (2 of $cores threads kept free): 1080p ~$free / 4K ~$(( free * 3 / 8 ))"
