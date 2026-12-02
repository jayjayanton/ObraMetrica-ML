#!/usr/bin/env bash
# Build a checksum-pinned upstream stable release.
# Invoked during deployment, never in response to an uploaded file.
set -euo pipefail

obra_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cad_install="${OBRA_CAD_DIR:-${obra_root}/.cad}"
# Resolve overrides before changing into the temporary source directory.
mkdir -p "${cad_install}"
cad_install="$(cd "${cad_install}" && pwd)"
cad_version="0.15"
# Published in https://github.com/LibreDWG/libredwg/releases/tag/0.15
cad_sha256="fa24ad4798fcb68ac3432bc6658f037a58d094bde764fa2ca32d86a25266b48d"
cad_source_url="https://github.com/LibreDWG/libredwg/releases/download/${cad_version}/libredwg-${cad_version}.tar.xz"
cad_mirror_url="https://ftp.gnu.org/gnu/libredwg/libredwg-${cad_version}.tar.xz"

if [[ -x "${cad_install}/bin/dwg2dxf" && -x "${cad_install}/bin/dxf2dwg" ]] && \
   [[ "$("${cad_install}/bin/dwg2dxf" --version)" == "dwg2dxf ${cad_version}" ]] && \
   [[ "$("${cad_install}/bin/dxf2dwg" --version)" == "dxf2dwg ${cad_version}" ]]; then
  printf 'DWG converter %s is ready.\n' "${cad_version}"
  exit 0
fi

cad_build="$(mktemp -d "${TMPDIR:-/tmp}/obra-cad-build.XXXXXX")"
trap 'rm -rf "${cad_build}"' EXIT
cad_archive="${cad_build}/source.tar.xz"
printf 'Building DWG converter %s.\n' "${cad_version}"
if ! curl --fail --location --silent --show-error --retry 2 --max-time 120 \
  "${cad_source_url}" --output "${cad_archive}"; then
  printf 'Release download failed; trying the official GNU mirror.\n' >&2
  cad_source_url="${cad_mirror_url}"
  curl --fail --location --silent --show-error --retry 2 --max-time 120 \
    "${cad_source_url}" --output "${cad_archive}"
fi
if ! printf '%s  %s\n' "${cad_sha256}" "${cad_archive}" | sha256sum --check --status; then
  printf 'LibreDWG source checksum mismatch; refusing to build.\n' >&2
  exit 1
fi
tar -xJf "${cad_archive}" -C "${cad_build}"
cd "${cad_build}/libredwg-${cad_version}"
./configure --disable-bindings --disable-docs --disable-shared
make -j2
mkdir -p "${cad_install}/bin" "${cad_install}/share/libredwg"
install -m 755 programs/dwg2dxf "${cad_install}/bin/dwg2dxf"
install -m 755 programs/dxf2dwg "${cad_install}/bin/dxf2dwg"
install -m 644 COPYING "${cad_install}/share/libredwg/COPYING"
printf 'GNU LibreDWG %s\nSource: %s\nSHA-256: %s\n' \
  "${cad_version}" "${cad_source_url}" "${cad_sha256}" \
  > "${cad_install}/share/libredwg/SOURCE.txt"
"${cad_install}/bin/dwg2dxf" --version
