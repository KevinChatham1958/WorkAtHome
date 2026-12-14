"""Build static, crawlable pages from ideas.json.

What it makes (all generated; never edit these by hand):
  ideas/<idea-id>/index.html      one page per released idea
  category/<slug>/index.html      one page per category
  creator/<slug>/index.html       one page per creator with a released idea
  sitemap.xml, robots.txt         the page list for search engines
  page-index.json                 tells the homepage which ideas (and creators) have a page
  idea-page.css                   styles for the pages above

Which ideas get pages is set in pages-release.json:
  {"release_all": false, "released": ["idea-id", ...]}
Pages go live in batches by adding ids to "released". Once every idea is
out, set "release_all" to true and every idea (including new ones) gets a
page automatically.

Each run rebuilds the ideas/, category/ and creator/ folders from scratch, so
an idea deleted from ideas.json loses its page on the next run.

Usage:
  python3 tools/build_pages.py                  # build everything
  python3 tools/build_pages.py --preview-idea <id> out.html
  python3 tools/build_pages.py --preview-category "<name>" out.html
  python3 tools/build_pages.py --preview-creator "<name>" out.html
      # self-contained single page (CSS inlined, images embedded) for review
"""
import argparse
from urllib.parse import quote
import base64
import datetime
import html
import json
import os
import re
import shutil

SITE = "https://sidehustleintel.org"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VIEWERS_WAIT_DAYS = 21   # comments are summarized once a video is 3 weeks old (Kevin, Nov 19, 2026)
VIEWERS_NEW_TEXT = "This video is still new. We\u2019ll summarize the comments once it\u2019s been out a few weeks."
SITE_CSS_VERSION = "20261105m"   # site.css (shared with the homepage, Gig Finder and quiz)
PAGE_CSS_VERSION = "20261105m"
# Friendly category names shown to visitors (same as CATS in site.js). The data and the
# /category/<slug>/ addresses keep the internal names.
FRIENDLY = {
    "Local & professional services": "Services from home",
    "Digital & subscription products": "Digital products",
    "Marketing & content": "Marketing for businesses",
    "Physical & print products": "Things you make",
    "Content & personal brand": "YouTube & blogging",
    "AI & automation": "AI & automation",
    "E-commerce": "Online stores",
}
# Display order for category links (same as the homepage footer).
DISPLAY_ORDER = ["Local & professional services", "Digital & subscription products",
                 "Marketing & content", "Physical & print products", "Content & personal brand",
                 "AI & automation", "E-commerce"]


def cat_name(c):
    return FRIENDLY.get(c, c)


def rounded(n):
    """Rounded-down count for visible text ("1,000+"), so pages don't go stale."""
    step = 100 if n >= 1000 else 50
    return f"{(n // step) * step:,}+"
CATEGORY_ORDER = [
    "AI & automation", "Local & professional services", "E-commerce",
    "Marketing & content", "Physical & print products",
    "Digital & subscription products", "Content & personal brand",
]
MINOR = {'a', 'an', 'the', 'and', 'but', 'or', 'nor', 'for', 'so', 'yet', 'at',
         'by', 'in', 'of', 'on', 'to', 'up', 'as', 'is', 'it', 'vs'}


# ---------- small helpers ----------

def title_case(s):
    """Like toTitleCase() in app.js, but keeps words the source already
    capitalized on purpose (AI, PNG, YouTube, PDFs, AI-generated)."""
    words = s.split(' ')
    out = []
    for i, w in enumerate(words):
        if not w:
            out.append(w)
            continue
        if re.search(r'[A-Z]', w[1:]):
            out.append(w)
            continue
        low = w.lower()
        if i != 0 and i != len(words) - 1 and low in MINOR:
            out.append(low)
        else:
            out.append(low[:1].upper() + low[1:])
    return ' '.join(out)


def short_title(x):
    """The gig's short headline (2-6 words); falls back to the full name."""
    return x.get('title') or title_case(x['name'])


def sentence(s):
    s = (s or '').strip()
    return s[:1].upper() + s[1:]


def slugify(name):
    """Same as slugifyProducer() in app.js."""
    s = re.sub(r'[^a-z0-9]+', '-', (name or '').lower())
    return s.strip('-')[:60]


def fmt_date(d):
    try:
        dt = datetime.date.fromisoformat(d)
    except (TypeError, ValueError):
        return None
    return dt.strftime('%b ') + str(dt.day) + dt.strftime(', %Y')


def fmt_month(d):
    """'2026-11' (or a full date) -> 'November 2026'."""
    try:
        dt = datetime.date.fromisoformat((d or '')[:7] + '-01')
    except ValueError:
        return None
    return dt.strftime('%B %Y')


def cost_is_estimate(x):
    import sys
    sys.path.insert(0, os.path.join(ROOT, 'tools'))
    from cost_levels import is_estimate
    return is_estimate(x)


def cost_short(x):
    """Card/headline cost: the 4-level band (tools/cost_levels.py), e.g. "Under $100 to start"."""
    lv = x.get('cost_level')
    return f"{lv} to start" if lv else x['cost'].split(' (')[0]


def esc(s):
    return html.escape(s or '', quote=True)


def trim(s, n):
    s = ' '.join((s or '').split())
    if len(s) <= n:
        return s
    return s[:n].rsplit(' ', 1)[0].rstrip(',;:.') + '…'


def data_uri(path, mime):
    with open(path, 'rb') as f:
        return f'data:{mime};base64,' + base64.b64encode(f.read()).decode()


def avatar_file(creator):
    rel = f"assets/avatars/avatar-{slugify(creator)}.jpg"
    return rel if os.path.exists(os.path.join(ROOT, rel)) else None


def by_date_desc(items):
    return sorted(items, key=lambda x: (x.get('published') or '', x['id']), reverse=True)


# ---------- site model ----------

def video_key(url):
    """Same video can appear as watch?v=, youtu.be/, with &t= or &list= tails;
    reduce each to the 11-character video ID (non-YouTube links as-is).
    Mirrors videoKey() in app.js."""
    m = re.search(r'(?:[?&]v=|youtu\.be/|/shorts/)([A-Za-z0-9_-]{11})', url or '')
    return m.group(1) if m else (url or '')


class Site:
    def __init__(self, ideas, release):
        # Same creator written two ways ("Sabrina Ramonov" / "Sabrina Ramonov 🍄",
        # "Tiger Insight" / "Tiger Insight™") would make two pages at one address and stop
        # the build, leaving new gigs without pages (Nov 5, 2026). Use the most common
        # spelling for every gig of that creator (pages only; ideas.json is not changed).
        spellings = {}
        for x in ideas:
            spellings.setdefault(slugify(x['found']), []).append(x['found'])
        best = {s: max(set(v), key=lambda n: (v.count(n), -len(n))) for s, v in spellings.items()}
        ideas = [dict(x, found=best[slugify(x['found'])]) for x in ideas]
        self.all = ideas
        if release.get('release_all'):
            self.pages = list(ideas)
        else:
            wanted = set(release.get('released', []))
            self.pages = [x for x in ideas if x['id'] in wanted]
        self.page_ids = {x['id'] for x in self.pages}
        self.intros = json.load(open(os.path.join(ROOT, 'tools', 'category_intros.json')))
        pf = os.path.join(ROOT, 'tools', 'creator_profiles.json')
        self.profiles = {k: v for k, v in json.load(open(pf)).items() if not k.startswith('_')} if os.path.exists(pf) else {}
        # A creator gets a page once they have at least two released ideas;
        # a one-item creator page would just repeat that idea's summary.
        counts = {}
        for x in self.pages:
            counts[x['found']] = counts.get(x['found'], 0) + 1
        # Featured creators (outreach targets, listed in pages-release.json)
        # always get a page, and it covers ALL their ideas, not just released ones.
        all_names = {x['found'] for x in ideas}
        self.featured = {c for c in release.get('featured_creators', []) if c in all_names}
        missing = set(release.get('featured_creators', [])) - all_names
        if missing:
            raise SystemExit(f'featured_creators not found in ideas.json: {sorted(missing)}')
        self.creators = sorted({c for c, n in counts.items() if c and n >= 2} | self.featured)
        self.creator_set = set(self.creators)
        # Ideas per source video (counted across ALL ideas, released or not),
        # so list-style videos can say "One of N ideas covered in this video".
        # Page titles shared by two gigs get the creator's name added (Nov 5, 2026: one duplicate).
        tc = {}
        for x in self.pages:
            k = title_case(x['name']).lower(); tc[k] = tc.get(k, 0) + 1
        self.dup_titles = {k for k, n in tc.items() if n > 1}
        sc = {}
        for x in self.pages:
            k = short_title(x).lower(); sc[k] = sc.get(k, 0) + 1
        self.dup_short = {k for k, n in sc.items() if n > 1}
        # Viewer-comment summaries by video ID ("What Viewers Say"; see viewers_section()).
        vf = os.path.join(ROOT, 'data', 'viewers.json')
        self.viewers = json.load(open(vf, encoding='utf-8')).get('videos', {}) if os.path.exists(vf) else {}
        self.video_counts = {}
        for x in ideas:
            k = video_key(x.get('url'))
            self.video_counts[k] = self.video_counts.get(k, 0) + 1

    def viewers_section(self, idea, today=None):
        """(text, note) for the "What Viewers Say" section, or None to leave it out.
        Mirrors viewersFor() in tool/results.js. Kevin, Nov 19, 2026:
          summarized -> our 2-3 sentence summary (a gig-specific line wins over the video's)
          few / off  -> a fixed fallback line
          no entry   -> the "still new" line if the video is under VIEWERS_WAIT_DAYS old;
                        older gigs still in the backlog show nothing until summarized"""
        v = self.viewers.get(video_key(idea.get('url')))
        if v:
            month = fmt_month(v.get('date'))
            note = f'Our summary of the viewer comments under the source video, as of {month}.' if month else ''
            st = v.get('status')
            if st == 'summarized':
                text = (v.get('gigs') or {}).get(idea['id']) or v.get('text')
                if text:
                    return text, note
            elif st == 'few':
                return 'Too few viewer comments to summarize.', ''
            elif st == 'off':
                return 'Comments are turned off on this video.', ''
            return None
        try:
            age = ((today or datetime.date.today()) - datetime.date.fromisoformat(idea.get('published') or '')).days
        except ValueError:
            return None
        if age < VIEWERS_WAIT_DAYS:
            return VIEWERS_NEW_TEXT, ''
        return None

    def video_count(self, idea):
        return self.video_counts.get(video_key(idea.get('url')), 1)

    def total(self):
        return len(self.all)

    def in_category(self, cat, released_only=True):
        pool = self.pages if released_only else self.all
        return [x for x in pool if x['category'] == cat]

    def by_creator(self, name):
        return [x for x in self.pages if x['found'] == name]

    def by_creator_all(self, name):
        return [x for x in self.all if x['found'] == name]

    def related(self, idea, k=5):
        """Other released ideas in the same category, most shared topic tags
        first, one per creator so the list shows a spread of sources."""
        mine = {t.lower() for t in idea.get('tags', [])}
        pool = [x for x in self.pages if x['category'] == idea['category'] and x['id'] != idea['id']]
        pool.sort(key=lambda x: (-len(mine & {t.lower() for t in x.get('tags', [])}), x['id']))
        picked, seen = [], {idea['found']}
        for x in pool:
            if x['found'] not in seen:
                picked.append(x)
                seen.add(x['found'])
            if len(picked) == k:
                break
        return picked


# ---------- shared page shell ----------

PAGE_CSS = """
/* Gig, category and creator pages (built by tools/build_pages.py).
   Since Nov 5, 2026 these use the main site look: site.css (header, menu, footer,
   colors, fonts) plus the styles below. No more styles.css on these pages. */
.site-strip { margin: -10px 0 22px; font-size: 15px; line-height: 1.5; color: var(--body); background: var(--tint); border: 1px solid var(--line); border-radius: 10px; padding: 9px 14px; }
.site-strip a { color: #1A56DB; font-weight: 600; white-space: nowrap; }
.gig-meta li.jump { background: #FFFFFF; border: 1.5px solid var(--navy); padding: 4px 11px; }
.gig-meta li.jump a { color: var(--navy); }
#the-truth { scroll-margin-top: 90px; background: #FCE9DC; border: 1px solid #F3C3A5; border-left: 5px solid var(--accent); border-radius: 12px; padding: 18px 20px 16px; }
#the-truth h2 { color: var(--accent-dark); }
.truth-note { margin: 10px 0 0; font-size: 14px; font-style: italic; color: var(--muted); }
.after-truth { margin: 26px 0 0; font-size: 17px; color: var(--body); background: var(--accent-tint); border-radius: 10px; padding: 12px 16px; }
.after-truth a { color: var(--accent-dark); font-weight: 700; }
.page { max-width: 860px; margin: 0 auto; padding: 28px 24px 56px; }
.crumbs { font-size: 15px; color: var(--muted); margin: 0 0 22px; }
.crumbs a { color: #0F4C68; text-decoration: none; font-weight: 600; }
.crumbs a:hover { text-decoration: underline; }
.crumbs span[aria-hidden] { margin: 0 8px; color: var(--field); }
.gig-head { display: flex; gap: 20px; align-items: center; }
.gig-av { width: 88px; height: 88px; border-radius: 50%; object-fit: cover; flex-shrink: 0; background: #DCE8EE; }
.gig-head h1, .list-head h1 { font-size: 40px; font-weight: 800; line-height: 1.1; letter-spacing: -0.01em; text-wrap: balance; }
.gig-dek { margin: 8px 0 0; font-size: 19px; line-height: 1.45; color: var(--body); }
.gig-meta { display: flex; flex-wrap: wrap; gap: 8px; margin: 12px 0 0; padding: 0; list-style: none; }
.gig-meta li { font-size: 14px; font-weight: 600; background: var(--tint2); color: var(--navy); border-radius: 999px; padding: 5px 12px; }
.gig-meta li.cat { background: var(--accent-tint); color: var(--accent-dark); }
.gig-meta a { color: inherit; text-decoration: none; }
.gig-meta a:hover { text-decoration: underline; }
.gig-date { margin: 10px 0 0; font-size: 15px; color: var(--muted); }
.gig-date a { color: var(--body); font-weight: 600; }
.gig-cost { margin: 6px 0 0; font-size: 15px; color: var(--muted); }
.gig-cost strong { color: var(--body); font-weight: 600; }
.gig-cost .est { font-style: italic; }
.share-actions { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin: 22px 0 0; }
.pbtn { display: inline-flex; align-items: center; gap: 7px; font: inherit; font-size: 15px; font-weight: 600; padding: 9px 16px; border-radius: 8px; border: 1.5px solid var(--navy); background: #FFFFFF; color: var(--navy); text-decoration: none; cursor: pointer; }
.pbtn:hover, .pbtn:focus-visible { background: var(--navy); color: #FFFFFF; }
.copied { font-size: 15px; font-weight: 600; color: #15803D; }
.source-box { margin: 26px 0 0; background: var(--tint); border: 1px solid var(--line); border-radius: 12px; padding: 16px 20px; }
.source-box .lab { font-family: Outfit, system-ui, sans-serif; font-size: 13px; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: var(--muted); margin: 0 0 4px; }
.source-box p { margin: 0; font-size: 17px; line-height: 1.5; color: var(--ink); }
.source-box a { color: #1A56DB; font-weight: 600; }
.source-box .note { margin-top: 4px; font-size: 14px; color: var(--muted); font-style: italic; }
.gig-sec { margin: 30px 0 0; }
.gig-sec h2 { font-size: 22px; font-weight: 700; color: var(--navy); margin: 0 0 8px; }
.gig-sec p { margin: 0; font-size: 18px; line-height: 1.65; color: var(--body); max-width: 68ch; }
.more { margin-top: 52px; padding-top: 32px; border-top: 2px solid var(--line); }
.more h2, .list-page h2 { font-size: 24px; font-weight: 700; margin: 0 0 12px; }
.link-list { list-style: none; margin: 0 0 14px; padding: 0; }
.link-list li { border-bottom: 1px solid var(--line); padding: 12px 0; }
.link-list li a { font-family: Outfit, system-ui, sans-serif; font-size: 18px; font-weight: 600; color: var(--navy); text-decoration: none; }
.link-list li a:hover { color: var(--accent-dark); text-decoration: underline; }
.link-list li small { display: block; color: var(--muted); font-size: 14px; margin-top: 3px; }
.link-list li p { margin: 5px 0 0; color: var(--body); font-size: 16px; line-height: 1.5; max-width: 68ch; }
.see-all { display: inline-block; margin: 0 0 34px; color: var(--accent-dark); font-weight: 700; text-decoration: none; font-size: 16px; }
.see-all:hover { text-decoration: underline; }
.cta-pair { display: grid; grid-template-columns: 1fr 1fr; gap: 18px; margin: 18px 0 0; }
.cta-pair.cta-one { grid-template-columns: 1fr; max-width: 520px; margin-left: auto; margin-right: auto; }
.cta-card { text-decoration: none; color: var(--ink); background: #FFFFFF; border: 2.5px solid var(--accent); border-radius: 14px; padding: 22px; display: flex; flex-direction: column; gap: 8px; text-align: center; }
.cta-card.quiz { border-color: var(--navy); }
.cta-card b { font-family: Outfit, system-ui, sans-serif; font-size: 22px; font-weight: 700; color: var(--navy); }
.cta-card span { font-size: 16px; line-height: 1.45; color: var(--body); flex-grow: 1; }
.cta-card em { font-style: normal; margin-top: 6px; display: block; background: var(--accent); color: #FFFFFF; font-weight: 700; font-size: 17px; border-radius: 8px; padding: 12px 16px; }
.cta-card.quiz em { background: var(--navy); }
.cta-card:hover { box-shadow: 0 10px 26px rgba(15,61,87,0.14); color: var(--ink); }
.list-head { display: flex; gap: 18px; align-items: center; }
.list-intro { font-size: 18px; line-height: 1.6; color: var(--body); max-width: 68ch; margin: 16px 0 6px; }
.list-count { color: var(--muted); font-size: 15px; margin: 0 0 22px; }
.cat-nav { display: flex; flex-wrap: wrap; gap: 8px; margin: 0 0 28px; padding: 0; list-style: none; }
.cat-nav a { display: inline-block; font-size: 15px; font-weight: 600; padding: 6px 14px; border: 1.5px solid var(--line); border-radius: 999px; text-decoration: none; color: var(--navy); background: #FFFFFF; }
.cat-nav a:hover, .cat-nav a[aria-current] { border-color: var(--accent); color: var(--accent-dark); background: var(--accent-tint); }
.fc-stats { display: flex; flex-wrap: wrap; gap: 12px; margin: 18px 0 8px; }
.fc-stats div { flex: 1 1 140px; background: #FFFFFF; border: 1px solid var(--line); border-radius: 12px; padding: 14px 16px; }
.fc-stats strong { display: block; font-family: Outfit, system-ui, sans-serif; font-size: 34px; font-weight: 800; line-height: 1; color: var(--navy); }
.fc-stats span { display: block; margin-top: 4px; color: var(--muted); font-size: 15px; }
.fc-cta { margin: 18px 0 30px; }
.fc-cta .btn { font-size: 18px; padding: 14px 24px; }
.fc-cats { display: flex; flex-wrap: wrap; gap: 8px; list-style: none; margin: 0 0 28px; padding: 0; }
.fc-cats li { font-size: 15px; padding: 6px 13px; border: 1.5px solid var(--line); border-radius: 999px; background: #FFFFFF; }
.fc-cats a { color: var(--navy); font-weight: 600; text-decoration: none; }
.fc-cats a:hover { text-decoration: underline; }
.fc-cats span { color: var(--muted); font-weight: 600; margin-left: 4px; }
.fc-about { background: var(--tint); border: 1px solid var(--line); border-radius: 12px; padding: 18px 20px; margin: 6px 0 10px; }
.fc-about h2 { margin: 0 0 6px !important; }
.fc-facts { margin: 0; color: var(--body); font-size: 16px; }
.fc-facts a { color: #1A56DB; font-weight: 600; }
.fc-quote { margin: 12px 0 0; padding: 2px 0 2px 14px; border-left: 3px solid var(--accent); }
.fc-quote p { margin: 0; font-size: 17px; line-height: 1.55; font-style: italic; color: var(--ink); }
.fc-quote cite { display: block; margin-top: 4px; font-size: 14px; font-style: normal; color: var(--muted); }
.fc-asof { margin: 10px 0 0; font-size: 13px; color: var(--muted); }
.fc-note { color: var(--muted); font-size: 15px; margin: -4px 0 6px; }
.page .signup-wrap { margin: 48px 0 0; }
.page .signup { background: var(--accent-tint); border: 2px solid #F6D3BF; border-radius: 14px; padding: 22px 24px; margin: 0; }
.page .signup-kicker { margin: 0 0 4px; }
.page .signup .signup-head { font-size: 24px; font-weight: 700; }
.page .signup p { font-size: 16px; }
.page .signup-row input { border: 2px solid #8FA5B2; border-radius: 10px; padding: 12px 14px; }
.page .signup-row button { padding: 12px 20px; font-weight: 700; }
@media (max-width: 760px) {
  .page { padding: 20px 16px 44px; }
  .gig-head { align-items: flex-start; gap: 14px; }
  .gig-av { width: 64px; height: 64px; }
  .gig-head h1, .list-head h1 { font-size: 30px; }
  .gig-dek { font-size: 17px; }
  .gig-sec p { font-size: 17px; }
  .cta-pair { grid-template-columns: 1fr; }
  .page .signup-row button { width: 100%; }
}
"""

COPY_SCRIPT = """<script>
(function () {
  var b = document.getElementById('copy-link-btn'), m = document.getElementById('copied-msg');
  if (!b) return;
  b.addEventListener('click', function () {
    var u = b.getAttribute('data-url');
    function done() { m.hidden = false; setTimeout(function () { m.hidden = true; }, 2500); }
    if (navigator.clipboard) {
      navigator.clipboard.writeText(u).then(done, function () { window.prompt('Copy this link:', u); });
    } else { window.prompt('Copy this link:', u); }
  });
})();
</script>"""


class Ctx:
    """Link and asset paths. Real pages use site-relative paths; a preview
    points at the live site and embeds images so it works on its own."""
    def __init__(self, preview):
        self.preview = preview
        self.base = SITE if preview else ''

    def home(self):
        return f"{self.base}/"

    def idea(self, i):
        return f"{self.base}/ideas/{i['id']}/"

    def cat(self, name):
        return f"{self.base}/category/{slugify(name)}/"

    def creator(self, name):
        return f"{self.base}/creator/{slugify(name)}/"

    def tool(self, query, open_id=None):
        """Link into the gig browser (the home page, / — was /tool/ until Nov 19, 2026) with a search already run
        (and optionally one gig opened and placed first)."""
        q = f"?q={quote(query)}"
        if open_id:
            q += f"&open={quote(open_id)}"
        return f"{self.base}/{q}"

    def img(self, rel, mime):
        if self.preview:
            return data_uri(os.path.join(ROOT, rel), mime)
        return '/' + rel


# Bottom of every built page (idea, category and creator pages): the two paths (Gig Finder,
# quiz) and the weekly email signup (Kit form 10117206, Production Process §17). Matches the
# homepage since Nov 5, 2026.
def bottom_html(ctx):
    return f"""<section class="signup-wrap">
    <div class="cta-pair cta-one">
      <a class="cta-card" href="{ctx.base}/" data-cta="page-browse"><b>Browse the Database</b><span>Search by keyword, filter by gig type, or search by creator.</span><em>Explore the Gig Database</em></a>
    </div>
  </section>
  <section class="signup-wrap">
    <form class="signup shi-signup" action="https://app.kit.com/forms/10117206/subscriptions" method="post" data-src="gig-page">
      <p class="signup-kicker">Free Newsletter</p>
      <h2 class="signup-head">New gigs in your inbox every week</h2>
      <p>One email a week: the Gig of the Week, with our honest take, plus 7 more of the newest work-at-home gigs. Unsubscribe anytime. <a href="{ctx.base}/privacy/">Privacy</a></p>
      <div class="signup-row"><label class="sr" for="shi-email">Your email address</label><input id="shi-email" type="email" name="email_address" placeholder="Your email address" autocomplete="email" required><button type="submit">Subscribe Free</button></div>
    </form>
  </section>"""


PAGE_SCRIPT = """<script>
document.querySelectorAll('form.shi-signup').forEach(f => f.addEventListener('submit', () => { try { if (typeof gtag === 'function') gtag('event', 'email_signup', { form: f.dataset.src, transport_type: 'beacon' }); } catch (e) {} }));
document.addEventListener('click', e => { const a = e.target.closest('[data-cta]'); if (a) { try { gtag('event', 'cta_click', { cta: a.dataset.cta }); } catch (err) {} } });
(function () { const b = document.getElementById('menu-btn'), n = document.getElementById('home-nav'); if (!b) return;
  b.addEventListener('click', () => { const o = b.getAttribute('aria-expanded') !== 'true'; b.setAttribute('aria-expanded', String(o)); n.classList.toggle('open', o); }); })();
</script>"""


def footer_html(ctx):
    cats = ' · '.join(f'<a href="{ctx.cat(c)}">{esc(cat_name(c))}</a>' for c in DISPLAY_ORDER)
    return f"""<footer class="site-footer h-footer">
  <div class="wrap">
    <nav class="h-foot-links" aria-label="Footer">
      <a href="{ctx.base}/">Browse Database</a>
      <a href="{ctx.base}/subscribe/">Subscribe</a>
      <a href="{ctx.base}/about.html">About</a>
      <a href="mailto:website@sidehustleintel.org">Contact</a>
      <a href="{ctx.base}/privacy/">Privacy</a>
    </nav>
    <p class="h-foot-cats">Browse by type: {cats}</p>
    <p>© 2026 SideHustleIntel.org · Each gig is a summary of an idea from a creator&rsquo;s YouTube video, linked in its Source box. Creator names are shown for reference only and imply no endorsement. No income is promised or guaranteed.</p>
  </div>
</footer>"""


def shell(ctx, site, *, title, desc, canonical, og_type, schema, main, extra_script=''):
    if ctx.preview:
        with open(os.path.join(ROOT, 'site.css')) as f:
            site_css = f.read()
        css = f"<style>{site_css}\n{PAGE_CSS}</style>"
        head_start = '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="UTF-8">\n<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        analytics = ''
    else:
        css = (f'<link rel="stylesheet" href="/site.css?v={SITE_CSS_VERSION}">\n'
               f'<link rel="stylesheet" href="/idea-page.css?v={PAGE_CSS_VERSION}">')
        head_start = ('<!DOCTYPE html>\n<html lang="en">\n<head>\n'
                      '<meta charset="UTF-8">\n'
                      '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n')
        analytics = ('<script async src="https://www.googletagmanager.com/gtag/js?id=G-XP9MDRLCHP"></script>\n'
                     "<script>window.dataLayer=window.dataLayer||[];function gtag(){dataLayer.push(arguments);}"
                     "gtag('js',new Date());gtag('config','G-XP9MDRLCHP');</script>\n"
                     # Microsoft Clarity: visit recordings and heatmaps (project z928e0q6vl, Nov 5, 2026)
                     '<script>(function(c,l,a,r,i,t,y){c[a]=c[a]||function(){(c[a].q=c[a].q||[]).push(arguments)};t=l.createElement(r);t.async=1;t.src="https://www.clarity.ms/tag/"+i;y=l.getElementsByTagName(r)[0];y.parentNode.insertBefore(t,y);})(window,document,"clarity","script","z928e0q6vl");</script>\n')
    logo = ctx.img('assets/logo-horizontal.png', 'image/png')
    b = ctx.base
    doc = f"""{head_start}{analytics}<title>{esc(title)} — Side Hustle Intel</title>
<meta name="description" content="{esc(desc)}">
<link rel="canonical" href="{canonical}">
<meta property="og:type" content="{og_type}">
<meta property="og:site_name" content="Side Hustle Intel">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:url" content="{canonical}">
<meta property="og:image" content="{SITE}/assets/og-share.jpg">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">
<link rel="apple-touch-icon" href="/assets/apple-touch-icon.png">
<link rel="icon" type="image/png" sizes="32x32" href="/assets/favicon-32.png">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Outfit:wght@500;600;700;800&family=Source+Sans+3:wght@400;500;600;700&display=swap" rel="stylesheet">
{css}
<script type="application/ld+json">{json.dumps(schema, ensure_ascii=False)}</script>
</head>
<body class="gig-site">

<header class="site-header home-header">
  <div class="wrap">
    <a href="{ctx.home()}" class="home-logo"><img class="logo" src="{logo}" alt="Side Hustle Intel home" width="1782" height="169"></a>
    <button type="button" class="menu-btn" id="menu-btn" aria-expanded="false" aria-controls="home-nav">
      <svg width="22" height="22" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 6h18M3 12h18M3 18h18" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg>
      Menu
    </button>
    <nav class="nav home-nav" id="home-nav" aria-label="Main">
      <a href="{b}/" data-cta="page-header">Browse Database</a>
      <a href="{b}/subscribe/" data-cta="page-header-subscribe">Subscribe</a>
      <a href="{b}/about.html">About</a>
      <a href="{b}/comments/" data-cta="page-header-comments">Comments/Suggestions</a>
    </nav>
  </div>
</header>

<div class="page">
{main}
{bottom_html(ctx)}
</div>

{footer_html(ctx)}
{PAGE_SCRIPT}
{extra_script}
</body>
</html>
"""
    return doc


def browse_all_box(ctx, site, text=''):
    """Replaced on Nov 5, 2026 by the two-path cards at the bottom of every page."""
    return ''


def crumbs(ctx, *parts):
    items = [f'<a href="{ctx.home()}">Home</a>']
    for label, href in parts:
        items.append(f'<a href="{href}">{esc(label)}</a>' if href else f'<span>{esc(label)}</span>')
    return '<nav class="crumbs" aria-label="Breadcrumb">' + '<span aria-hidden="true">›</span>'.join(items) + '</nav>'


def breadcrumb_schema(parts):
    return {
        "@context": "https://schema.org", "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": n + 1, "name": name, "item": url}
            for n, (name, url) in enumerate(parts)],
    }


# ---------- idea page ----------

def idea_page(idea, site, ctx):
    short = short_title(idea)             # short headline shown on the page
    # Search title (Kevin approved Nov 9, 2026: matches "is X worth it / legit" searches).
    # The creator's name is added when two gigs share a short headline.
    head = f"{short} ({idea['found']})" if short.lower() in site.dup_short else short
    t = f"{head}: Is It Worth It? The Honest Take"
    url = f"{SITE}/ideas/{idea['id']}/"
    # Search description: our Truth first, then the cost level.
    tail = f" ({cost_short(idea)})"
    desc = trim('The truth, as we see it: ' + idea['truth'], 155 - len(tail)) + tail
    date_txt = fmt_date(idea.get('published'))
    others = [x for x in site.by_creator(idea['found']) if x['id'] != idea['id']]
    rel = site.related(idea)
    av = avatar_file(idea['found'])
    avatar = (f'<img class="gig-av" src="{ctx.img(av, "image/jpeg")}" alt="{esc(idea["found"])}">'
              if av else f'<img class="gig-av" src="{ctx.img("assets/avatars/silhouette.svg", "image/svg+xml")}" alt="">')

    schema = [
        {
            "@context": "https://schema.org", "@type": "Article",
            "headline": t, "description": desc, "url": url,
            "datePublished": idea.get('published'),
            "articleSection": cat_name(idea['category']),
            "keywords": ', '.join(idea.get('tags', [])),
            "isBasedOn": {"@type": "VideoObject", "url": idea['url'],
                          "creator": {"@type": "Person", "name": idea['found']}},
            "publisher": {"@type": "Organization", "name": "Side Hustle Intel", "url": SITE + "/"},
        },
        breadcrumb_schema([("Home", SITE + "/"),
                           (cat_name(idea['category']), f"{SITE}/category/{slugify(idea['category'])}/"),
                           (t, url)]),
    ]

    rel_items = ''.join(
        f'<li><a href="{ctx.idea(x)}">{esc(short_title(x))}</a>'
        f'<small>{esc(x["found"])} &middot; {esc(cost_short(x))}</small></li>' for x in rel)
    rel_block = ''
    if rel:
        rel_block = f"""<h2>More in {esc(cat_name(idea['category']))}</h2>
    <ul class="link-list">{rel_items}</ul>
    <a class="see-all" href="{ctx.cat(idea['category'])}">All {esc(cat_name(idea['category']))} gigs &rarr;</a>"""
    creator_block = ''
    if others:
        items = ''.join(
            f'<li><a href="{ctx.idea(x)}">{esc(short_title(x))}</a>'
            f'<small>{esc(cat_name(x["category"]))}</small></li>' for x in others[:5])
        creator_block = f"""<h2>More from {esc(idea['found'])}</h2>
    <ul class="link-list">{items}</ul>"""
    has_cp = idea['found'] in site.creator_set
    creator_link = (f'<a class="see-all" href="{ctx.creator(idea["found"])}">'
                    f'All gigs from {esc(idea["found"])} &rarr;</a>') if has_cp else ''
    creator_name = (f'<a href="{ctx.creator(idea["found"])}">{esc(idea["found"])}</a>'
                    if has_cp else esc(idea['found']))

    if idea.get('video_title'):
        source_label = esc(idea['video_title'])
    else:
        source_label = 'Watch the video' if 'youtu' in (idea.get('url') or '') else 'View the source'
    n_in_video = site.video_count(idea)
    source_note = (f'<p class="note">One of {n_in_video} gigs covered in this video</p>'
                   if n_in_video > 1 else '')
    # Second title (Kevin, Dec 14, 2026): some creators test two titles on YouTube, or rename
    # a video. Any other title we have seen is listed so the gig can be found under either.
    alts = [t for t in (idea.get('other_titles') or []) if t and t != idea.get('video_title')]
    if alts:
        source_note += ('<p class="note">Also listed on YouTube as: '
                        + '; '.join(f'&ldquo;{esc(t)}&rdquo;' for t in alts) + '</p>')

    vw = site.viewers_section(idea)
    viewers_html = (f'\n    <section class="gig-sec" id="what-viewers-say"><h2>What Viewers Say</h2><p>{esc(vw[0])}</p>'
                    + (f'<p class="truth-note">{esc(vw[1])}</p>' if vw[1] else '') + '</section>') if vw else ''
    fb = 'https://www.facebook.com/sharer/sharer.php?u=' + url
    dek = (f'<p class="gig-dek">{esc(sentence(idea["name"]))}</p>' if len(idea['name'].split()) > 6 else '')
    main = f"""<main class="idea-page">
  {crumbs(ctx, (cat_name(idea['category']), ctx.cat(idea['category'])))}
  <p class="site-strip">Side Hustle Intel sums up work-at-home ideas from YouTube videos and tells you the truth about each one. Over 1,000 gigs, free. <a href="{ctx.base}/about.html">How it works</a></p>

  <article>
    <div class="gig-head">
      {avatar}
      <div>
        <h1>{esc(short)}</h1>
        {dek}
      </div>
    </div>
    <ul class="gig-meta">
      <li class="cat"><a href="{ctx.cat(idea['category'])}">{esc(cat_name(idea['category']))}</a></li>
      <li class="cost">{esc(cost_short(idea))}</li>
      <li class="jump"><a href="#the-truth" data-cta="page-jump-truth">Jump to The Truth &darr;</a></li>
    </ul>
    <p class="gig-date">{f'Video published {esc(date_txt)} by ' if date_txt else 'From '}{creator_name}</p>
    <p class="gig-cost"><strong>Startup cost:</strong> {esc(idea['cost'])}{' <span class="est">(our estimate; the video doesn&rsquo;t give figures)</span>' if cost_is_estimate(idea) else ''}</p>

    <div class="share-actions">
      <button type="button" class="pbtn" id="copy-link-btn" data-url="{url}">Copy link to this gig</button>
      <a class="pbtn" href="{esc(fb)}" target="_blank" rel="noopener">Share on Facebook</a>
      <span class="copied" id="copied-msg" hidden>Link copied</span>
    </div>

    <div class="source-box">
      <p class="lab">Source video</p>
      <p>{esc(idea['found'])} &middot; <a href="{esc(idea['url'])}" target="_blank" rel="noopener" data-cta="page-source">{source_label}&nbsp;&#8599;</a></p>{source_note}
    </div>
    <section class="gig-sec"><h2>What It Is</h2><p>{esc(idea['what'])}</p></section>
    <section class="gig-sec"><h2>The Pitch</h2><p>{esc(idea['pitch'])}</p></section>
    <section class="gig-sec"><h2>Who It&rsquo;s Best For</h2><p>{esc(idea['best'])}</p></section>
    <section class="gig-sec" id="the-truth"><h2>The Truth <span style="font-weight:600">(as we see it)</span></h2><p>{esc(idea['truth'])}</p><p class="truth-note">Our assessment, based on the video and what&rsquo;s typical across similar videos. We don&rsquo;t independently verify income claims or prices.</p></section>{viewers_html}
    <p class="after-truth">Not sure this one&rsquo;s for you? <a href="{ctx.base}/" data-cta="page-after-truth-browse">Browse more gigs</a> by topic or by what fits your life.</p>
  </article>

  <section class="more">
    {rel_block}
    {creator_block}
    {creator_link}
  </section>
</main>"""
    return shell(ctx, site, title=t, desc=desc, canonical=url, og_type='article',
                 schema=schema, main=main, extra_script=COPY_SCRIPT)


# ---------- list items used on category and creator pages ----------

def list_item(x, ctx, show):
    meta = x['found'] if show == 'creator' else cat_name(x['category'])
    return (f'<li><a href="{ctx.idea(x)}">{esc(short_title(x))}</a>'
            f'<small>{esc(meta)} &middot; {esc(cost_short(x))}</small>'
            f'<p>{esc(trim(x["what"], 180))}</p></li>')


def item_list_schema(items, name, url):
    return {
        "@context": "https://schema.org", "@type": "CollectionPage",
        "name": name, "url": url,
        "mainEntity": {
            "@type": "ItemList", "numberOfItems": len(items),
            "itemListElement": [
                {"@type": "ListItem", "position": n + 1,
                 "url": f"{SITE}/ideas/{x['id']}/", "name": title_case(x['name'])}
                for n, x in enumerate(items)],
        },
    }


# ---------- category page ----------

def category_page(cat, site, ctx):
    items = by_date_desc(site.in_category(cat))
    total_in_cat = len(site.in_category(cat, released_only=False))
    url = f"{SITE}/category/{slugify(cat)}/"
    intro = site.intros.get(cat, '')
    title = f"{title_case(cat_name(cat))} Work-at-Home Gigs, With the Real Catch"
    desc = trim(intro, 155)
    current = ' aria-current="page"'
    nav = ''.join(
        f'<li><a href="{ctx.cat(c)}"{current if c == cat else ""}>{esc(cat_name(c))}</a></li>'
        for c in DISPLAY_ORDER)
    if len(items) < total_in_cat:
        count = (f"{len(items)} of the {total_in_cat} gigs of this type have their own page so far. "
                 f"The Gig Finder has all of them.")
    else:
        count = f"{len(items)} gigs, newest first."
    schema = [item_list_schema(items, title, url),
              breadcrumb_schema([("Home", SITE + "/"), (cat_name(cat), url)])]
    main = f"""<main class="idea-page list-page">
  {crumbs(ctx, (cat_name(cat), None))}
  <div class="list-head"><h1>{esc(cat_name(cat))}</h1></div>
  <p class="list-intro">{esc(intro)}</p>
  <p class="list-count">{esc(count)}</p>
  <ul class="cat-nav" aria-label="Categories">{nav}</ul>
  <ul class="link-list">{''.join(list_item(x, ctx, 'creator') for x in items)}</ul>
  {browse_all_box(ctx, site, 'Search every idea in the database by keyword, category or creator.')}
</main>"""
    return shell(ctx, site, title=title, desc=desc, canonical=url, og_type='website',
                 schema=schema, main=main)


# ---------- creator page ----------

def featured_creator_page(name, site, ctx):
    """Full page for an outreach target: every idea of theirs in the database,
    the videos they came from, and a way into the search tool."""
    items = by_date_desc(site.by_creator_all(name))
    url = f"{SITE}/creator/{slugify(name)}/"
    n = len(items)
    videos = {}
    for x in items:
        k = video_key(x.get('url'))
        v = videos.setdefault(k, {'url': x['url'], 'title': x.get('video_title') or '', 'date': x.get('published') or '', 'n': 0})
        v['n'] += 1
    vids = sorted(videos.values(), key=lambda v: (v['date'], v['title']), reverse=True)
    nv = len(vids)
    cats = {}
    for x in items:
        cats[x['category']] = cats.get(x['category'], 0) + 1
    cat_list = sorted(cats.items(), key=lambda kv: (-kv[1], kv[0]))
    idea_w = 'gig' if n == 1 else 'gigs'
    vid_w = 'video' if nv == 1 else 'videos'
    title = creator_title(name, n)
    prof = site.profiles.get(name, {})
    short = prof.get('short') or name
    cv = prof.get('channel_videos')
    his = prof.get('possessive', 'their')
    # "27 of his 67 videos" reads well; "18 of his 668" undersells, so only show the share when it's sizable.
    if cv and cv >= nv and nv / cv >= 0.25:
        has = f"{name} has {nv} of {his} {cv} YouTube videos in Side Hustle Intel"
    elif nv == 1:
        has = f"{name} has one video in Side Hustle Intel"
    else:
        has = f"{name} has {nv} of {his} {vid_w} in Side Hustle Intel"
    def mid(n):  # "Digital products" -> "digital products"; keeps "AI", "YouTube"
        return n if n[1:2].isupper() or n.startswith("AI") or n.startswith("YouTube") else n[0].lower() + n[1:]
    top = [mid(cat_name(c)) for c, _ in cat_list[:2]]
    focus = (", mostly in " + " and ".join(top)) if top else ''
    bio = (f"{has}. {'It covers' if nv == 1 else 'Together they cover'} {n} different work-at-home {idea_w}{focus}. "
           f"We pull out each gig on its own and write it up in plain language: what the gig is, how {short} "
           f"pitches it, who it suits, and our honest take. Every entry links back to the video it came from, "
           f"so you can always hear it from {short} directly.")
    intro = bio
    about = ''
    if prof:
        facts = []
        if prof.get('subscribers'): facts.append(f"{esc(prof['subscribers'])} subscribers")
        if cv: facts.append(f"{cv} videos")
        if prof.get('joined_year'): facts.append(f"on YouTube since {prof['joined_year']}")
        if prof.get('country'): facts.append(esc(prof['country']))
        link = (f' &middot; <a href="{esc(prof["channel_url"])}" target="_blank" rel="noopener">Visit the channel&nbsp;&#8599;</a>'
                if prof.get('channel_url') else '')
        quote = (f'<blockquote class="fc-quote"><p>&ldquo;{esc(prof["quote"])}&rdquo;</p>'
                 f'<cite>{esc(name)}, on {his} YouTube channel</cite></blockquote>' if prof.get('quote') else '')
        about = (f'<div class="fc-about"><h2>About {esc(name)}</h2>'
                 f'<p class="fc-facts">{" &middot; ".join(facts)}{link}</p>{quote}'
                 f'<p class="fc-asof">Channel figures as of {esc(fmt_date(prof["checked"]))}.</p></div>' if prof.get('checked') else '</div>')
    av = avatar_file(name)
    avatar = f'<img class="gig-av" src="{ctx.img(av, "image/jpeg")}" alt="{esc(name)}">' if av else ''
    tool_all = ctx.tool(name)

    def idea_href(x):
        return ctx.idea(x) if x['id'] in site.page_ids else ctx.tool(name, x['id'])

    def vid_li(v):
        label = esc(v['title']) if v['title'] else ('Watch the video' if 'youtu' in v['url'] else 'View the source')
        meta = ' &middot; '.join(p for p in [esc(fmt_date(v['date'])) if v['date'] else '',
                                             f"{v['n']} {'gig' if v['n'] == 1 else 'gigs'}"] if p)
        return (f'<li><a href="{esc(v["url"])}" target="_blank" rel="noopener">{label}&nbsp;&#8599;</a>'
                f'<small>{meta}</small></li>')

    def idea_li(x):
        return (f'<li><a href="{idea_href(x)}">{esc(title_case(x["name"]))}</a>'
                f'<small>{esc(cat_name(x["category"]))} &middot; {esc(cost_short(x))}</small>'
                f'<p>{esc(trim(x["what"], 180))}</p></li>')

    stats = (f'<div class="fc-stats">'
             f'<div><strong>{n}</strong><span>{idea_w} featured</span></div>'
             f'<div><strong>{nv}</strong><span>{vid_w} covered</span></div>'
             f'<div><strong>{len(cats)}</strong><span>{"category" if len(cats) == 1 else "categories"}</span></div>'
             f'</div>')
    cat_html = ''.join(f'<li><a href="{ctx.cat(c)}">{esc(cat_name(c))}</a> <span>{k}</span></li>' for c, k in cat_list)
    schema = [{
        "@context": "https://schema.org", "@type": "CollectionPage", "name": title, "url": url,
        "mainEntity": {"@type": "ItemList", "numberOfItems": n, "itemListElement": [
            {"@type": "ListItem", "position": i + 1,
             "url": (SITE + idea_href(x)) if not ctx.preview else idea_href(x), "name": title_case(x['name'])}
            for i, x in enumerate(items)]},
    }, breadcrumb_schema([("Home", SITE + "/"), (name, url)])]
    main = f"""<main class="idea-page list-page featured-creator">
  {crumbs(ctx, (name, None))}
  <div class="list-head">{avatar}<h1>{esc(name)}</h1></div>
  <p class="list-intro">{esc(intro)}</p>
  {stats}
  {about}
  <p class="fc-cta"><a class="btn" href="{tool_all}">See all {n} in the Gig Finder &rarr;</a></p>
  <h2>Types of gigs</h2>
  <ul class="fc-cats">{cat_html}</ul>
  <h2>Videos featured ({nv})</h2>
  <p class="fc-note">Every gig on Side Hustle Intel links viewers to the video it came from.</p>
  <ul class="link-list fc-videos">{''.join(vid_li(v) for v in vids)}</ul>
  <h2>All {n} {idea_w}</h2>
  <ul class="link-list">{''.join(idea_li(x) for x in items)}</ul>
  {browse_all_box(ctx, site)}
</main>"""
    return shell(ctx, site, title=title, desc=trim(intro, 155), canonical=url,
                 og_type='profile', schema=schema, main=main)


def creator_title(name, n):
    """Search title for creator pages (Kevin approved Nov 9, 2026); neutral wording,
    since creators we email will see it."""
    poss = name + ("'" if name.endswith('s') else "'s")
    return f"{poss} Side Hustle Ideas: {n} Honest Write-up{'' if n == 1 else 's'}"


def creator_page(name, site, ctx):
    if name in site.featured:
        return featured_creator_page(name, site, ctx)
    items = by_date_desc(site.by_creator(name))
    url = f"{SITE}/creator/{slugify(name)}/"
    n = len(items)
    noun = 'gig' if n == 1 else 'gigs'
    intro = (f"{n} work-at-home {noun} from {name}'s videos. Each entry sums up the gig as the "
             f"video presents it and adds our own assessment in The Truth, with a link to the original video.")
    title = creator_title(name, n)
    av = avatar_file(name)
    avatar = f'<img class="gig-av" src="{ctx.img(av, "image/jpeg")}" alt="{esc(name)}">' if av else ''
    schema = [item_list_schema(items, title, url),
              breadcrumb_schema([("Home", SITE + "/"), (name, url)])]
    videos = sorted({x['url'] for x in items})
    vid_word = 'video' if len(videos) == 1 else 'videos'
    main = f"""<main class="idea-page list-page">
  {crumbs(ctx, (name, None))}
  <div class="list-head">{avatar}<h1>{esc(name)}</h1></div>
  <p class="list-intro">{esc(intro)}</p>
  <p class="list-count">Drawn from {len(videos)} {vid_word}.</p>
  <ul class="link-list">{''.join(list_item(x, ctx, 'category') for x in items)}</ul>
  {browse_all_box(ctx, site)}
</main>"""
    return shell(ctx, site, title=title, desc=trim(intro, 155), canonical=url,
                 og_type='profile', schema=schema, main=main)


# ---------- sitemap, robots, homepage index ----------

def sitemap(site):
    urls = [SITE + '/', SITE + '/about.html', SITE + '/comments/']
    urls += [f"{SITE}/category/{slugify(c)}/" for c in CATEGORY_ORDER]
    urls += [f"{SITE}/creator/{slugify(c)}/" for c in site.creators]
    urls += [f"{SITE}/ideas/{x['id']}/" for x in site.pages]
    body = ''.join(f"  <url><loc>{esc(u)}</loc></url>\n" for u in urls)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            f'{body}</urlset>\n'), len(urls)


ROBOTS = f"""User-agent: *
Allow: /
Disallow: /review.html

Sitemap: {SITE}/sitemap.xml
"""


# Old addresses that Google still shows (Search Console, Nov 9, 2026), forwarded to the
# page that replaced them. Add a line here whenever a creator page is renamed.
REDIRECTS = {
    'creator/mark-tilbury-and-iman-gadzhi-covered-independently-by-both': '/creator/mark-tilbury/',
    'creator/chris-koerner-on-the-koerner-office-podcast': '/creator/chris-koerner/',
    'creator/chris-koerner-on-the-koerner-office-podcast-guest-eli': '/creator/chris-koerner/',
}


def redirect_page(target):
    t = esc(target)
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="UTF-8">\n'
            f'<title>Moved — Side Hustle Intel</title>\n<meta name="robots" content="noindex">\n'
            f'<link rel="canonical" href="{SITE}{t}">\n'
            f'<meta http-equiv="refresh" content="0; url={t}">\n'
            f'<script>location.replace({json.dumps(target)});</script>\n'
            f'</head><body><p>This page has moved: <a href="{t}">continue</a>.</p></body></html>\n')


def not_found_page(site, ctx):
    """Shown for any address that doesn't exist (gigs removed from the database, old links)."""
    main = f"""<main class="idea-page list-page">
  <div class="list-head"><h1>That page isn&rsquo;t here anymore</h1></div>
  <p class="list-intro">The gig or page you were looking for has been removed or moved. Gigs leave the database when the work turns out not to be doable from home.</p>
  <p class="list-intro">The database still has {rounded(site.total())} work-at-home gigs, each with our honest take.</p>
  <p class="fc-cta"><a class="btn" href="/" data-cta="404-browse">Browse the database &rarr;</a></p>
  <p class="list-intro">Or <a href="/" data-cta="404-browse">browse all the gigs</a> to find ones that fit you.</p>
</main>"""
    return shell(ctx, site, title="Page Not Found", desc="This page has moved or been removed. Browse the Side Hustle Intel database of work-at-home gigs.",
                 canonical=SITE + '/', og_type='website', schema=[], main=main).replace(
                 '<link rel="canonical"', '<meta name="robots" content="noindex">\n<link rel="canonical"', 1)


def write(path, text):
    full = os.path.join(ROOT, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, 'w') as f:
        f.write(text)


def build_all(site):
    for d in ('ideas', 'category', 'creator'):
        shutil.rmtree(os.path.join(ROOT, d), ignore_errors=True)
    ctx = Ctx(preview=False)
    for idea in site.pages:
        write(f"ideas/{idea['id']}/index.html", idea_page(idea, site, ctx))
    for cat in CATEGORY_ORDER:
        write(f"category/{slugify(cat)}/index.html", category_page(cat, site, ctx))
    slugs = {}
    for name in site.creators:
        s = slugify(name)
        if s in slugs:
            raise SystemExit(f'Two creators share the address /creator/{s}/: {slugs[s]!r} and {name!r}')
        slugs[s] = name
        write(f"creator/{s}/index.html", creator_page(name, site, ctx))
    for old, new in REDIRECTS.items():
        if not os.path.exists(os.path.join(ROOT, old)):
            write(f"{old}/index.html", redirect_page(new))
    write('404.html', not_found_page(site, ctx))
    sm, n_urls = sitemap(site)
    write('sitemap.xml', sm)
    write('robots.txt', ROBOTS)
    write('idea-page.css', PAGE_CSS.lstrip())
    write('page-index.json', json.dumps({"ideas": sorted(site.page_ids), "creators": sorted(slugify(c) for c in site.creators)}, separators=(',', ':')) + '\n')
    print(f"Built {len(site.pages)} idea pages, {len(CATEGORY_ORDER)} category pages, "
          f"{len(site.creators)} creator pages; sitemap lists {n_urls} addresses.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--preview-idea', nargs=2, metavar=('ID', 'OUT'))
    ap.add_argument('--preview-category', nargs=2, metavar=('NAME', 'OUT'))
    ap.add_argument('--preview-creator', nargs=2, metavar=('NAME', 'OUT'))
    a = ap.parse_args()
    ideas = json.load(open(os.path.join(ROOT, 'ideas.json')))
    # Clean creator names first (tools/creator_names.py), so a gig added with an old-style
    # name ("X (guest: Y)", "Name | tagline", ALL CAPS, Koerner variants) is fixed for good.
    if not (a.preview_idea or a.preview_category or a.preview_creator):
        import sys
        sys.path.insert(0, os.path.join(ROOT, 'tools'))
        from creator_names import clean_ideas
        from cost_levels import set_levels
        renamed = clean_ideas(ideas)
        # Every gig gets a cost_level (tools/cost_levels.py); the low-cost filter follows it.
        leveled = set_levels(ideas)
        if renamed or leveled:
            with open(os.path.join(ROOT, 'ideas.json'), 'w', encoding='utf-8') as f:
                f.write(json.dumps(ideas, indent=2, ensure_ascii=True) + '\n')
        if renamed:
            print('Creator names cleaned:', '; '.join(f'{k} -> {v}' for k, v in renamed.items()))
        if leveled:
            print('Cost levels set/updated:', leveled)
    release = json.load(open(os.path.join(ROOT, 'pages-release.json')))
    site = Site(ideas, release)
    ctx = Ctx(preview=True)
    if a.preview_idea:
        idea = next(x for x in ideas if x['id'] == a.preview_idea[0])
        open(a.preview_idea[1], 'w').write(idea_page(idea, site, ctx))
    elif a.preview_category:
        open(a.preview_category[1], 'w').write(category_page(a.preview_category[0], site, ctx))
    elif a.preview_creator:
        open(a.preview_creator[1], 'w').write(creator_page(a.preview_creator[0], site, ctx))
    else:
        build_all(site)


if __name__ == '__main__':
    main()
