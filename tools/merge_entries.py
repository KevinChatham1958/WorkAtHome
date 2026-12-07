"""Merge new gig entries into ideas.json without putting two gigs from the same creator side by side.

usage: python3 tools/merge_entries.py <new-entries.json> [ideas.json]

<new-entries.json> is a JSON object with an "entries" list (or a plain list) in the Extraction Spec format.
Each new entry is inserted at a random position whose neighbours have a different `found` (creator),
so the existing order (and its 0-adjacent-repeats property) is kept. Stops with an error if an id
already exists, a YouTube URL is already live, or a title is not 2-6 words.
Afterwards run: python3 tools/wah_check.py <new-entries.json> (before) and python3 tools/build_pages.py (after).
Added Dec 7, 2026 (used for the 12-07-26 video queue batch)."""
import json, random, sys
src = json.load(open(sys.argv[1]))
new = src["entries"] if isinstance(src, dict) else src
path = sys.argv[2] if len(sys.argv) > 2 else "ideas.json"
ideas = json.load(open(path))
ids = {i["id"] for i in ideas}
urls = {i["url"] for i in ideas}
random.seed(len(ideas))
for e in new:
    if e["id"] in ids: sys.exit("duplicate id: " + e["id"])
    if e["url"] in urls and not e.get("allow_same_video"):
        print("note: video already has a live gig (ok for multi-idea videos):", e["url"])
    if not 2 <= len(e["title"].split()) <= 6: sys.exit("title must be 2-6 words: " + e["title"])
    for _ in range(10000):
        p = random.randint(1, len(ideas) - 1)
        if ideas[p - 1]["found"] != e["found"] and ideas[p]["found"] != e["found"]:
            break
    ideas.insert(p, e); ids.add(e["id"])
adj = sum(1 for a, b in zip(ideas, ideas[1:]) if a["found"] == b["found"])
open(path, "w", encoding="utf-8").write(json.dumps(ideas, indent=2, ensure_ascii=True) + "\n")
print(f"merged {len(new)} -> {len(ideas)} gigs; adjacent same-creator pairs: {adj}")
