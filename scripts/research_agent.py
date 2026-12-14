#!/usr/bin/env python3
import json, re, hashlib, urllib.request, urllib.parse, html as htmlmod, time
from pathlib import Path
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from xml.etree import ElementTree

from lead_records import (
    CURATED, RESEARCH, canonical_url as url_key, curated_records, merge_project_records,
    same_project, title_terms,
)

ROOT=Path(__file__).resolve().parents[1]
DATA=ROOT/'data'
OPPS=DATA/'opportunities.json'
SOURCES=DATA/'sources.json'
DISCOVERED=DATA/'discovered-sources.json'
META=DATA/'research-agent-meta.json'
GRAPH=DATA/'project-graph.json'
HIST=DATA/'historical-intelligence.json'
CFG=DATA/'scout-config.json'
UA='MuseumRadarResearchAgent/0.6 (+GitHub Actions)'
MAX_BYTES=350000

def utcnow(): return datetime.now(timezone.utc)
def now(): return utcnow().isoformat(timespec='seconds')
def fp(*xs): return hashlib.sha1('|'.join(str(x or '').lower().strip() for x in xs).encode()).hexdigest()[:18]
def load_json(path, default):
    try: return json.loads(path.read_text(encoding='utf8'))
    except Exception: return default
def hostname(url):
    try: return (urllib.parse.urlparse(url).hostname or '').lower().replace('www.','')
    except Exception: return ''
def canonical_url(url):
    try:
        p=urllib.parse.urlparse(url)
        q=[(k,v) for k,v in urllib.parse.parse_qsl(p.query,keep_blank_values=True)
           if not k.lower().startswith('utm_') and k.lower() not in {'fbclid','gclid'}]
        return urllib.parse.urlunparse((p.scheme,p.netloc,p.path,p.params,urllib.parse.urlencode(q),''))
    except Exception: return url
def clean_html(s):
    s=htmlmod.unescape(str(s or ''))
    s=re.sub(r'(?is)<(script|style).*?>.*?</\\1>',' ',s)
    s=re.sub(r'<[^>]+>',' ',s)
    return re.sub(r'\s+',' ',s).strip()
def request(url, accept='application/json', timeout=18):
    req=urllib.request.Request(url,headers={'User-Agent':UA,'Accept':accept})
    with urllib.request.urlopen(req,timeout=timeout) as r:
        return r.read(MAX_BYTES)
def get_json(url, timeout=18):
    return json.loads(request(url,'application/json',timeout).decode('utf-8','replace'))
def get_text(url, timeout=15):
    return request(url,'text/html, application/xhtml+xml, */*',timeout).decode('utf-8','replace')

history=load_json(HIST,{})
known_sources=load_json(SOURCES,[])
old_candidates=load_json(DISCOVERED,[])
learned=[x.lower() for x in history.get('learned_terms',[])]
negative=[x.lower() for x in history.get('negative_terms',[])]
buyer_history={x.get('buyer','').strip().lower():x for x in history.get('top_buyers',[]) if x.get('buyer')}

MUSEUM_TERMS=['museum','gallery','science centre','science center','visitor centre','visitor center','heritage centre','heritage center','aquarium','zoo','historic site']
FIT_TERMS=['interactive','interactives','immersive','multimedia','audiovisual','audio visual','projection','projection mapping','digital exhibition','digital interactive','media production','media design','visitor guide','museum app','augmented reality','virtual reality','software development','hands-on','exhibit design','exhibition design','interpretive exhibit','visitor experience','exhibition build','scenography','museographic','interpretation']
SIGNALS={
 'funding':['funding approved','funding secured','grant awarded','grant for','capital funding','heritage fund','lottery funding','investment approved','funded by','million investment'],
 'design':['architect appointed','design team appointed','exhibition designer appointed','masterplan','master plan','concept design','design development','designer appointed','design competition'],
 'project':['new gallery','new museum','museum expansion','museum renovation','museum redevelopment','permanent exhibition','new exhibition','visitor centre','visitor center','science centre','science center','redevelopment','renovation'],
 'procurement':['market engagement','market consultation','prior information notice','supplier engagement','procurement planned','procurement pipeline','tender expected','request for information','pre-market'],
 'delivery':['construction starts','work begins','fit-out','fit out','installation phase','fabrication'],
 'opening':['opening in','opens in','reopening in','completion in','scheduled to open','complete by']
}
NOISE=['now open','opens today','on display','est désormais ouverte','les visiteurs ont désormais accès','ont accès à une toute nouvelle exposition','ouvre ses portes aujourd’hui','har åbnet','har öppnat','er åpnet','jetzt geöffnet','tickets on sale','review:','what to see','things to do','best museums','museum deploys technology','museums deploy technology']
PRIMARY_DOMAINS = {hostname(source['url']) for source in
                   load_json(CFG, {}).get('research', {}).get('announcement_pages', [])}
MUSEUM_TERMS += [
    'museet', 'museene', 'kultursenter', 'vitensenter', 'museumssenter', 'besøkssenter',
    'besökscentrum', 'oplevelsescenter', 'besøgscenter', 'bezoekerscentrum', 'kulturmuseum',
    'museum voor', 'musée', 'centre d’interprétation',
]
FIT_TERMS += [
    'digital formidling', 'digital tolkning', 'interaktiv', 'flersanselig',
    'udstillingsdesign', 'utstillingsdesign', 'utstillingskonsept', 'multimedial',
    'digitale vermittlung', 'digitale beleving',
    'médiation numérique', 'multisensorisch', 'tentoonstellingsontwerp',
]
SIGNALS['funding'] += ['bevilgning', 'tildelt støtte', 'gir støtte', 'får støtte', 'millioner', 'kroner til', 'får midler',
                       'finansiering', 'bevilling', 'för finansiering', 'finansiering beviljad',
                       'förderung', 'financement', 'subvention', 'financiering']
SIGNALS['design'] += ['forprosjekt', 'utstillingsdesign', 'arkitektkonkurranse',
                      'udstillingsdesign', 'förstudie', 'gestaltungswettbewerb', 'scénographie']
SIGNALS['project'] += ['ny utstilling', 'ny hovedutstilling', 'ny basisutstilling',
                       'hovedutstillingen', 'stedsutviklingsprosjekt', 'ny permanent utstilling',
                       'ny udstilling', 'nyt museum', 'ny basutställning', 'ny utställning', 'dauerausstellung',
                       'nieuwe tentoonstelling', 'nouvelle exposition permanente']
SIGNALS['procurement'] += ['markedsdialog', 'markedsundersøkelse', 'markedsdialogmøde',
                           'marktconsultatie', 'markterkundung', 'consultation préalable']
SIGNALS['delivery'] += ['byggestart', 'byggstart', 'byggestartet', 'baubeginn', 'début des travaux']

def words(text):
    return title_terms(text or '')

def sim(a,b):
    aa,bb=words(a),words(b)
    return len(aa&bb)/max(1,len(aa|bb))
def normalize_org(s):
    s=re.sub(r'[^a-z0-9 ]+',' ',(s or '').lower())
    return re.sub(r'\s+',' ',s).strip()
def source_quality(url):
    d=hostname(url)
    if not d: return 35
    if d in PRIMARY_DOMAINS: return 90
    if d.endswith('.gov') or '.gov.' in d or d.endswith('.gov.uk') or d.endswith('.europa.eu'): return 96
    if any(x in d for x in ['procure','tender','etender','ted.europa','boamp','simap','doffin','gebiz','udbud','evergabe']): return 93
    if any(x in d for x in ['museum','gallery','heritage','sciencecentre','sciencecenter','nationalpark']): return 86
    if any(x in d for x in ['reuters','bbc.','theguardian.','museumsassociation.','blooloop.','architectsjournal.']): return 78
    return 58
def org_from_title(title,url):
    patterns=[
      r"((?:[A-Z][A-Za-z0-9&'’.-]+\s+){0,7}(?:Museum|Museums|Gallery|Galleries|Science Centre|Science Center|Visitor Centre|Visitor Center|Aquarium|Zoo))",
      r"((?:Royal|National|Imperial|Natural History|Science)\s+(?:[A-Z][A-Za-z&'’.-]+\s+){0,4}(?:Museum|Gallery|Centre|Center))"
    ]
    for p in patterns:
        m=re.search(p,title or '')
        if m and 4<len(m.group(1))<130: return m.group(1).strip()
    if ':' in (title or ''):
        p=title.split(':',1)[0].strip()
        if 4<len(p)<110: return p
    return hostname(url) or 'Unknown organisation'
def detect(text):
    low=(text or '').lower()
    tags=[tag for tag,terms in SIGNALS.items() if any(t in low for t in terms)]
    fits=sorted({t for t in FIT_TERMS if t in low})
    years=sorted({int(x) for x in re.findall(r'\b(202[6-9]|203[0-5])\b',low)})
    money=re.findall(r'(?:€|£|\\$)\s?\d[\d,.]*(?:\s?(?:m|million|bn|billion))?',text or '',re.I)[:3]
    return tags,fits,years,money
def score_item(title,desc,org=''):
    text=(title+' '+desc+' '+org).lower()
    if any(n in text for n in NOISE): return 0,[],[]
    museum=any(x in text for x in MUSEUM_TERMS) or org.lower().strip() in buyer_history
    if not museum: return 0,[],[]
    tags,fits,_,_=detect(text)
    # Generic technology/editorial stories are not leads.
    if not tags and org.lower().strip() not in buyer_history: return 0,tags,fits
    score=22 + min(25,len(fits)*7)
    for tag in tags:
        score += {'funding':15,'design':16,'project':12,'procurement':25,'delivery':8,'opening':7}.get(tag,0)
    score += min(10,2*sum(t in text for t in learned[:100]))
    score -= min(30,6*sum(t in text for t in negative))
    bh=buyer_history.get(org.lower().strip())
    if bh: score += min(12,2*bh.get('high',0)+bh.get('adjacent',0))
    return max(0,min(96,score)),tags,fits

import threading

_gdelt_lock = threading.Lock()
_next_gdelt = 0.0

def paced_gdelt(url, timeout):
    global _next_gdelt
    with _gdelt_lock:
        delay = _next_gdelt - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        _next_gdelt = time.monotonic() + 6
        return get_json(url, timeout)

def project_news(query, limit):
    try:
        return gdelt_search(query, limit)
    except (OSError, ValueError) as error:
        print(f'::warning::GDELT unavailable ({error}), using Bing News')
        terms = query.replace('sourcecountry:norway', 'Norway')
        return bing_news_search(terms, 'en-GB', '')

def gdelt_search(query, limit=60):
    import urllib.error
    params={'query':query,'mode':'artlist','format':'json','maxrecords':min(limit,250),'timespan':'6months','sort':'datedesc'}
    url='https://api.gdeltproject.org/api/v2/doc/doc?'+urllib.parse.urlencode(params)
    try:
        raw = paced_gdelt(url, 10)
    except (TimeoutError, ConnectionError, urllib.error.URLError) as exc:
        if getattr(exc, 'code', None) not in (None, 429, 500, 502, 503, 504):
            raise
        time.sleep(10)
        raw = paced_gdelt(url, 14)
    out=[]
    for x in raw.get('articles',[])[:limit]:
        u=canonical_url(x.get('url',''))
        if u and x.get('title'):
            out.append({'title':clean_html(x.get('title')),'description':'','url':u,'date':x.get('seendate',''),'engine':'GDELT'})
    return out

def bing_html_search(query, limit=12):
    url='https://www.bing.com/search?'+urllib.parse.urlencode({'q':query,'count':limit})
    raw=get_text(url,7)
    out=[]
    for block in re.findall("<li[^>]+class=[\"'][^\"']*b_algo[^\"']*[\"'][^>]*>.*?</li>",raw,re.I|re.S):
        m=re.search(r"<h2[^>]*>\s*<a[^>]+href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>",block,re.I|re.S)
        if not m: continue
        u=canonical_url(htmlmod.unescape(m.group(1)))
        sm=re.search(r'<p[^>]*>(.*?)</p>',block,re.I|re.S)
        out.append({'title':clean_html(m.group(2)),'description':clean_html(sm.group(1)) if sm else '','url':u,'date':'','engine':'Bing'})
        if len(out)>=limit: break
    return out

class AnnouncementLinks(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.href = None
        self.label = []

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.href = dict(attrs).get('href')
            self.label = []

    def handle_data(self, data):
        if self.href:
            self.label.append(data)

    def handle_endtag(self, tag):
        if tag == 'a' and self.href:
            self.links.append((self.href, ' '.join(' '.join(self.label).split())))
            self.href = None


def announcement_search(source):
    archive = source['url']
    parser = AnnouncementLinks()
    parser.feed(get_text(archive, 6))
    rows = []
    for href, title in parser.links:
        url = canonical_url(urllib.parse.urljoin(archive, href))
        if (hostname(url) == hostname(archive) and url_key(url) != url_key(archive)
                and re.search(source['article_path'], urllib.parse.urlsplit(url).path)):
            if len(title.split()) >= 2:
                rows.append({'url': url, 'title': title, 'description': '', 'engine': source['name'],
                             'organization': source.get('organization'), 'country': source['country'],
                             'primary': True})
    return rows[:65]


def bing_news_search(query, market, country):
    params = urllib.parse.urlencode({'q': query, 'mkt': market, 'format': 'rss'})
    for attempt in range(2):
        try:
            xml = get_text('https://www.bing.com/news/search?' + params, 9)
            root = ElementTree.fromstring(xml)
            if root.find('channel') is None:
                raise ValueError('Missing RSS channel')
            break
        except (ElementTree.ParseError, OSError, ValueError):
            if attempt:
                raise
            time.sleep(3)
            alternate = 'en-GB' if market != 'en-GB' else 'en-US'
            print(f'::warning::Retrying {market} news via {alternate} with original search terms')
            params = urllib.parse.urlencode({'q': query, 'mkt': alternate, 'format': 'rss'})
    rows = []
    for item in root.findall('.//item')[:24]:
        link = item.findtext('link') or ''
        if hostname(link) == 'bing.com':
            link = urllib.parse.parse_qs(urllib.parse.urlsplit(link).query).get('url', [''])[0]
        if url_key(link):
            rows.append({'title': clean_html(item.findtext('title')),
                         'description': clean_html(item.findtext('description')),
                         'url': canonical_url(link), 'date': item.findtext('pubDate') or '',
                         'engine': 'Bing News',
                         'country': country if hostname(link).endswith('.' + market[-2:].lower()) else ''})
    return rows


def publication_date(value):
    value = value.strip()
    if not value:
        return None
    try:
        if re.fullmatch(r'\d{8}T\d{6}Z', value):
            return datetime.strptime(value, '%Y%m%dT%H%M%SZ').date()
        if re.match(r'^\d{4}-\d{2}-\d{2}', value):
            return datetime.fromisoformat(value[:10]).date()
        return parsedate_to_datetime(value).date()
    except (ValueError, TypeError):
        return None


def is_recent(row, today):
    date = publication_date(row.get('date', ''))
    return date is None or today - timedelta(days=550) <= date <= today + timedelta(days=1)


def enrich(row):
    if not urllib.parse.urlsplit(row['url']).path.lower().endswith('.pdf'):
        try:
            raw = get_text(row['url'], 5)
            body = re.search(r'<(main|article)[\s>].*?</\1\s*>', raw, re.I | re.S)
            excerpt = clean_html(body.group(0) if body else raw)[:6500]
            published = re.search(
                r'''(?:"datePublished"\s*:\s*["']|article:published_time["']\s+content=["'])(\d{4}-\d{2}-\d{2})''',
                raw, re.I,
            )
            row = {**row, 'description': ' '.join(filter(None, (row.get('description'), excerpt))),
                   'date': published.group(1) if published else row.get('date', '')}
        except Exception:
            pass
    return row


def dismissed_project(record, dismissed):
    return record.get('source_key', RESEARCH) == RESEARCH and url_key(record.get('source_url')) in dismissed


def discover(config):
    dismissed = {url_key(url) for url in config.get('dismissed_sources', {})}
    jobs = [(s['name'], announcement_search, (s,)) for s in config.get('announcement_pages', [])]
    jobs += [(s['name'], bing_news_search, (s['query'], s['market'], s['country']))
             for s in config.get('news_searches', [])]
    jobs += [('GDELT ' + query, project_news, (query, 35)) for query in config.get('gdelt_queries', [])]
    candidates = {}
    today = utcnow().date()
    errors = []
    successes = 0
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [(label, pool.submit(fn, *args)) for label, fn, args in jobs]
        for label, future in futures:
            try:
                rows = future.result()
                successes += 1
            except Exception as error:
                errors.append(f'{label}: {error}')
                continue
            for row in rows:
                key = url_key(row['url'])
                if key and key not in dismissed and is_recent(row, today):
                    previous = candidates.get(key)
                    if previous is None or (not previous.get('description') and row.get('description')):
                        candidates[key] = {**(previous or {}), **row}
                        if previous and previous.get('primary'):
                            candidates[key].update(primary=True, organization=previous.get('organization'),
                                                   country=previous['country'])
        prepared = []
        for row in candidates.values():
            org = row.get('organization') or org_from_title(row['title'], row['url'])
            score, tags, fits = score_item(row['title'], row.get('description', ''), org)
            if score >= 38 or row.get('primary'):
                prepared.append({**row, 'organization': org, 'score': score, 'signals': tags,
                                 'fit_terms': fits, 'quality': source_quality(row['url'])})
        # Publisher headlines often omit the actual exhibition remit. Read a bounded
        # set of primary pages, giving project-bearing titles priority.
        ranked = sorted(prepared, key=lambda row: (row['score'] + (15 if row.get('primary') else 0),
                        row['quality']), reverse=True)
        fresh = list(pool.map(enrich, ranked[:20])) + ranked[20:]
    signals = []
    for row in fresh:
        if not is_recent(row, today):
            continue
        score, tags, fits = score_item(row['title'], row.get('description', ''), row['organization'])
        if score >= 40 and tags:
            signals.append({**row, 'score': score, 'signals': tags, 'fit_terms': fits})
    return signals, successes, errors


def cluster_signals(raw):
    clusters = []
    for row in sorted(raw, key=lambda item: item['score'], reverse=True):
        org = normalize_org(row['organization'])
        best = None
        strength = 0
        for cluster in clusters:
            same_org = org and org == cluster['orgn'] and '.' not in org
            similarity = sim(row['title'], cluster['seed'])
            if similarity >= .52 or (same_org and similarity >= .25):
                rank = similarity + (.25 if same_org else 0)
                if rank > strength:
                    best, strength = cluster, rank
        if best:
            best['items'].append(row)
        else:
            clusters.append({'orgn': org, 'organization': row['organization'],
                             'seed': row['title'], 'items': [row]})
    return clusters


def predict(tags,fits,domains,quality,years):
    t=set(tags)
    if 'procurement' in t:
        stage,window,base,why='Expected','0–4 months',82,'Pre-procurement language is already visible; formal procurement may be close.'
    elif {'funding','design'}<=t:
        stage,window,base,why='Expected','2–9 months',78,'Funding and active design work are both visible, a strong precursor to specialist exhibition/media packages.'
    elif 'design' in t and 'project' in t:
        stage,window,base,why='Lead','2–10 months',72,'A defined project and active design phase suggest specialist packages are beginning to form.'
    elif 'funding' in t and 'project' in t:
        stage,window,base,why='Lead','3–12 months',69,'A funded museum project is moving beyond aspiration; specialist procurement often follows.'
    elif 'design' in t:
        stage,window,base,why='Lead','3–12 months',66,'Design-team/masterplan activity commonly precedes exhibition, AV and interactive procurement.'
    elif 'funding' in t:
        stage,window,base,why='Lead','4–15 months',63,'Confirmed funding is an upstream indicator for later exhibition and technical packages.'
    elif 'project' in t and fits:
        stage,window,base,why='Pitch','3–15 months',59,'A real museum project plus relevant experience/media language makes this worth early qualification.'
    else:
        stage,window,base,why='Signal','6–18 months',52,'A project signal exists, but stronger procurement breadcrumbs are still needed.'
    conf=base+min(12,max(0,domains-1)*5)+max(-3,min(8,round((quality-60)/5)))
    if len(fits)>=2: conf+=4
    if years and min(years)<=utcnow().year+1: conf+=4
    return stage,window,max(40,min(94,conf)),why

def build_projects(raw):
    projects=[]
    for c in cluster_signals(raw):
        items=sorted(c['items'],key=lambda x:(x['score'],x['quality']),reverse=True)
        text=' '.join(x['title']+' '+x.get('description','') for x in items)
        tags,fits,years,money=detect(text)
        domains=sorted({hostname(x['url']) for x in items if x.get('url')})
        quality=round(sum(x['quality'] for x in items)/len(items))
        # A standalone funding/architecture story is a signal only until there is
        # actual exhibition or visitor-experience evidence.
        if not fits or not ({'project', 'design', 'procurement'} & set(tags)):
            continue
        stage,window,confidence,why=predict(tags,fits,len(domains),quality,years)
        top=items[0]
        opportunity_score=min(97,round(max(x['score'] for x in items)*.68+confidence*.32+min(6,max(0,len(domains)-1)*2)))
        risks=[]
        if len(domains)<2: risks.append('single-source signal')
        if not any(source_quality('https://'+d)>=84 for d in domains): risks.append('no first-party/official source yet')
        if not fits: risks.append('interactive/AV scope not explicit yet')
        nexts=[]
        if 'funding' not in tags: nexts.append('funding / capital approval')
        if 'design' not in tags: nexts.append('architect or exhibition-designer appointment')
        if 'procurement' not in tags: nexts.append('market engagement / procurement notice')
        project_id='project-'+fp(c['orgn'],*sorted(words(c['seed']))[:8])
        evidence=[{
          'date':x.get('date','')[:16],'kind':'Project signal','title':x['title'][:220],
          'detail':x.get('description','')[:500] or why,'source_url':x['url'],
          'source_label':hostname(x['url']) or x.get('engine','Web'),'strength':min(95,round((x['quality']+confidence)/2))
        } for x in items[:8]]
        projects.append({
          'id':'agent-'+project_id,'project_id':project_id,'title':top['title'][:240],'organization':c['organization'],
          'country':top.get('country',''),'city':'','stage':stage,'score':opportunity_score,'confidence':confidence,'currency':'EUR',
          'deadline':None,'procurement_window':window,'summary':top.get('description','')[:900] or f'Potential museum project detected from {len(domains)} source domain(s).',
          'fit_rationale':'Upstream project intelligence matches patterns that historically precede museum exhibition, interactive, AV or interpretation procurement.',
          'pitch_angle':'Qualify early: map project owner, funding, design team and likely specialist packages before formal procurement.',
          'next_action':'Verify the strongest first-party source and '+('watch for '+', '.join(nexts[:2]) if nexts else 'confirm specialist package scope')+'.',
          'sample':False,'verified':False,'source_key':'research_agent','external_id':project_id,
          'source_url':top['url'],'source_label':hostname(top['url']) or 'Web source',
          'documents':[{'title':x['title'][:160],'url':x['url'],'kind':'Source article'} for x in items[:5]],
          'updated_at':now(),
          'prediction':{'window':window,'reason':why,'signals':sorted(set(tags)),'fit_terms':fits[:12],
            'source_count':len(evidence),'source_domains':domains,'source_diversity':len(domains),'source_quality':quality,
            'expected_next_signals':nexts[:3],'risk_flags':risks,'opening_years':years[:3],'investment_signals':money},
          'evidence':evidence
        })

    projects=sorted(projects,key=lambda x:(x['confidence'],x['score'],x['prediction']['source_diversity']),reverse=True)[:60]
    return projects

def discover_source_candidates(errors):
    # Lightweight autonomous source discovery once per UTC day around midnight.
    known_domains={hostname(x.get('url','')) for x in known_sources if x.get('url')}
    cand={hostname(x.get('url','')):x for x in old_candidates if x.get('url')}
    if utcnow().hour<3 or not cand:
        source_queries=['museum exhibition procurement portal','museum interactive tender platform','science centre procurement tender','heritage exhibition tender portal']
        for q in source_queries:
            try:
                rows=bing_html_search(q,10)
            except Exception as e:
                errors.append(f'Source discovery {q}: {e}'); continue
            for r in rows:
                d=hostname(r['url'])
                text=(r['title']+' '+r.get('description','')).lower()
                if not d or d in known_domains or d=='museuminsider.co.uk': continue
                if not any(x in text for x in ['tender','procurement','rfp','contract','supplier','bid']): continue
                if not any(x in text for x in ['museum','gallery','exhibition','heritage','science centre','visitor centre']): continue
                c=cand.get(d) or {'name':d,'region':'Unknown','type':'Discovered source candidate','status':'Needs verification',
                  'url':'https://'+d,'notes':'Autonomously discovered while searching for museum/exhibition procurement sources.',
                  'confidence':40,'examples':[]}
                urls={e.get('url') for e in c.get('examples',[])}
                if r['url'] not in urls:
                    c['examples']=(c.get('examples',[])+[{'title':r['title'][:180],'url':r['url']}])[-5:]
                    c['confidence']=min(88,int(c.get('confidence',40))+8)
                cand[d]=c

    candidates=sorted(cand.values(),key=lambda x:(x.get('confidence',0),len(x.get('examples',[]))),reverse=True)[:40]
    DISCOVERED.write_text(json.dumps(candidates,ensure_ascii=False,indent=2),encoding='utf8')
    return candidates

def write_json(path, value):
    pending = path.with_suffix('.tmp')
    pending.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    pending.replace(path)


def main():
    started = time.monotonic()
    config = load_json(CFG, {}).get('research', {})
    raw, queries_ok, errors = discover(config)
    queries_failed = len(errors)
    projects = build_projects(raw)
    existing = json.loads(OPPS.read_text(encoding='utf8'))
    curated = curated_records(DATA)
    dismissed = {url_key(url) for url in config.get('dismissed_sources', {})}
    eligible = [o for o in existing if not dismissed_project(o, dismissed)]
    merged = merge_project_records(eligible, projects, curated)
    merged.sort(key=lambda o: (o.get('score', 0), o.get('updated_at') or ''), reverse=True)
    if merged != existing:
        write_json(OPPS, merged)
        scout_meta = load_json(DATA / 'meta.json', {})
        scout_meta['total_opportunities'] = len(merged)
        write_json(DATA / 'meta.json', scout_meta)
    persisted = [o for o in merged if o.get('source_key') in {RESEARCH, CURATED}]

    # Preserve the older graph-only projects as well as the opportunity store.
    previous_graph = load_json(GRAPH, {}).get('projects', [])
    graph = persisted + [
        p for p in previous_graph
        if not dismissed_project(p, dismissed) and not any(same_project(o, p) for o in persisted)
    ]
    high = sum(o.get('confidence', 0) >= 75 and o.get('score', 0) >= 75 for o in graph)
    write_json(GRAPH, {'generated_at': now(), 'project_count': len(graph),
                       'high_conviction': high, 'projects': graph})
    candidates = discover_source_candidates(errors)
    status = ('failed' if not queries_ok else
              'degraded' if queries_failed or not raw else 'healthy')
    new_ids = {o['id'] for o in persisted} - {o.get('id') for o in existing}
    report = {
        'status': status, 'mode': 'GitHub Actions Research Agent', 'last_run': now(),
        'duration_seconds': round(time.monotonic() - started, 1),
        'queries_ok': queries_ok, 'queries_failed': queries_failed, 'raw_signals': len(raw),
        'project_clusters': len(graph), 'predicted_leads_added': len(new_ids),
        'high_conviction': high, 'candidate_sources_found': len(candidates), 'errors': errors[:20],
    }
    write_json(META, report)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
