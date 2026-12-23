#!/bin/bash
# Entscheidet für den Build, ob dieser Push ein Release wird, und mit welcher Nummer.
#
# VERSION enthält Haupt- und Nebenversion (z.B. 1.1). Die dritte Stelle zählt dieses Skript hoch:
# das nächste freie v1.1.N. Ein Release entsteht bei einem Push auf main, wenn sich seit dem letzten
# Release etwas geändert hat, das im Image landet. Reine Doku-Änderungen erzeugen keins, ebenso
# Commits mit [skip release] in der ersten Zeile der Nachricht (nur dort: im Text darunter darf
# die Markierung erwähnt werden, ohne zu wirken).
#
# Eingaben (Umgebung): EVENT (github.event_name), REF (github.ref), MESSAGE (Commit-Nachricht).
# Ausgabe: Zeilen version=… und release=true|false, wie für $GITHUB_OUTPUT.
set -euo pipefail

# Alles, was das Dockerfile ins Image kopiert, plus VERSION selbst
PATHS=(Dockerfile requirements.txt games.example.yml app bin core templates VERSION)

base=$(tr -d '[:space:]' < VERSION)
if ! [[ $base =~ ^[0-9]+\.[0-9]+$ ]]; then
  echo "VERSION muss Haupt- und Nebenversion enthalten, z.B. 1.1 (gefunden: '$base')" >&2
  exit 1
fi

last=$(git tag -l "v${base}.*" | sed -n "s/^v${base//./\\.}\.\([0-9][0-9]*\)$/\1/p" | sort -n | tail -n 1)
if [ -n "$last" ]; then next=$((last + 1)); else next=0; fi
version="${base}.${next}"

release=false
if [ "${EVENT:-}" = "push" ] && [ "${REF:-}" = "refs/heads/main" ]; then
  prev=$(git tag -l 'v[0-9]*' --sort=-v:refname | head -n 1)
  if [ -z "$prev" ] || ! git diff --quiet "$prev" HEAD -- "${PATHS[@]}"; then
    release=true
  fi
  subject=${MESSAGE:-}
  subject=${subject%%$'\n'*}
  case "$subject" in *"[skip release]"*) release=false ;; esac
fi

echo "version=${version}"
echo "release=${release}"
