#!/usr/bin/env bash
# Render every mermaid block in docs/architecture.md to assets/<name>.svg + .png.
# Requires Node.js and `npx`. Network access fetches the mermaid-cli on first run.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$ROOT/docs/architecture.md"
OUT="$ROOT/assets"

if [[ ! -f "$SRC" ]]; then
  echo "missing $SRC" >&2
  exit 1
fi

mkdir -p "$OUT"

# Split docs/architecture.md into individual .mmd files at every ```mermaid fence.
awk -v out="$OUT" '
  /^```mermaid$/ { inside=1; n++; path = out "/diagram-" n ".mmd"; next }
  /^```$/ && inside { inside=0; next }
  inside { print > path }
' "$SRC"

shopt -s nullglob
for mmd in "$OUT"/diagram-*.mmd; do
  base="${mmd%.mmd}"
  echo "rendering $mmd → ${base}.svg"
  npx -y @mermaid-js/mermaid-cli -i "$mmd" -o "${base}.svg" -b transparent
  echo "rendering $mmd → ${base}.png"
  npx -y @mermaid-js/mermaid-cli -i "$mmd" -o "${base}.png" -b white -w 1600
done

# Friendly names for the README.
mv -f "$OUT/diagram-1.svg" "$OUT/architecture-components.svg" 2>/dev/null || true
mv -f "$OUT/diagram-1.png" "$OUT/architecture-components.png" 2>/dev/null || true
mv -f "$OUT/diagram-2.svg" "$OUT/architecture-webhook.svg"    2>/dev/null || true
mv -f "$OUT/diagram-2.png" "$OUT/architecture-webhook.png"    2>/dev/null || true
mv -f "$OUT/diagram-3.svg" "$OUT/architecture-agent.svg"      2>/dev/null || true
mv -f "$OUT/diagram-3.png" "$OUT/architecture-agent.png"      2>/dev/null || true

# Remove .mmd intermediates.
rm -f "$OUT"/diagram-*.mmd

echo "done. wrote:"
ls -1 "$OUT"
