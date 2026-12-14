"""Build the data for Kevin's private "Comment Finder" page (Dec 14, 2026).

The page is a private claude.ai artifact (slug 8b10d783-261c-4b90-ae0c-20310a382e60), never part of
the public site. It lists, for every gig video, YouTube comments that call the presenter out
(sales pitch, numbers, scam, misleading), found by keyword, for Side Hustle Truth story-finding.

Comments come from the "Fetch viewer comments" workflow run with --videos (all gig videos, in
chunks of ~430 so the input fits), each batch saved locally. They must NEVER be committed to this
public repo, and the page must be refreshed within 30 days (YouTube API rules).

Usage: python3 tools/build_comment_finder.py BATCH.json [BATCH.json ...] --out /tmp/finder/data.json
"""
import argparse, collections, json, os, re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P = {
 'sales_pitch': re.compile(r"\b(selling|sells|sell you|to sell|pushing|plugging|shilling)\b[^.?!]{0,25}\b(his|her|their|your|own|a|the)\b[^.?!]{0,15}\b(courses?|app|software|program|coaching|community|skool|membership|masterclass|mentorship)\b|\bcourse to sell\b|\bsomething to sell\b|\b(just|basically|another|long|big|giant|glorified|whole (video|thing) is|disguised)\s+(an?\s+)?(ad|advert|advertisement|commercial|infomercial|sales pitch|sales funnel)\b|\ban? (ad|advert|advertisement|commercial|infomercial) for (his|her|their|the|a)\b|\bsales pitch\b|money (is|comes) from (selling|the course|courses)|the (real|only) (business|money|one making money) is[^.?!]{0,40}(course|selling|videos|telling)|get you to buy|what'?s really making them|only one (getting paid|making money)|skool link", re.I),
 'numbers': re.compile(r"\b(revenue|gross|sales)\b[^.?!]{0,40}\b(not|isn'?t|vs\.?|versus)\b[^.?!]{0,12}\bprofit|\bwhat about (the )?profit|\bnot profit\b|\bfake (numbers|screenshots?|results|dashboard)|numbers (don'?t|do not) add up|\bunrealistic\b|\bcan (he|she|you) prove\b|\bstaged\b", re.I),
 'scam': re.compile(r"\bscam(mer|mers|my|s)?\b|\bgrift(er|ers)?\b|\bfraud\b|\bponzi\b|\bpyramid scheme\b", re.I),
 'misleading': re.compile(r"\bclick ?bait\b|\bmisleading\b|\bmisled\b|title (is|was) (a lie|misleading|bs|clickbait)|nothing to do with the title|\blied\b[^.?!]{0,20}\b(title|thumbnail)|didn'?t make it into the video", re.I),
}
BOT = re.compile(r"whatsapp|telegram|t\.me/|\+\d[\d ]{7,}|forex|crypto|bitcoin|binary option|financial advis|portfolio manager|thanks to (mr|mrs|ms|dr)\b|recover(ed)? my (funds|money)|hacker", re.I)
NOT_SCAM = re.compile(r"not a scam|isn'?t a scam|no scam|avoid scams|scam ?proof", re.I)

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('batches', nargs='+'); ap.add_argument('--out', required=True)
    a = ap.parse_args()
    ideas = json.load(open(os.path.join(ROOT, 'ideas.json')))
    vw = json.load(open(os.path.join(ROOT, 'data', 'viewers.json')))['videos']
    views = json.load(open(os.path.join(ROOT, 'views.json'))).get('views', {})
    gig = {}
    for e in ideas:
        m = re.search(r'(?:v=|youtu\.be/|/shorts/)([\w-]{11})', e.get('url', ''))
        if m: gig.setdefault(m.group(1), []).append(e)
    vids, fetched = {}, None
    for f in a.batches:
        b = json.load(open(f)); fetched = b['fetched']
        for v in b['videos']: vids[v['video']] = v
    out, tot = [], collections.Counter()
    for vid, gs in gig.items():
        v = vids.get(vid, {}); hits = []
        for c in v.get('comments', []):
            if c.get('creator') or BOT.search(c['t']): continue
            tags = [k for k, p in P.items() if p.search(c['t'])]
            if 'scam' in tags and NOT_SCAM.search(c['t']): tags.remove('scam')
            if tags: hits.append({'t': c['t'], 'l': c.get('likes', 0), 'g': tags})
        hits.sort(key=lambda c: -c['l']); hits = hits[:10]
        tags = sorted({t for c in hits for t in c['g']}); tot.update(tags)
        e0 = gs[0]; vv = views.get(vid)
        out.append({'v': vid, 'title': v.get('title') or e0.get('video_title') or '',
                    'alt': sorted({t for e in gs for t in (e.get('other_titles') or [])}),
                    'ch': e0['found'], 'date': (v.get('published') or e0.get('published') or '')[:10],
                    'views': vv if isinstance(vv, (int, float)) else None, 'n': v.get('comment_total'),
                    'read': bool(v), 'off': v.get('comments_off', False),
                    'gigs': [{'id': e['id'], 't': e.get('title') or e['name']} for e in gs],
                    'sum': vw.get(vid, {}).get('text', ''), 'tags': tags, 'c': hits})
    out.sort(key=lambda x: (-len(x['c']), -(x['views'] or 0)))
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    json.dump({'fetched': fetched, 'videos': out}, open(a.out, 'w'), ensure_ascii=False, separators=(',', ':'))
    print(len(out), 'videos;', sum(1 for x in out if x['c']), 'with call-outs;', dict(tot))

if __name__ == '__main__':
    main()
