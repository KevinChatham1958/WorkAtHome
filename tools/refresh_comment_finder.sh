#!/usr/bin/env bash
# Rebuild the data for Kevin's private Comment Finder page (Dec 14, 2026).
# Reads the top comments of every gig video through the "Fetch viewer comments" workflow,
# in chunks, then builds /tmp/finder/data.json. Comments stay in /tmp: never commit them.
# Usage (from the repo root): bash tools/refresh_comment_finder.sh
set -euo pipefail
R=KevinChatham1958/WorkAtHome
mkdir -p /tmp/cmt /tmp/finder && rm -f /tmp/cmt/*.json
python3 - <<'P' > /tmp/allvids.txt
import json,re
d=json.load(open('ideas.json'))
print('\n'.join(sorted({m.group(1) for e in d for m in [re.search(r'(?:v=|youtu\.be/|/shorts/)([\w-]{11})',e.get('url',''))] if m})))
P
split -l 430 -d /tmp/allvids.txt /tmp/chunk_
for c in /tmp/chunk_*; do
  n=$(basename "$c")
  before=$(gh run list -R $R -w "Fetch viewer comments" -L 1 --json databaseId -q '.[0].databaseId')
  gh api -X POST repos/$R/actions/workflows/fetch-comments.yml/dispatches -f ref=main -f "inputs[videos]=$(paste -sd, "$c")" -f 'inputs[refresh]=0'
  for i in $(seq 1 60); do
    sleep 15
    read -r id st <<<"$(gh run list -R $R -w "Fetch viewer comments" -L 1 --json databaseId,status -q '.[0] | "\(.databaseId) \(.status)"')"
    [ "$id" != "$before" ] && [ "$st" = completed ] && break
  done
  [ "$(gh run view "$id" -R $R --json conclusion -q .conclusion)" = success ] || { echo "fetch failed for $n"; exit 1; }
  git fetch -q --depth 1 origin +comments-work:refs/remotes/origin/comments-work
  git show origin/comments-work:comments-batch.json > "/tmp/cmt/$n.json"
  echo "$n done"
done
rm -f /tmp/chunk_*
python3 tools/build_comment_finder.py /tmp/cmt/*.json --out /tmp/finder/data.json
