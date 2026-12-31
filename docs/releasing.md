# Releasing (for maintainers)

A release is a git tag `vX.Y.Z` on `main`. The `Release` workflow (`.github/workflows/release.yml`) then

1. builds the S3's receiver and transmitter image (`make -C firmware images`), the C3's image (`idf.py -C firmware-c3 build`) and the
   ESP32's (`idf.py -C firmware-esp32 build`) in the `espressif/idf:v5.5.5` container,
2. builds the wheel with the images inside (`src/espdr/images/`), the version taken from the tag,
3. installs the wheel into a clean environment and runs both commands' self-tests,
4. publishes the wheel, the four images, the licence files (`NOTICE`, `LICENSE`, `LICENSES/*`) and `SHA256SUMS` on the release page with generated
   release notes.

Before tagging:

* CI is green on `main` (host tests on Python 3.10 and 3.12, firmware images and the checks on them, the wheel installed clean).
* `python scripts/gen-reference.py --check` is clean (the command reference matches `-h`).
* Test the CI-built wheel on the board: `pipx install --force <wheel>`; then `espdr-rx` (SDR++ receives), `espdr-tx --dry-run`, a short real
  transmission into a dummy load or at a distance with a receiver listening, `espdr-rx --flash` and a power cycle if the flash path changed.
* The release notes say what was tested on which board, and repeat the safety and licence notice of the transmitter guide.

Licences: the transmitter images (S3 and C3) are GPL-3.0-or-later and the images carry Apache-2.0 code (`NOTICE`). A published image must therefore always
come with the source of exactly its build: the release page of a tag does that with GitHub's source archives. Do not attach images built from
uncommitted or unpushed source, and keep the tag as long as its binaries are offered. The ESP-IDF version named in `NOTICE` and the release
notes must be the one of the workflow's container.

Version numbers: `vX.Y.Z`; a tag with a suffix such as `-rc1` becomes a pre-release. `v1.0.0-rc1` to `-rc5` were the candidates, `v1.1.0` is the first
full release. It was tested on the author's boards only.
The `rx`/`tx` images are built from the same tag as the tools; the tools check what runs on the board (`CTL_INFO`) and load the matching image.
