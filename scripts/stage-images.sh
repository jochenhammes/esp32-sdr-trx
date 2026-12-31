#!/usr/bin/env bash
# Copies the firmware images that `make -C firmware images` builds into the Python package, so that `espdr-rx` and `espdr-tx` find them.
set -euo pipefail
cd "$(dirname "$0")/.."
dst=src/espdr/images
mkdir -p "$dst"
cp firmware/build-rx/iq-source.bin "$dst/rx.bin"
cp firmware/build-tx/iq-source.bin "$dst/tx.bin"
cp firmware/flash/bootloader.bin firmware/flash/partition-table.bin "$dst/"
files="rx.bin tx.bin bootloader.bin partition-table.bin"
# the ESP32-C3's merged image, if it was built: idf.py -C firmware-c3 build && idf.py -C firmware-c3 merge-bin -o c3.bin
if [ -f firmware-c3/build/c3.bin ]; then cp firmware-c3/build/c3.bin "$dst/c3.bin"; files="$files c3.bin"; fi
# the first ESP32's image, if it was built: idf.py -C firmware-esp32 build
if [ -f firmware-esp32/build/espdr_esp32.bin ]; then cp firmware-esp32/build/espdr_esp32.bin "$dst/esp32.bin"; files="$files esp32.bin"; fi
( cd "$dst" && sha256sum $files > SHA256SUMS.txt )
echo "staged in $dst:"; ls -l "$dst"
