#!/usr/bin/env bash
# meydan.visual's types: its .js files are checked strictly (TypeScript's checkJs) and their .d.ts
# come from the JSDoc in them. `check` (CI) fails when a committed .d.ts differs from what the
# JSDoc gives; `write` updates them. Needs Node only here, never for those who use meydan.
set -euo pipefail
cd "$(dirname "$0")/../src/meydan/visual"
out="$(mktemp -d)"
trap 'rm -rf "$out"' EXIT
npx --yes -p typescript@5.9 tsc -p . --outDir "$out"
status=0
while IFS= read -r generated; do
  rel="${generated#"$out"/}"
  if [ "${1:-check}" = "write" ]; then
    cp "$generated" "$rel"
  elif ! cmp -s "$generated" "$rel"; then
    echo "out of date: src/meydan/visual/$rel (run scripts/visual-types.sh write)" >&2
    status=1
  fi
done < <(find "$out" -name '*.d.ts')
exit $status
