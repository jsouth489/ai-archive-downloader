#!/bin/bash
# Keyless Cosign signatures for every file in a release folder.
# Writes both <file>.sigstore.json and <file>.bundle. Needs an OIDC token
# (GitHub Actions grants one when the job has id-token: write).
set -euo pipefail

DIR="${1:-.}"
cd "$DIR"

shopt -s nullglob
for file in *; do
  [ -f "$file" ] || continue
  case "$file" in
    *.sigstore.json|*.bundle) continue ;;
  esac
  cosign sign-blob --yes --bundle "${file}.sigstore.json" "$file"
  cp "${file}.sigstore.json" "${file}.bundle"
done
