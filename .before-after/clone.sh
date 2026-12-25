#!/usr/bin/env bash
# Fetch each RuleSpec repository at one fixed commit into its own folder.
set -euo pipefail
mkdir -p "$1"; cd "$1"; shift
for pair in "$@"; do
  name=${pair%%=*}; sha=${pair#*=}
  git init -q "$name"; git -C "$name" remote add origin "https://github.com/TheAxiomFoundation/$name"
  git -C "$name" fetch -q --depth 1 origin "$sha"; git -C "$name" checkout -q "$sha"
  echo "$name $(git -C "$name" rev-parse HEAD)"
done
