#!/bin/bash
# Only the decompressor is shipped. Pin the upstream release, including for offline builds.
set -euo pipefail
dest="$1"
work="$(mktemp -d /tmp/pdm-zstd.XXXXXXXX)"
trap 'rm -rf "$work"' EXIT
archive="${PDM_ZSTD_SOURCE:-$work/zstd.tar.gz}"
if [[ -z "${PDM_ZSTD_SOURCE:-}" ]]; then
  curl -fLsS --retry 2 https://github.com/facebook/zstd/releases/download/v1.5.7/zstd-1.5.7.tar.gz -o "$archive"
fi
test "$(shasum -a 256 "$archive" | cut -d ' ' -f1)" = eb33e51f49a15e023950cd7825ca74a4a2b43db8354825ac24fc1b7ee09e6fa3
tar -xzf "$archive" -C "$work"
cd "$work/zstd-1.5.7"
MACOSX_DEPLOYMENT_TARGET=26.0 make -C programs -j4 zstd-decompress CC=clang CFLAGS="-O2 -arch arm64" HAVE_LZMA=0 HAVE_LZ4=0 HAVE_ZLIB=0
install -m 755 programs/zstd-decompress "$dest/zstd"
install -m 644 LICENSE "$dest/zstd-LICENSE.txt"
"$dest/zstd" --version
