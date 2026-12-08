"""First-pass screen for Side Hustle Truth episode candidates.

Reads ideas.json (our write-ups) and views.json, groups gigs by source video,
and scores each video on the three things that make a good show segment:
  1. numbers   - money claims in the pitch/truth ($ figures, per-day/month income),
                 plus a bonus when the video title itself makes a money claim
  2. doubt     - our write-up already flags the numbers or assumptions as
                 shaky (estimate, not shown, revenue not profit, what-if, etc.)
  3. payoff    - the presenter gains if viewers follow the advice
                 (sponsor, affiliate links, own course/coaching/software/community)
plus a small bonus for audience size (views) and recency.

It only ranks; a person (or Claude) still checks the top videos against the
transcript and the video description before anything goes on the show.

Usage: python3 tools/show_candidates.py [--top 40] [--exclude-file covered.txt]
                                       [--max-age-days N] [--json out.json]
covered.txt: one YouTube video ID per line (videos already used on the show).
"""
import argparse, collections, datetime, json, math, os, re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NUM = re.compile(r'\$\s?\d[\d,.]*\s?(k|K|m|M|million|thousand)?|\d[\d,]*\s?(a|per|/)\s?(day|month|week|year)', re.I)
DOUBT = [
    r'not (confirmed|verified|shown|proven|audited)', r'unverified', r"(isn't|is not|aren't|are not) (shown|verified|confirmed|proof)",
    r'\bestimate', r'what[- ]if', r'hypothetical', r'illustrative', r'revenue,? not profit', r'not profit',
    r'(another|other) (seller|author|creator|people|channel|shop)', r'cherry', r'best[- ]case', r'outlier',
    r'no (proof|receipts|evidence|screenshots?)', r'(his|her|their) (own )?(figures|numbers|claim)', r'claims?',
    r'one (good )?month', r'gross', r'before (costs|expenses|ads|fees)', r'doesn.t (show|say|mention)', r'skips?',
    r'leaves? out', r'glosses', r'(?<!not )staged', r'unrealistic', r'exaggerat', r'inflated',
]
PAYOFF = [
    r'sponsor', r'affiliate', r'(sells?|selling|pitch(es)?|promotes?|links? to) (a |an |his |her |their )?(own )?(paid )?(course|coaching|mentor|program|community|membership|training|software|app|tool|template|bundle|skool|newsletter|agency|service)',
    r'paid (course|coaching|mentorship|community|membership|program|training|group)', r'\bskool\b', r'referral',
    r'own (software|tool|app|product|platform|company)', r'done[- ]for[- ]you', r'free (ebook|guide|training|webinar|challenge)',
    r'upsell', r'high[- ]ticket', r'trial',
]
DOUBT_RE = [re.compile(p, re.I) for p in DOUBT]
PAYOFF_RE = [re.compile(p, re.I) for p in PAYOFF]


def vid(u):
    m = re.search(r'(?:v=|youtu\.be/|shorts/)([\w-]{11})', u or '')
    return m.group(1) if m else None


def hits(res, text):
    return sum(len(r.findall(text)) for r in res)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--top', type=int, default=40)
    ap.add_argument('--exclude-file')
    ap.add_argument('--max-age-days', type=int, default=0, help='0 = no age limit')
    ap.add_argument('--json')
    a = ap.parse_args()

    ideas = json.load(open(os.path.join(ROOT, 'ideas.json')))
    views = json.load(open(os.path.join(ROOT, 'views.json'))).get('views', {})
    excl = set()
    if a.exclude_file:
        excl = {l.strip() for l in open(a.exclude_file) if l.strip() and not l.startswith('#')}
    today = datetime.date.today()

    by_vid = collections.OrderedDict()
    for e in ideas:
        v = vid(e.get('url'))
        if not v or v in excl:
            continue
        if 'removed the source video' in e.get('truth', ''):
            continue
        by_vid.setdefault(v, []).append(e)

    rows = []
    for v, gigs in by_vid.items():
        text = ' '.join(g.get('pitch', '') + ' ' + g.get('truth', '') + ' ' + g.get('what', '') for g in gigs)
        n = len(NUM.findall(text))
        d = hits(DOUBT_RE, text)
        p = hits(PAYOFF_RE, text)
        pub = gigs[0].get('published')
        age = (today - datetime.date.fromisoformat(pub)).days if pub else 365
        if a.max_age_days and age > a.max_age_days:
            continue
        vw = views.get(v) or 0
        # per-gig averages so a 15-idea listicle doesn't win on volume alone
        k = len(gigs) ** 0.5
        title = gigs[0].get('video_title', '')
        big_claim = 1 if re.search(r'\$\s?\d|\d+\s?(k|K)\b|\d[\d,]*\s?(a|per|/)\s?(day|month|mo|week|year)', title) else 0
        score = (min(n / k, 6) * 1.0 + min(d / k, 6) * 1.5 + min(p / k, 4) * 2.0
                 + math.log10(vw + 10) * 0.8 + big_claim * 2.0 + (1.5 if age <= 30 else 0.75 if age <= 90 else 0))
        rows.append({'video': v, 'creator': gigs[0]['found'], 'video_title': gigs[0].get('video_title', ''),
                     'published': pub, 'views': vw, 'gigs': len(gigs), 'numbers': n, 'doubt': d,
                     'payoff': p, 'title_claim': bool(big_claim), 'score': round(score, 2), 'ids': [g['id'] for g in gigs]})

    rows.sort(key=lambda r: -r['score'])
    out, seen = [], set()
    for r in rows:              # one video per creator in the shortlist
        if r['creator'] in seen:
            continue
        seen.add(r['creator'])
        out.append(r)
        if len(out) >= a.top:
            break
    for i, r in enumerate(out, 1):
        print(f"{i:2}. {r['score']:5} | {r['creator'][:24]:24} | {r['published']} | {r['views']:>9,} views | "
              f"{r['gigs']} gig(s) | n{r['numbers']} d{r['doubt']} p{r['payoff']} | {r['video']} | {r['video_title'][:70]}")
    if a.json:
        json.dump(out, open(a.json, 'w'), indent=1)


if __name__ == '__main__':
    main()
