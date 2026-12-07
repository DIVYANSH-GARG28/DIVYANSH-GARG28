#!/usr/bin/env python3
"""One renderer. No JS, no external SVG assets, no secrets written to disk.

    pip install fonttools pillow
    GITHUB_TOKEN=... python profile/render.py
    STATIC=1 python profile/render.py --output profile/cards-static
    python profile/render.py --sample --date 2026-12-01
"""
from __future__ import annotations
import argparse, base64, calendar, copy, datetime as dt, hashlib, html, io
import json, math, os, random, re, sys, urllib.error, urllib.request
from pathlib import Path
from html.parser import HTMLParser
from xml.etree import ElementTree as ET
from PIL import Image, ImageDraw
from fontTools.ttLib import TTFont
from fontTools import subset

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CFG = json.loads((HERE / 'config.json').read_text(encoding='utf-8'))
PROJECTS = [project for project in CFG['projects'] if not project.get('hidden')]
ICONS = json.loads((HERE / 'icons.json').read_text(encoding='utf-8'))
BG, BORDER, TEXT, MUTED = '#0F1012', '#26292E', '#F3EEE6', '#A29C94'
ORANGE, BUTTER, SAGE, BLUSH = '#FF8A3D', '#FFD45C', '#8FD694', '#FF9EB1'
ACCENTS = [ORANGE, BUTTER, SAGE, BLUSH]
HEAT = ['#1C1E22', '#2E4429', '#4C7A38', SAGE, BUTTER, ORANGE]
FONT_PATHS = {str(w): HERE / 'fonts' / f'bricolage-grotesque-{w}.woff' for w in [500,700,800]}
FONT_PATHS['mono'] = HERE / 'fonts' / 'fragment-mono-400.woff'
FONTS = {k: TTFont(v, recalcTimestamp=False) for k,v in FONT_PATHS.items()}
METRICS = {k:(v.getBestCmap(),v['hmtx'].metrics,v['head'].unitsPerEm) for k,v in FONTS.items()}
FONT_CACHE = {}
E = lambda x: html.escape(str(x), quote=True)
def num(v): return f'{v:,}' if isinstance(v,int) else str(v)
def width(text, size=20, font='500'):
    cmap,mtx,upm=METRICS[str(font)]
    return sum(mtx.get(cmap.get(ord(c),'.notdef'),(upm*.6,0))[0] for c in str(text))*size/upm
def lines(text, limit, size=20, font='500', maximum=10):
    out=[]; row=''
    for word in text.split():
        test=f'{row} {word}'.strip()
        if width(test,size,font)>limit and row: out.append(row); row=word
        else: row=test
    if row: out.append(row)
    if len(out)>maximum:
        out=out[:maximum]; row=out[-1]
        while width(row+'…',size,font)>limit: row=row[:-1]
        out[-1]=row+'…'
    return out
def request(url, payload=None, token=None):
    headers={'User-Agent':'DivyanshProfileCards/1.0','Accept':'application/json'}
    if token: headers['Authorization']='Bearer '+token
    if payload: headers['Content-Type']='application/json'
    req=urllib.request.Request(url,data=json.dumps(payload).encode() if payload else None,headers=headers)
    with urllib.request.urlopen(req, timeout=25) as response: return response.read()

def unavailable_data(today):
    return {'sample':True, 'reason':'No usable GitHub GraphQL response', 'days':[],
            'achievements':[], 'achievement_status':'Public achievement data unavailable',
            'date':today.isoformat()}

def github_data(today, force_sample=False):
    d=unavailable_data(today); token=os.getenv('GITHUB_TOKEN','')
    if force_sample or not token:
        d['reason']='Offline mode' if force_sample else 'GitHub token unavailable'
        return d
    query='''query($login:String!,$from:DateTime!,$to:DateTime!,$cursor:String){
      user(login:$login){ createdAt followers{totalCount} repositories(privacy:PUBLIC,ownerAffiliations:OWNER,first:100,after:$cursor){
        totalCount pageInfo{hasNextPage endCursor} nodes{isFork stargazerCount languages(first:100,orderBy:{field:SIZE,direction:DESC}){pageInfo{hasNextPage} edges{size node{name}}}}}
        pullRequests{totalCount} issues{totalCount} repositoriesContributedTo(contributionTypes:[COMMIT,ISSUE,PULL_REQUEST,REPOSITORY],includeUserRepositories:false){totalCount}
        contributionsCollection(from:$from,to:$to){totalCommitContributions contributionCalendar{totalContributions weeks{contributionDays{date weekday contributionCount}}}}
      }}'''
    variables={'login':CFG['username'],'from':(today-dt.timedelta(days=364)).isoformat()+'T00:00:00Z','to':today.isoformat()+'T23:59:59Z','cursor':None}
    repos=[]; first=None
    try:
        while True:
            body=json.loads(request('https://api.github.com/graphql',{'query':query,'variables':variables},token))
            if body.get('errors'): raise ValueError('GitHub GraphQL returned errors')
            u=body.get('data',{}).get('user')
            if not u: raise ValueError('GitHub user not found')
            if first is None: first=u
            connection=u['repositories']; repos.extend(connection['nodes'])
            if not connection['pageInfo']['hasNextPage']: break
            variables['cursor']=connection['pageInfo']['endCursor']
        c=first['contributionsCollection']; cal=c['contributionCalendar']; lang={}
        partial=False
        for repo in repos:
            if repo['isFork']: continue
            partial |= repo['languages']['pageInfo']['hasNextPage']
            for edge in repo['languages']['edges']:
                name=edge['node']['name']; lang[name]=lang.get(name,0)+edge['size']
        ordered=sorted(lang.items(),key=lambda t:(-t[1],t[0]))
        lang=dict(ordered[:5]); rest=sum(v for _,v in ordered[5:])
        if rest: lang['Other']=rest
        d.update(sample=False,reason='',commits=c['totalCommitContributions'],total=cal['totalContributions'],
          days=[x for w in cal['weeks'] for x in w['contributionDays'] if x['date']<=today.isoformat()],
          prs=first['pullRequests']['totalCount'],issues=first['issues']['totalCount'],
          followers=first['followers']['totalCount'],repos=first['repositories']['totalCount'],
          stars=sum(r['stargazerCount'] for r in repos if not r['isFork']),contributed=first['repositoriesContributedTo']['totalCount'],
          created=first['createdAt'][:10],languages=lang,language_partial=partial)
    except Exception as exc:
        print('GraphQL unavailable:',type(exc).__name__)
    return d

class AchievementParser(HTMLParser):
    def __init__(self): super().__init__(); self.found={}; self.current=None
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag=='a' and 'achievement=' in a.get('href',''):
            m=re.search(r'achievement=([a-z0-9-]+)',a['href'])
            if m: self.current=m.group(1); self.found.setdefault(self.current,1)
        if tag=='img' and 'achievement' in a.get('src',''):
            text=a.get('alt','')
            m=re.search(r'(?:achievement|badge)[-_/]([a-z-]+)',a.get('src',''))
            if self.current is None and text:
                key=re.sub('[^a-z0-9]+','-',text.lower()).strip('-')
                if key: self.current=key; self.found.setdefault(key,1)
    def handle_data(self,text):
        m=re.fullmatch(r'\s*[x×](\d+)\s*',text)
        if m and self.current: self.found[self.current]=int(m.group(1))
    def handle_endtag(self,tag):
        if tag=='a': self.current=None

def achievements(d,offline=False):
    if offline: return
    try:
        raw=request(f"https://github.com/{CFG['username']}?tab=achievements").decode('utf8')
        p=AchievementParser(); p.feed(raw)
        valid={'pull-shark','yolo','quickdraw','pair-extraordinaire','galaxy-brain','starstruck','arctic-code-vault-contributor','public-sponsor','mars-2020-contributor','heart-on-your-sleeve','open-sourcerer'}
        d['achievements']=[{'slug':k,'tier':v} for k,v in p.found.items() if k in valid]
        d['achievement_status']='public profile' if d['achievements'] else 'No public badges detected; hidden or unavailable'
    except Exception: d['achievement_status']='Public achievement page unavailable'

def avatar(offline=False):
    path=HERE/'avatar.jpg'
    if not offline:
        try:
            raw=request(f"https://avatars.githubusercontent.com/{CFG['username']}?s=400")
            im=Image.open(io.BytesIO(raw)).convert('RGB'); im.thumbnail((400,400))
            b=io.BytesIO(); im.save(b,format='JPEG',quality=90); path.write_bytes(b.getvalue())
        except Exception: pass
    if path.exists(): return Image.open(path).convert('RGB'),False
    im=Image.new('RGB',(400,400),'#26292E'); draw=ImageDraw.Draw(im)
    draw.ellipse((90,40,310,260),fill='#FF8A3D'); draw.ellipse((30,230,370,580),fill='#8FD694')
    return im,True

def font_css(used):
    result=[]
    for key,chars in sorted(used.items()):
        if not chars: continue
        cache_key=(key,''.join(sorted(chars)))
        if cache_key not in FONT_CACHE:
            font=TTFont(FONT_PATHS[key],recalcTimestamp=False)
            options=subset.Options(); options.recalc_timestamp=False; options.layout_features=[]
            sub=subset.Subsetter(options=options); sub.populate(text=cache_key[1]); sub.subset(font)
            font.flavor='woff'; b=io.BytesIO(); font.save(b)
            FONT_CACHE[cache_key]=base64.b64encode(b.getvalue()).decode()
        fam='Fragment' if key=='mono' else 'Bricolage'; weight='400' if key=='mono' else key
        result.append(f"@font-face{{font-family:{fam};font-style:normal;font-weight:{weight};src:url(data:font/woff;base64,{FONT_CACHE[cache_key]}) format('woff');}}")
    return ''.join(result)

class Canvas:
    def __init__(self,w,h,static=False,prefix='m'):
        self.w,self.h,self.static,self.prefix=w,h,static,prefix
        self.parts=[]; self.css=[]; self.defs=[]; self.used={k:set() for k in FONTS}; self.counter=0
    def add(self,s): self.parts.append(s)
    def uid(self,name): return self.prefix+'-'+name
    def definition(self,s): self.defs.append(s)
    def text(self,x,y,text,size=20,color=TEXT,font='500',anchor='start',extra=''):
        text=str(text); key=str(font); self.used[key].update(text)
        family='Fragment,monospace' if key=='mono' else 'Bricolage,sans-serif'
        weight='400' if key=='mono' else key
        length=width(text,size,key)
        self.add(f'<text x="{x:.2f}" y="{y:.2f}" fill="{color}" font-family="{family}" font-weight="{weight}" font-size="{size}" text-anchor="{anchor}" textLength="{length:.3f}" lengthAdjust="spacingAndGlyphs" {extra}>{E(text)}</text>')
    def para(self,x,y,text,maxwidth,size=20,color=MUTED,font='500',leading=29,maximum=10):
        for n,row in enumerate(lines(text,maxwidth,size,font,maximum)): self.text(x,y+n*leading,row,size,color,font)
    def rect(self,x,y,w,h,fill=BORDER,r=0,extra=''): self.add(f'<rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" rx="{r}" fill="{fill}" {extra}/>')
    def circle(self,x,y,r,fill,extra=''): self.add(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="{r:.2f}" fill="{fill}" {extra}/>')
    def path(self,d,fill='none',extra=''): self.add(f'<path d="{d}" fill="{fill}" {extra}/>')
    def line(self,x1,y1,x2,y2,color=BORDER,sw=1,extra=''): self.add(f'<path d="M{x1},{y1} L{x2},{y2}" fill="none" stroke="{color}" stroke-width="{sw}" {extra}/>')
    def group(self,extra=''): self.add('<g '+extra+'>')
    def end(self): self.add('</g>')
    def anim(self,attr,values,dur='6s',extra=''):
        if not self.static: self.add(f'<animate attributeName="{attr}" values="{values}" dur="{dur}" repeatCount="indefinite" {extra}/>')
    def transform_anim(self,kind,values,dur='6s',extra=''):
        if not self.static: self.add(f'<animateTransform attributeName="transform" type="{kind}" values="{values}" dur="{dur}" repeatCount="indefinite" {extra}/>')
    def icon(self,key,x,y,size=24,color=None,extra=''):
        item=ICONS.get(key)
        if not item:
            self.text(x,y+size*.75,key[:2].upper(),size*.65,color or TEXT,'700'); return
        color=color or '#'+item['hex']
        self.add(f'<g transform="translate({x:.2f} {y:.2f}) scale({size/24:.5f})" {extra}><path fill="{color}" d="{E(item["path"])}"/></g>')
    def title(self,n,title,subtitle):
        self.text(36,43,f'{n:02d} /',15,ORANGE,'mono'); self.text(106,46,title,30,TEXT,'700')
        self.text(36,77,subtitle,14,MUTED,'mono')
    def source(self,d,y=None):
        label='DATA UNAVAILABLE · '+d['reason'] if d['sample'] else 'GITHUB GRAPHQL · '+d['date']+' UTC'
        self.text(36,y or self.h-22,label,11,ORANGE if d['sample'] else MUTED,'mono')

CSS='''
text{font-kerning:none;font-variant-ligatures:none} .still{display:none}
@keyframes spin{to{transform:rotate(360deg)}}
@keyframes float{0%,100%{transform:translateY(0)}50%{transform:translateY(-6px)}}
@keyframes shine{0%,55%{transform:translateX(-600px);opacity:0}65%{opacity:.3}100%{transform:translateX(1400px);opacity:0}}
@keyframes pulse{0%,100%{opacity:.45}50%{opacity:1}}
@keyframes tile{0%,8%,100%{transform:translate(var(--dx),var(--dy)) rotate(var(--r));opacity:0}22%,40%{transform:translate(0,0) rotate(0);opacity:1}50%,76%{opacity:0;transform:translate(0,0)}90%{opacity:1;transform:translate(0,0)}}
@keyframes photo{0%,35%,90%,100%{opacity:0}48%,76%{opacity:1}}
@keyframes flip{0%,30%,70%,100%{transform:scaleX(1)}48%{transform:scaleX(.04)}50%{transform:scaleX(1)}}
@keyframes grow{0%,5%{transform:scaleY(0)}22%,85%{transform:scaleY(1)}100%{transform:scaleY(0)}}
@keyframes glow{0%,100%{opacity:.3}50%{opacity:1}}
@media(prefers-reduced-motion:reduce){.motion{display:none!important}.still{display:inline!important}*{animation:none!important}}
'''

def render_card(name,w,h,draw,d,out,static=False):
    canvases=[Canvas(w,h,True,'s')] if static else [Canvas(w,h,False,'m'),Canvas(w,h,True,'s')]
    for c in canvases:
        if d['sample'] and name in {'04-stats','05-languages','06-streak','07-contribution-tetris','08-activity','09-trophies'}:
            c.text(36,57,name[3:].replace('-',' ').title(),30,TEXT,'700')
            c.text(w/2,h/2,'GitHub data unavailable',24,MUTED,'500','middle')
            c.source(d)
        else:
            draw(c,d)
    used={k:set() for k in FONTS}
    for c in canvases:
        for k,v in c.used.items(): used[k].update(v)
    style=font_css(used)+CSS+''.join(''.join(c.css) for c in canvases)
    defs=''.join(''.join(c.defs) for c in canvases)
    body=''.join(f'<g class="{"still" if c.static and not static else "motion" if not c.static else "static"}">{"".join(c.parts)}</g>' for c in canvases)
    svg=f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-labelledby="title desc">
<title id="title">{E(name.replace('-',' ').title())} — {E(CFG['name'])}</title>
<desc id="desc">Self-contained profile card with a reduced-motion fallback.</desc>
<defs>{defs}</defs><style>{style}</style><rect x=".5" y=".5" width="{w-1}" height="{h-1}" rx="18" fill="{BG}" stroke="{BORDER}"/>{body}</svg>'''
    ET.fromstring(svg)
    path=out/(name+'.svg')
    if not path.exists() or path.read_text(encoding='utf8')!=svg: path.write_text(svg,encoding='utf8')
    return {'file':path.name,'width':w,'height':h,'bytes':len(svg.encode()),'fonts':{k:''.join(sorted(v)) for k,v in used.items() if v}}

def header(c,d):
    cx,cy=244,246; photo=d['_avatar']; b=io.BytesIO(); photo.resize((240,240)).save(b,format='JPEG',quality=88)
    uri='data:image/jpeg;base64,'+base64.b64encode(b.getvalue()).decode()
    clip=c.uid('avatar'); grad=c.uid('ring'); scan=c.uid('scan')
    c.definition(f'<clipPath id="{clip}"><circle cx="{cx}" cy="{cy}" r="115"/></clipPath><linearGradient id="{grad}"><stop stop-color="{ORANGE}"/><stop offset=".5" stop-color="{BUTTER}"/><stop offset="1" stop-color="{SAGE}"/></linearGradient><linearGradient id="{scan}" x2="0" y2="1"><stop stop-color="white" stop-opacity="0"/><stop offset=".5" stop-color="white" stop-opacity=".35"/><stop offset="1" stop-color="white" stop-opacity="0"/></linearGradient>')
    c.circle(cx,cy,185,'none',f'stroke="{BORDER}" stroke-dasharray="3 9"')
    week=[0]*52
    for i,day in enumerate(d['days'][-364:]): week[min(51,i//7)]+=day['contributionCount']
    mx=max(week) or 1
    for i,val in enumerate(week if not d['sample'] else []):
        a=2*math.pi*i/52-math.pi/2; r=140; r2=r+8+22*val/mx
        c.line(cx+r*math.cos(a),cy+r*math.sin(a),cx+r2*math.cos(a),cy+r2*math.sin(a),HEAT[min(5,int(val/mx*5))],5,'stroke-linecap="round"')
    c.group(f'style="transform-origin:{cx}px {cy}px;'+('animation:spin 16s linear infinite' if not c.static else '')+'"')
    c.circle(cx,cy,127,'none',f'stroke="url(#{grad})" stroke-width="5" stroke-dasharray="420 25 90 25 240"'); c.end()
    if not c.static:
        tiny=photo.resize((24,24)); rng=random.Random(450)
        c.group(f'clip-path="url(#{clip})"')
        c.add(f'<image x="{cx-115}" y="{cy-115}" width="230" height="230" href="{uri}" style="animation:photo 14s infinite"/>')
        for y in range(24):
            for x in range(24):
                if (x-11.5)**2+(y-11.5)**2>12**2: continue
                rgb=tiny.getpixel((x,y)); color='#%02x%02x%02x'%rgb
                c.rect(cx-115+x*230/24,cy-115+y*230/24,230/24+.3,230/24+.3,color,1,
                  f'style="--dx:{rng.randint(-200,200)}px;--dy:{rng.randint(-200,200)}px;--r:{rng.randint(-160,160)}deg;animation:tile 14s {rng.random()*.5:.2f}s infinite;transform-box:fill-box;transform-origin:center"')
        c.rect(cx-115,cy-120,230,50,f'url(#{scan})',0)
        # sweep has a separate translated group so it never alters the photo.
        c.group(); c.transform_anim('translate','0 -150;0 -150;0 290;0 290','14s'); c.rect(cx-115,cy-115,230,50,f'url(#{scan})'); c.end(); c.end()
    else: c.add(f'<image x="{cx-115}" y="{cy-115}" width="230" height="230" href="{uri}" clip-path="url(#{clip})"/>')
    orbit=['python','cplusplus','n8n','fastapi','docker','git','mysql','espressif']
    c.group(f'style="transform-origin:{cx}px {cy}px;'+('animation:spin 40s linear infinite' if not c.static else '')+'"')
    for i,key in enumerate(orbit):
        a=2*math.pi*i/8; x=cx+185*math.cos(a); y=cy+185*math.sin(a)
        c.circle(x,y,20,'#191C1C',f'stroke="{BORDER}"'); c.icon(key,x-10,y-10,20,SAGE if i%2 else ORANGE)
    c.end()
    c.rect(137,460,214,28,'#1C2A21',14); c.circle(155,474,4,SAGE); c.text(168,479,'BUILDING WITH INTENT',11,SAGE,'mono')
    c.group('transform="translate(0 55)"')
    c.text(490,76,'~/github $ whoami',18,ORANGE,'mono')
    size=min(70,700/max(1,width(CFG['name'],70,'800'))*70)
    c.text(486,160,CFG['name'],size,TEXT,'800')
    if c.static:
        c.text(491,208,CFG['roles'][0],23,BUTTER,'mono')
        c.rect(501+width(CFG['roles'][0],23,'mono'),187,12,25,ORANGE)
    else:
        for i,role in enumerate(CFG['roles'][:4]):
            c.group('opacity="0"'); vals=['0']*5; vals[i]='1'; vals[4]=vals[0]
            # Discrete roles; clipping reveals text character-by-character.
            c.anim('opacity',';'.join(vals),'16s', 'calcMode="discrete" keyTimes="0;.25;.5;.75;1"')
            ident=c.uid('role'+str(i)); tw=width(role,23,'mono')
            c.definition(f'<clipPath id="{ident}"><rect x="490" y="180" width="{tw+6}" height="37"><animate attributeName="width" values="0;{tw+6};{tw+6};0" keyTimes="0;.42;.85;1" dur="4s" repeatCount="indefinite"/></rect></clipPath>')
            c.group(f'clip-path="url(#{ident})"'); c.text(491,208,role,23,BUTTER,'mono'); c.end()
            c.group(); c.transform_anim('translate',f'0 0;{tw+10} 0;{tw+10} 0;0 0','4s','keyTimes="0;.42;.85;1"')
            c.rect(491,187,12,25,ORANGE,0,'style="animation:pulse 1s steps(2) infinite"'); c.end(); c.end()
    rows=[CFG['location'],CFG['college'],CFG['education'],CFG['status']]
    for i,row in enumerate(rows):
        y=259+i*31
        if i==0:
            c.path(f'M501,{y-12} C487,{y-12} 487,{y+1} 501,{y+8} C515,{y+1} 515,{y-12} 501,{y-12}Z','none',f'stroke="{SAGE}" stroke-width="1.5"'); c.circle(501,y-3,2,SAGE)
        elif i in (1,2):
            c.path(f'M491,{y-5} L501,{y-12} L511,{y-5} L501,{y+1}Z','none',f'stroke="{SAGE}" stroke-width="1.5"')
        else: c.path(f'M494,{y-10} L488,{y-4} L494,{y+2} M506,{y-10} L512,{y-4} L506,{y+2}','none',f'stroke="{SAGE}" stroke-width="1.5"')
        c.text(525,y,row,16,MUTED,'500')
    c.end()
    if d['_avatar_sample']: c.text(245,491,'SAMPLE AVATAR',10,ORANGE,'mono','middle')

def about(c,d):
    c.title(2,'A conversation, not a bio.','A little context behind the commits')
    c.circle(58,126,20,SAGE); c.text(58,132,'DG',13,BG,'800','middle'); c.circle(73,141,5,SAGE,f'stroke="{BG}" stroke-width="3"')
    c.text(94,123,CFG['name'],18,TEXT,'700'); c.text(94,146,'online · usually replies in a commit',12,SAGE,'mono')
    for i,message in enumerate([t for pair in CFG['bio'] for t in pair]):
        answer=i%2; y=175+i*53; tw=width(message,19,'500'); w=min(850,tw+42); x=1280-42-w if answer else 42
        if not c.static:
            start=i*.075; p=max(0,start-.045); q=start+.04
            c.group('opacity="0"'); c.anim('opacity','0;0;1;1;0;0','22s',f'keyTimes="0;{p:.3f};{p+.002:.3f};{q:.3f};{q+.002:.3f};1"')
            for j in range(3):
                c.group(); c.transform_anim('translate','0 0;0 -4;0 0','0.7s',f'begin="{j*.12}s"'); c.circle(x+15+j*13,y+20,4,MUTED); c.end()
            c.end()
            c.group('opacity="1"'); c.anim('opacity','0;0;1;1;0','22s',f'keyTimes="0;{q:.3f};{q+.005:.3f};.93;1"')
        c.rect(x,y,w,43,ORANGE if answer else '#202326',14)
        c.text(x+21,y+28,message,19,BG if answer else TEXT,'500')
        if not c.static: c.end()
    c.text(42,632,'LESS FRICTION. MORE USEFUL THINGS.',12,MUTED,'mono')

def tech(c,d):
    c.title(3,'Tools in my orbit.',CFG['toolkit_note'])
    gid=c.uid('ball'); shadow=c.uid('ball-shadow')
    c.definition(f'<radialGradient id="{gid}" cx="30%" cy="22%" r="80%"><stop stop-color="#FFFFFF"/><stop offset=".48" stop-color="#F3EEE6"/><stop offset=".84" stop-color="#C7BFAF"/><stop offset="1" stop-color="#B7AD9E"/></radialGradient><filter id="{shadow}" x="-70%" y="-70%" width="240%" height="240%"><feDropShadow dx="0" dy="8" stdDeviation="5" flood-color="#000" flood-opacity=".5"/></filter>')
    for ring,tools in enumerate(CFG['tools']):
        cx=220+420*ring; cy=288; rx=152; ry=77
        c.text(cx,132,['01 / LANGUAGES & DATA','02 / APPS & INTELLIGENCE','03 / SYSTEMS & WORKFLOW'][ring],12,ACCENTS[ring],'mono','middle')
        front=c.uid(f'front{ring}'); back=c.uid(f'back{ring}')
        c.definition(f'<clipPath id="{front}"><rect x="{cx-200}" y="{cy}" width="400" height="190"/></clipPath><clipPath id="{back}"><rect x="{cx-200}" y="{cy-190}" width="400" height="190"/></clipPath>')
        for side in ['back','front']:
            if side=='front':
                c.add(f'<ellipse cx="{cx}" cy="{cy}" rx="{rx}" ry="{ry}" fill="none" stroke="{ACCENTS[ring]}" stroke-opacity=".35" stroke-width="2"/>')
                c.text(cx,cy+6,['BUILD','REASON','SHIP'][ring],27,TEXT,'800','middle')
            c.group(f'clip-path="url(#{back if side=="back" else front})"')
            for i,key in enumerate(tools):
                a=2*math.pi*i/len(tools); direction=1 if ring!=1 else -1
                positions=[]; scales=[]; opacity=[]
                for step in range(49):
                    theta=a+direction*2*math.pi*step/48
                    positions.append(f'{cx+rx*math.cos(theta):.2f} {cy+ry*math.sin(theta):.2f}')
                    scales.append(f'{.72+.25*(math.sin(theta)+1):.3f}')
                    opacity.append(f'{.48+.26*(math.sin(theta)+1):.3f}')
                c.group(f'transform="translate({positions[0]})" opacity="{opacity[0]}"')
                c.transform_anim('translate',';'.join(positions),f'{24+ring*4}s'); c.anim('opacity',';'.join(opacity),f'{24+ring*4}s')
                c.group(f'transform="scale({scales[0]})"'); c.transform_anim('scale',';'.join(scales),f'{24+ring*4}s')
                c.circle(0,0,26,f'url(#{gid})',f'filter="url(#{shadow})" stroke="#E7DECE" stroke-width=".7"')
                raw=ICONS.get(key,{}).get('hex','242424'); rgb=[int(raw[k:k+2],16) for k in (0,2,4)]
                if sum(rgb)>540: raw=''.join(f'{int(v*.55):02X}' for v in rgb)
                c.icon(key,-13,-13,26,'#'+raw)
                c.add('<ellipse cx="-8" cy="-14" rx="8" ry="3" fill="white" opacity=".55"/>'); c.end(); c.end()
            c.end()
        # A readable legend survives motion and GitHub's narrower README widths.
        names=[ICONS.get(k,{}).get('title',k) for k in tools]
        c.para(cx-177,422,' · '.join(names),354,13,MUTED,'500',21,4)
    c.text(36,528,'36 TOOLS · three moving worlds · inspectable, self-contained SVG',11,MUTED,'mono')

def stats(c,d):
    c.title(4,'GitHub, in numbers.','Public footprint + commits in the calendar window')
    items=[('commits','Commits'),('prs','PRs'),('issues','Issues'),('stars','Stars')]
    mx=max(math.log1p(d[k]) for k,_ in items) or 1
    for i,(key,label) in enumerate(items):
        x=48+i*90; height=160*math.log1p(d[key])/mx; top=316-height; color=ACCENTS[i]
        c.path(f'M{x},316 l22,12 57,-12 -22,-12Z','#202326')
        c.group(f'style="transform-origin:{x}px 316px;'+('animation:grow 9s ease-in-out infinite' if not c.static else '')+'"')
        c.rect(x,top,42,height,color,0); c.path(f'M{x+42},{top} l16,-10 v{height} l-16,10Z',color,'opacity=".6"')
        c.path(f'M{x},{top} l16,-10 h42 l-16,10Z',color,'stroke="#F3EEE6" stroke-opacity=".25"')
        c.end(); c.text(x+25,top-23,num(d[key]),17,TEXT,'700','middle'); c.text(x+25,353,label,12,MUTED,'mono','middle')
    score=math.log1p(d['commits'])*7+math.log1p(d['stars'])*5+math.log1p(d['prs'])*4
    rank=next((r for threshold,r in [(110,'S'),(95,'A+'),(80,'A'),(65,'A-'),(45,'B+'),(0,'B')] if score>=threshold),'B')
    coin=c.uid('coin'); c.definition(f'<linearGradient id="{coin}"><stop stop-color="#936019"/><stop offset=".25" stop-color="{BUTTER}"/><stop offset=".5" stop-color="#FFF0AB"/><stop offset=".8" stop-color="#D7A646"/><stop offset="1" stop-color="#83541A"/></linearGradient>')
    c.group(f'style="transform-origin:510px 221px;'+('animation:flip 6s ease-in-out infinite' if not c.static else '')+'"')
    c.circle(515,226,69,'#8C5A1B'); c.circle(508,220,69,f'url(#{coin})'); c.circle(508,220,58,'none','stroke="#82551A" stroke-width="2"'); c.text(508,238,rank,54,'#503711','800','middle'); c.end()
    c.text(508,321,'CUSTOM RANK',11,BUTTER,'mono','middle'); c.text(508,342,'not a GitHub grade',9,MUTED,'mono','middle')
    c.text(36,395,f"{num(d['repos'])} public repos  /  {num(d['contributed'])} contributed-to",12,MUTED,'mono')
    c.text(36,417,'Bar heights use log(1 + value).',11,MUTED,'mono'); c.source(d)

def polar(cx,cy,rx,ry,a): return (cx+rx*math.cos(a),cy+ry*math.sin(a))
def polygon(points): return 'M'+' L'.join(f'{x:.2f},{y:.2f}' for x,y in points)+'Z'
def languages(c,d):
    c.title(5,'Languages, by weight.','Bytes across owned public, non-fork repositories')
    items=list(d['languages'].items()); total=sum(v for _,v in items)
    if not total: c.text(315,245,'No language bytes available',21,MUTED,'500','middle'); c.source(d); return
    cx,cy,rx,ry=187,235,140,83; inner=.49; start=-math.pi/2
    c.add('<ellipse cx="187" cy="276" rx="145" ry="72" fill="#050607" opacity=".8"/>')
    colors=ACCENTS+['#D9C8A2','#7F8970']
    for i,(name,val) in enumerate(items):
        end=start+val/total*2*math.pi; angles=[start+(end-start)*j/35 for j in range(36)]
        outer=[polar(cx,cy,rx,ry,a) for a in angles]; inside=[polar(cx,cy,rx*inner,ry*inner,a) for a in reversed(angles)]
        c.group()
        if not c.static: c.transform_anim('translate','0 -22;0 0;0 0;0 -22' if i==0 else '0 -70;0 0;0 0;0 0','9s',f'keyTimes="0;.18;.85;1" begin="{i*.08}s"')
        visible=[a for a in angles if math.sin(a)>=0]
        if visible:
            wall=[polar(cx,cy,rx,ry,a) for a in visible]+[(x,y+22) for x,y in reversed([polar(cx,cy,rx,ry,a) for a in visible])]
            c.path(polygon(wall),colors[i%6],'opacity=".5"')
        c.path(polygon(outer+inside),colors[i%6],f'stroke="{BG}" stroke-width="2"'); c.end()
        y=148+i*39; c.rect(366,y-11,10,10,colors[i%6],3); c.text(387,y,name,16,TEXT,'500'); c.text(592,y,f'{val/total*100:.1f}%',13,MUTED,'mono','end')
        start=end
    c.text(cx,cy+6,'BYTES',13,TEXT,'mono','middle'); c.text(36,397,'Language share is not a skill score.',12,MUTED,'mono')
    c.text(36,420,'Top languages + Other'+(' · truncated language edges' if d['language_partial'] else ''),11,MUTED,'mono'); c.source(d)

def streak_values(d):
    days=sorted(d['days'],key=lambda x:x['date']); runs=[]; run=[]
    for day in days:
        if day['contributionCount']>0: run.append(day['date'])
        elif run: runs.append(run); run=[]
    if run: runs.append(run)
    longest=max(runs,key=len,default=[]); end=dt.date.fromisoformat(d['date'])
    if not days or days[-1]['contributionCount']==0: end-=dt.timedelta(days=1)
    active={x['date'] for x in days if x['contributionCount']>0}; current=[]
    while end.isoformat() in active: current.insert(0,end.isoformat()); end-=dt.timedelta(days=1)
    return current,longest
def date_range(seq): return (seq[0]+' → '+seq[-1]) if seq else 'No active run in window'
def streak(c,d):
    c.title(6,'Show up. Build. Repeat.','Contribution streaks · rolling calendar window · UTC dates')
    current,longest=streak_values(d)
    c.line(424,120,424,307); c.line(855,120,855,307)
    c.text(226,181,num(d['total']),60,TEXT,'800','middle'); c.text(226,216,'TOTAL CONTRIBUTIONS',13,MUTED,'mono','middle')
    c.text(226,253,d['days'][0]['date']+' → '+d['date'],11,MUTED,'mono','middle')
    c.circle(640,207,81,'none',f'stroke="{BORDER}" stroke-width="5"'); circumference=2*math.pi*81
    c.circle(640,207,81,'none',f'stroke="{ORANGE}" stroke-width="5" stroke-linecap="round" stroke-dasharray="{circumference*min(1,len(current)/30):.2f} {circumference:.2f}" transform="rotate(-90 640 207)"')
    c.group('style="transform-origin:640px 151px;'+('animation:float 2s ease-in-out infinite' if not c.static else '')+'"')
    c.path('M640 121 C644 137 659 138 653 153 C650 165 629 164 626 152 C623 141 633 136 634 130 C637 137 640 137 640 121Z',ORANGE); c.end()
    c.text(640,222,str(len(current)),48,TEXT,'800','middle'); c.text(640,250,'CURRENT DAYS',11,MUTED,'mono','middle'); c.text(640,312,date_range(current),11,MUTED,'mono','middle')
    c.text(1050,181,str(len(longest)),60,BUTTER,'800','middle'); c.text(1050,216,'LONGEST IN WINDOW',13,MUTED,'mono','middle'); c.text(1050,253,date_range(longest),11,MUTED,'mono','middle')
    c.source(d)

def calendar_grid(d):
    today=dt.date.fromisoformat(d['date']); sunday=today-dt.timedelta(days=(today.weekday()+1)%7)
    start=sunday-dt.timedelta(weeks=52); lookup={x['date']:x['contributionCount'] for x in d['days']}
    return [(start+dt.timedelta(days=i),lookup.get((start+dt.timedelta(days=i)).isoformat(),0)) for i in range(371)]
def heat_color(v,mx): return HEAT[0] if not v else HEAT[min(5,max(1,math.ceil(v/(mx or 1)*5)))]
def tetris(c,d):
    c.title(7,'Contribution Tetris.','One square. One day. A year built one column at a time.')
    grid=calendar_grid(d); mx=max(v for _,v in grid) or 1; x0,y0,step=84,178,21; today=dt.date.fromisoformat(d['date'])
    c.line(x0,112,x0+52*step+19,112,'#645841',5); c.line(x0,121,x0+52*step+19,121,BORDER,2)
    if not c.static:
        vals=f'{x0} 0;'+ ';'.join(f'{x0+i*step} 0' for i in range(53))+f';{x0+52*step} 0;{x0} 0'
        times='0;'+ ';'.join(f'{.02+i*.009:.3f}' for i in range(53))+';.9;1'
        c.group(f'transform="translate({x0} 0)"'); c.transform_anim('translate',vals,'16s',f'keyTimes="{times}"')
    else: c.group(f'transform="translate({x0+52*step} 0)"')
    c.rect(-4,100,27,19,BUTTER,4); c.circle(1,121,3,'#594926'); c.circle(20,121,3,'#594926'); c.line(9,119,9,146,BUTTER,2)
    c.path('M0,143 v9 l5,5 M19,143 v9 l-5,5','none',f'stroke="{BUTTER}" stroke-width="2"'); c.rect(4,146,11,11,ORANGE,2); c.end()
    for weekday,label in [(1,'Mon'),(3,'Wed'),(5,'Fri')]: c.text(68,y0+weekday*step+14,label,11,MUTED,'mono','end')
    seen=set(); mask=[]; peak=max(grid,key=lambda t:t[1]); peakxy=None
    for i,(date,count) in enumerate(grid):
        col,row=divmod(i,7); x=x0+col*step; y=y0+row*step
        if date.day==1 and date<=today:
            c.text(x,166,calendar.month_abbr[date.month],10,MUTED,'mono')
        if date>today: continue
        if (date,count)==peak: peakxy=(x,y)
        c.group(f'transform="translate({x} {y})"')
        if not c.static:
            t=col*.009; c.group()
            c.transform_anim('translate','0 -80;0 -80;0 3;0 0;0 0;0 0','16s',f'keyTimes="0;{.02+t:.3f};{.04+t:.3f};{.06+t:.3f};.8;1"')
            c.anim('opacity','0;0;1;1;0;0','16s',f'keyTimes="0;{.02+t:.3f};{.04+t:.3f};.8;.9;1"')
            c.group(); c.transform_anim('scale','1;1;1.3;0;0','16s','keyTimes="0;.8;.85;.9;1"')
        c.rect(0,0,17,17,heat_color(count,mx),3)
        if date==today: c.rect(-2,-2,21,21,'none',4,f'stroke="{TEXT}" stroke-width="1.4"'+(' style="animation:pulse 1.6s infinite"' if not c.static else ''))
        if not c.static: c.end(); c.end()
        c.end(); mask.append(f'<rect x="{x}" y="{y}" width="17" height="17" rx="3" fill="white"/>')
    if not c.static:
        mid=c.uid('cells'); c.definition(f'<mask id="{mid}">{"".join(mask)}</mask>'); c.group(f'mask="url(#{mid})"')
        c.rect(0,y0,110,155,'white',0,'opacity=".14" style="animation:shine 16s linear infinite"'); c.end()
    if peakxy:
        px,py=peakxy; tipx=max(90,min(940,px-45)); c.line(px+8,py+19,tipx+90,358,MUTED,1,'stroke-dasharray="3 4"')
        c.rect(tipx,348,250,29,'#242820',8); c.text(tipx+12,368,f'PEAK · {peak[0]} · {peak[1]}',11,SAGE,'mono')
    c.text(910,411,'Less',11,MUTED,'mono')
    for i,color in enumerate(HEAT): c.rect(952+i*25,398,17,17,color,3)
    c.text(1112,411,'More',11,MUTED,'mono'); c.source(d,439)

def activity(c,d):
    c.title(8,'The last 60 days, in motion.','Daily contributions · height encodes activity')
    days=d['days'][-60:]; mx=max([x['contributionCount'] for x in days] or [1]) or 1
    x0,base,dx=74,337,18; depthx,depthy=22,-20
    for n in range(7): c.line(x0,base-n*30,x0+1062,base-n*30,BORDER,1)
    for n in range(0,60,5): c.line(x0+n*dx,base,x0+n*dx+depthx,base-200,BORDER,1)
    points=[(x0+i*dx,base-150*day['contributionCount']/mx) for i,day in enumerate(days)]
    gradient=c.uid('ribbon'); c.definition(f'<linearGradient id="{gradient}" x2="0" y2="1"><stop stop-color="{ORANGE}"/><stop offset="1" stop-color="#573221"/></linearGradient>')
    c.group('style="transform-origin:0px 337px;'+('animation:grow 12s ease-in-out infinite' if not c.static else '')+'"')
    if points:
        c.path(polygon(points+[(points[-1][0],base),(points[0][0],base)]),f'url(#{gradient})')
        for i in range(len(points)-1):
            p,q=points[i],points[i+1]; count=days[i]['contributionCount']; color=BUTTER if count<mx*.5 else ORANGE
            c.path(polygon([p,q,(q[0]+depthx,q[1]+depthy),(p[0]+depthx,p[1]+depthy)]),color,'stroke="#0F1012" stroke-opacity=".18"')
        path='M'+' L'.join(f'{x},{y}' for x,y in points); c.path(path,'none',f'stroke="{BUTTER}" stroke-width="2"')
        if not c.static:
            c.add(f'<circle r="5" fill="{TEXT}" stroke="{ORANGE}" stroke-width="3"><animateMotion path="{path}" dur="12s" repeatCount="indefinite"/></circle>')
        else: c.circle(*points[-1],5,TEXT)
    c.end()
    peak=max(range(len(days)),key=lambda n:days[n]['contributionCount']); px,py=points[peak]
    tx=max(95,min(1010,px)); c.rect(tx-66,max(112,py-65),182,30,'#2A251A',8); c.text(tx-55,max(132,py-45),f"PEAK {days[peak]['contributionCount']} · {days[peak]['date'][5:]}",12,BUTTER,'mono')
    c.text(74,372,days[0]['date'],11,MUTED,'mono'); c.text(1158,372,days[-1]['date'],11,MUTED,'mono','end'); c.source(d)

def trophies(c,d):
    c.title(9,'Small wins. Solid foundations.','Custom milestone trophies · derived from public metrics, not official GitHub awards')
    years=max(0,(dt.date.fromisoformat(d['date'])-dt.date.fromisoformat(d['created'])).days//365)
    items=[('COMMITS',d['commits'],[100,500,1000]),('STARS',d['stars'],[10,50,250]),('PULL REQS',d['prs'],[10,50,100]),('REPOS',d['repos'],[5,20,50]),('FOLLOWERS',d['followers'],[10,50,200]),('ISSUES',d['issues'],[5,25,100]),('YEARS',years,[1,3,5])]
    metals=[('#B87950','#F4C39E'),('#8E989C','#F1F1E9'),('#AC781F','#FFE69A')]
    for i,(label,value,thresholds) in enumerate(items):
        x=104+i*178; tier=sum(value>=t for t in thresholds); idx=max(0,tier-1); dark,light=metals[idx]; gid=c.uid('metal'+str(i))
        c.definition(f'<linearGradient id="{gid}"><stop stop-color="{dark}"/><stop offset=".35" stop-color="{light}"><animate attributeName="offset" values=".2;.7;.2" dur="8s" repeatCount="indefinite"/></stop><stop offset="1" stop-color="{dark}"/></linearGradient>' if not c.static else f'<linearGradient id="{gid}"><stop stop-color="{dark}"/><stop offset=".4" stop-color="{light}"/><stop offset="1" stop-color="{dark}"/></linearGradient>')
        c.path(f'M{x-25},100 L{x-72},287 L{x+72},287 L{x+25},100Z',light,'opacity=".035"')
        c.add(f'<ellipse cx="{x}" cy="310" rx="61" ry="15" fill="#060708"/>'); c.rect(x-54,292,108,25,'#1D2023',4)
        c.path(f'M{x-54},292 l16,-11 h108 l-16,11Z','#303439')
        c.group('style="'+('animation:float 4s ease-in-out infinite;animation-delay:'+str(i*.2)+'s' if not c.static else '')+'"')
        c.path(f'M{x-34},153 Q{x-35},214 {x},231 Q{x+35},214 {x+34},153Z',f'url(#{gid})')
        c.path(f'M{x-35},162 h-15 q-5,45 33,44 M{x+35},162 h15 q5,45 -33,44','none',f'stroke="{dark}" stroke-width="7"')
        c.rect(x-6,226,12,28,f'url(#{gid})',2); c.rect(x-29,252,58,9,f'url(#{gid})',3)
        c.text(x,195,['I','II','III'][idx] if tier else '·',23,'#4D3A29','800','middle'); c.end()
        c.text(x,340,label,11,MUTED,'mono','middle'); c.text(x,373,num(value),28,TEXT,'700','middle')
        goal=next((t for t in thresholds if value<t),thresholds[-1]); c.rect(x-53,393,106,5,BORDER,2); c.rect(x-53,393,106*min(1,value/goal),5,light,2)
        c.text(x,422,['IN PROGRESS','BRONZE','SILVER','GOLD'][tier],10,light,'mono','middle')
    c.source(d)

def achievements_card(c,d):
    c.title(10,'Earned along the way.','Public GitHub achievements · original glyphs, observed tiers')
    entries=d['achievements']; sample=not entries
    if sample:
        c.text(640,187,d['achievement_status'],22,MUTED,'500','middle')
        return
    entries=entries[:7]; step=1120/max(len(entries),1)
    for i,a in enumerate(entries):
        x=80+step*(i+.5); y=181; color=ACCENTS[i%4]
        c.group(f'style="transform-origin:{x}px {y}px;'+(f'animation:flip {10+i}s ease-in-out infinite' if not c.static else '')+'"')
        points=[(x+58*math.cos(math.pi/6+j*math.pi/3),y+58*math.sin(math.pi/6+j*math.pi/3)) for j in range(6)]
        c.path(polygon(points),'#1B1E20',f'stroke="{color}" stroke-width="2"')
        # Drawn, deliberately non-official badge glyphs.
        if i%3==0:
            c.path(f'M{x-25},{y+9} L{x+26},{y-15} L{x+8},{y+23} L{x-5},{y+8}Z',color)
        elif i%3==1:
            c.path(f'M{x+5},{y-29} L{x-19},{y+4} H{x-1} L{x-7},{y+29} L{x+23},{y-7} H{x+4}Z',color)
        else:
            star=[(x+(29 if j%2==0 else 13)*math.cos(-math.pi/2+j*math.pi/5),y+(29 if j%2==0 else 13)*math.sin(-math.pi/2+j*math.pi/5)) for j in range(10)]
            c.path(polygon(star),color)
        c.end(); c.text(x,269,a['slug'].replace('-',' ').title(),13,TEXT,'500','middle')
        if a['tier']>1: c.rect(x+22,y+30,40,25,color,10); c.text(x+42,y+48,'x'+str(a['tier']),12,BG,'mono','middle')
    c.text(36,332,'PUBLIC GITHUB PROFILE · '+d['date'],11,MUTED,'mono')

def coding(c,d):
    c.title(11,'Practice is part of the process.','Platform counts are profile-provided, not automatically verified')
    for i,item in enumerate(CFG['coding']):
        x=28+i*314; y=110; color=[ORANGE,BLUSH,SAGE,BUTTER][i]
        c.group('style="'+(f'animation:float {5+i*.4}s ease-in-out infinite' if not c.static else '')+'"')
        c.rect(x,y,296,245,color,15); c.icon(item['icon'],x+155,y+83,116,BG,'opacity=".08"')
        c.icon(item['icon'],x+23,y+23,27,BG); c.text(x+23,y+87,item['name'],24,BG,'800')
        value='—' if item['count'] is None else str(item['count'])+item.get('suffix','')
        c.text(x+23,y+146,value,49,BG,'800'); c.text(x+23,y+174,'SOLVED' if item['count'] is not None else 'COUNT NOT VERIFIED',11,'#403C35','mono')
        c.rect(x+23,y+192,250,5,BG,3,'opacity=".14"')
        if item['count'] is not None:
            c.rect(x+23,y+192,250*min(1,item['count']/item['goal']),5,BG,3); label=f"{item['count']}+ / {item['goal']} personal target"
        else: label='Profile linked below'
        c.text(x+23,y+221,label,10,'#403C35','mono')
        if not c.static:
            shine=c.uid('coding-shine'+str(i)); c.definition(f'<clipPath id="{shine}"><rect x="{x}" y="{y}" width="296" height="245" rx="15"/></clipPath>')
            c.group(f'clip-path="url(#{shine})"'); c.rect(x-120,y,55,245,'white',0,'opacity=".2" style="animation:shine 7s infinite"'); c.end()
        c.end()
    c.text(36,390,'LeetCode: 200+ from existing README. Other counts intentionally left unverified.',11,MUTED,'mono')

def hackerblocks(c,d):
    c.rect(29,29,70,70,ORANGE,14); c.text(64,75,'HB',24,BG,'800','middle')
    c.text(126,56,'Also on HackerBlocks.',27,TEXT,'700')
    c.text(126,87,'Coding Blocks · profile 384951 · problem-solving practice',14,MUTED,'mono')
    c.text(1225,77,'↗',36,ORANGE,'700','end')

def project_flow(c, steps, timing_offset):
    positions = (352, 444, 536)
    y = 222
    c.line(positions[0], y, positions[-1], y, BG, 1.5, 'stroke-opacity=".36"')
    for x, label in zip(positions, steps):
        c.circle(x, y, 3.2, BG)
        c.text(x, 247, label, 10, '#443B31', 'mono', 'middle')
    if c.static:
        return

    # The pulse marks an input traveling through the project's workflow.
    timing = f'begin="{timing_offset:.2f}s"'
    duration = '4.4s'
    c.add(f'<circle r="4" fill="{TEXT}" stroke="{BG}" stroke-width="1.2" opacity="0">')
    c.add(
        f'<animateMotion path="M{positions[0]},{y} H{positions[-1]}" dur="{duration}" '
        f'repeatCount="indefinite" calcMode="linear" keyPoints="0;1;1" '
        f'keyTimes="0;.76;1" {timing}/>'
    )
    c.anim('opacity', '0;1;1;0;0', duration, f'keyTimes="0;.11;.74;.82;1" {timing}')
    c.add('</circle>')

    c.add(f'<circle cx="{positions[-1]}" cy="{y}" r="4" fill="none" '
          f'stroke="{BG}" stroke-width="1.2" opacity="0">')
    c.anim('r', '4;4;12;12', duration, f'keyTimes="0;.70;.94;1" {timing}')
    c.anim('opacity', '0;0;.55;0', duration, f'keyTimes="0;.70;.76;1" {timing}')
    c.add('</circle>')


def project(index):
    def draw(c,d):
        p=PROJECTS[index]; color=(ORANGE,BLUSH,SAGE,BUTTER)[index % 4]
        c.rect(1,1,628,292,color,18)
        c.text(30,39,f'PROJECT / {index+1:02d}',11,'#443B31','mono')
        label=p['visibility']; chipw=width(label,10,'mono')+24
        c.rect(600-chipw,22,chipw,25,'none',12,'stroke="#312E29" stroke-opacity=".35"'); c.text(600-chipw/2,39,label,10,BG,'mono','middle')
        size=min(35,555/max(1,width(p['name'],35,'800'))*35); c.text(30,99,p['name'],size,BG,'800')
        c.para(30,141,p['description'],560,20,'#302F2C','500',27,2)
        c.rect(30,211,110,31,BG,15); c.text(85,231,p['language'],13,TEXT,'mono','middle')
        for j,key in enumerate(p['tech']): c.icon(key,166+j*43,215,23,BG)
        if p.get('flow'):
            project_flow(c, p['flow'], index * .34)
        c.text(599,264,'↗',27,BG,'700','end')
        c.text(30,273,'EXPLORE THE BUILD',10,'#443B31','mono')
    return draw

def button(index):
    def draw(c,d):
        item=CFG['links'][index]; color=ACCENTS[index%4]; c.icon(item['icon'],19,22,23,color)
        c.text(51,38,item['name'],15,TEXT,'700')
        c.rect(19,55,142,2,color,1,'style="animation:glow 3s infinite"' if not c.static else '')
        if not item['url']: c.text(90,76,'NOT LINKED',8,MUTED,'mono','middle')
    return draw

def footer(c,d):
    text="Thanks for stopping by — let's build something that scales."
    tw=width(text,20,'mono'); x=(1280-tw)/2
    if not c.static:
        cid=c.uid('typing-footer'); c.definition(f'<clipPath id="{cid}"><rect x="{x}" y="29" width="{tw}" height="32"><animate attributeName="width" values="0;{tw};{tw};0" keyTimes="0;.5;.95;1" dur="12s" repeatCount="indefinite"/></rect></clipPath>'); c.group(f'clip-path="url(#{cid})"')
    c.text(x,53,text,20,TEXT,'mono')
    if not c.static: c.end()
    c.text(640,91,'DESIGNED AS CODE · PYTHON + SVG · NO JAVASCRIPT',10,MUTED,'mono','middle')

def readme(static=False):
    username=CFG['username']; rows=[]
    def img(name,alt,w='100%'):
        image=f'<img src="profile/cards/{name}.svg" width="{w}" alt="{E(alt)}" />'
        return image if static else f'<picture><source media="(prefers-reduced-motion: reduce)" srcset="profile/cards/static/{name}.svg" />{image}</picture>'
    rows+=['<!-- Generated by profile/render.py. Personal content lives in profile/config.json. -->','<div align="center">','',img('01-header',f"{CFG['name']} · {CFG['education']} · {CFG['status']}"),'',f'<img src="https://komarev.com/ghpvc/?username={username}&amp;color=FF8A3D&amp;style=flat-square&amp;label=PROFILE+VIEWS" alt="Profile views" />','<br /><br />']
    for name,title in [('02-about','About Divyansh'),('03-tech-stack','36-tool core and exploration palette')]: rows+=[img(name,title),'<br /><br />']
    rows+=[img('04-stats','GitHub statistics and custom rank','49%')+' '+img('05-languages','Repository language bytes','49%'),'<br /><br />']
    for name,title in [('06-streak','Contribution streaks in the rolling year'),('07-contribution-tetris','Contribution calendar'),('08-activity','Last 60 days of contributions'),('09-trophies','Custom metric milestones, not official GitHub awards'),('10-achievements','Public achievements or labelled previews'),('11-coding','Competitive programming; missing accounts labelled')]: rows+=[img(name,title),'<br /><br />']
    rows+=[f'<a href="{E(CFG["hackerblocks"])}">'+img('11b-hackerblocks','HackerBlocks profile')+'</a>','<br /><br />']
    project_links = [
        f'<a href="{E(item["url"])}">' + img(f'12-project-{i+1}', item['name'], '49%') + '</a>'
        for i, item in enumerate(PROJECTS)
    ]
    for i in range(0, len(project_links), 2):
        rows.extend([' '.join(project_links[i:i+2]), '<br /><br />'])
    buttons=[]
    for i,item in enumerate(CFG['links']):
        im=img(f'13-link-{i+1}',item['name']+(' — handle not supplied' if not item['url'] else ''),'13.4%')
        buttons.append(f'<a href="{E(item["url"])}">{im}</a>' if item['url'] else im)
    rows+=[' '.join(buttons),'<br /><br />',img('14-footer','Thanks for stopping by — let’s build something that scales.'),'','</div>','', '<details><summary>Project notes &amp; data sources</summary>','', 'The MandiFlow OS demo uses seeded orders and a simulated Tally broker.','']
    if any(project['name'] == 'Knowledge Retrieval' for project in PROJECTS):
        rows.extend([
            '### Knowledge Retrieval','',
            'Document question-answering project using Python, n8n, ChromaDB and FAISS for embedding retrieval and context-grounded responses. This overview is retained from my previous profile; a standalone public repository link has not been supplied.','',
        ])
    rows+=['GitHub metrics refresh daily. Cards show an unavailable state when GitHub data cannot be fetched. Custom ranks and trophies are visual milestones, not official GitHub ratings. Platform counts are self-reported. Some GitHub clients may display static frames.','', '</details>','', '<!-- Update config.json, run python profile/render.py, and commit README.md manually when links change. The scheduled action commits profile/cards only. -->','']
    (ROOT/'README.md').write_text('\n'.join(rows),encoding='utf8')

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--sample',action='store_true'); ap.add_argument('--offline',action='store_true'); ap.add_argument('--date'); ap.add_argument('--output',type=Path,default=HERE/'cards'); args=ap.parse_args()
    today=dt.date.fromisoformat(args.date) if args.date else dt.datetime.now(dt.timezone.utc).date()
    d=github_data(today,args.sample or args.offline); achievements(d,args.offline or args.sample); photo,is_sample=avatar(args.offline); d['_avatar']=photo; d['_avatar_sample']=is_sample
    out=args.output.resolve(); out.mkdir(parents=True,exist_ok=True); static=os.getenv('STATIC')=='1'
    cards=[('01-header',1280,522,header),('02-about',1280,660,about),('03-tech-stack',1280,552,tech),('04-stats',630,465,stats),('05-languages',630,465,languages),('06-streak',1280,367,streak),('07-contribution-tetris',1280,461,tetris),('08-activity',1280,423,activity),('09-trophies',1280,478,trophies),('10-achievements',1280,354,achievements_card),('11-coding',1280,414,coding)]
    cards.append(('11b-hackerblocks',1280,130,hackerblocks))
    cards.extend((f'12-project-{i+1}',630,294,project(i)) for i in range(len(PROJECTS))); cards.extend((f'13-link-{i+1}',180,88,button(i)) for i in range(7)); cards.append(('14-footer',1280,116,footer))
    manifest=[]
    for name,w,h,draw in cards:
        manifest.append(render_card(name,w,h,draw,d,out,static))
        if not static:
            still=out/'static'; still.mkdir(exist_ok=True)
            render_card(name,w,h,draw,d,still,True)
    # No avatar, tokens, private records or raw API responses in the manifest.
    (out/'manifest.json').write_text(json.dumps({'mode':'static' if static else 'animated','data':'unavailable' if d['sample'] else 'github','reason':d['reason'],'as_of':d['date'],'achievements':d['achievement_status'],'cards':manifest},indent=2),encoding='utf8')
    if out==(HERE/'cards').resolve(): readme(static)
    print(f'Rendered {len(manifest)} cards in {out} ({"STATIC" if static else "animated + reduced-motion"}; {"SAMPLE" if d["sample"] else "GitHub"} metrics).')

if __name__=='__main__': main()
