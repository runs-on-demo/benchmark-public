#!/usr/bin/env bash
# Install PassMark PerformanceTest for Linux V11 from passmark.com.
# Pinned to V11: around Dec 2 2026 PassMark replaced the unversioned zips with a
# V12 .deb (x86-64 only, 207 MB) and moved V11 to *_V11.zip, so the old URLs
# 404. V11 keeps every runner's daily points one series with earlier ones.
# The binary links against libncurses.so.5, which Ubuntu 24.04 no longer
# ships, so it is pulled from the focal-security archive when missing.
set -euo pipefail

case "$(uname -m)" in
  x86_64) ASSET=PerformanceTest_Linux_x86-64; PORTS=http://security.ubuntu.com/ubuntu ;;
  aarch64|arm64) ASSET=PerformanceTest_Linux_ARM64; PORTS=http://ports.ubuntu.com/ubuntu-ports ;;
  *) echo "unsupported architecture: $(uname -m)" >&2; exit 1 ;;
esac

if ! ldconfig -p | grep -q 'libncurses.so.5'; then
  echo "deb $PORTS focal-security main universe" | sudo tee /etc/apt/sources.list.d/focal-security.list >/dev/null
  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq libncurses5 libtinfo5
fi

tmp=$(mktemp -d)
# passmark.com rejects curl's default user agent.
curl -fsSL -A "Mozilla/5.0 (X11; Linux $(uname -m))" -o "$tmp/pt.zip" \
  "https://www.passmark.com/downloads/${ASSET}_V11.zip"
unzip -q -o "$tmp/pt.zip" -d "$tmp"
# The binary sat at PerformanceTest/${ASSET} in the unversioned zip; look it
# up by name so a different folder in the V11 archive does not break it.
bin=$(find "$tmp" -type f -name "${ASSET}" | head -n 1)
[ -n "$bin" ] || { echo "${ASSET} not found in ${ASSET}_V11.zip" >&2; exit 1; }
mkdir -p /tmp/PerformanceTest
install -m 0755 "$bin" /tmp/PerformanceTest/pt_linux
rm -rf "$tmp"
/tmp/PerformanceTest/pt_linux --help >/dev/null 2>&1 || true
