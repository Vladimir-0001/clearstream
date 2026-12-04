#!/usr/bin/env bash
# Copy the host's NVIDIA driver libraries that ffmpeg needs for NVENC/NVDEC into one directory the app container
# mounts read-only at /usr/local/nvidia/lib (docs/GPU-ENCODING.md). Docker here has no NVIDIA runtime, so the
# container gets the device nodes and these user-space libraries instead.
#
# Copies, not bind mounts of the host files: after a driver update the versioned host files disappear, and a bind
# mount of a missing file would stop the container from starting. A stale copy only fails Clearstream's NVENC
# test encode, and the app encodes on the CPU until this script is run again.
#
# Usage: install-nvidia-libs.sh [--check] [DEST]   (DEST defaults to ~/.config/clearstream/nvidia-libs)
#   --check  exit 1 when DEST is missing or does not match the loaded kernel driver.
set -euo pipefail

check_only=false
if [[ "${1:-}" == --check ]]; then
  check_only=true
  shift
fi
dest=${1:-$HOME/.config/clearstream/nvidia-libs}
libdir=${NVIDIA_LIBDIR:-/usr/lib/x86_64-linux-gnu}
driver=$(cat /sys/module/nvidia/version 2>/dev/null || true)
if [[ -z "$driver" ]]; then
  echo "The NVIDIA kernel driver is not loaded" >&2
  exit 1
fi

if $check_only; then
  installed=$(cat "$dest/DRIVER_VERSION" 2>/dev/null || echo none)
  if [[ "$installed" != "$driver" ]]; then
    echo "Container driver libraries are $installed, the kernel driver is $driver: run $0 $dest" >&2
    exit 1
  fi
  echo "Container driver libraries match driver $driver"
  exit 0
fi

# libcuda/libnvidia-encode/libnvcuvid are loaded by ffmpeg; ptxjitcompiler and gpucomp compile scale_cuda's
# kernels (gpucomp is opened by its versioned name).
libs=(libcuda libnvidia-encode libnvcuvid libnvidia-ptxjitcompiler libnvidia-gpucomp)
staging="$dest.new"
rm -rf "$staging"
mkdir -p "$staging"
for lib in "${libs[@]}"; do
  file="$libdir/$lib.so.$driver"
  if [[ ! -f "$file" ]]; then
    echo "Missing $file (driver $driver); is the matching user-space driver installed?" >&2
    exit 1
  fi
  cp "$file" "$staging/"
  ln -s "$lib.so.$driver" "$staging/$lib.so.1"
done
echo "$driver" > "$staging/DRIVER_VERSION"
chmod -R a+rX "$staging"
rm -rf "$dest.old"
if [[ -e "$dest" ]]; then
  mv "$dest" "$dest.old"
fi
mv "$staging" "$dest"
rm -rf "$dest.old"
echo "Installed NVIDIA $driver libraries in $dest; restart the app container to load them"
