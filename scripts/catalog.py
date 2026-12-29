"""Merge public catalogue snapshots by code. No remote code or media is fetched."""
import argparse
import base64
import csv
import io
import json
import os
import re
import time
import zipfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit
from urllib.request import urlopen

from ltx_parts import publish

ROOT = Path(__file__).resolve().parents[1]
URLS = {
    'hub': 'msinc1228/my-ltx-hub/main/data/movies.json',
    'large': 'LargeFace/jasna-ltx/main/data/movies.json',
    'csv': 'liqman/ltx-catalogue/main/data/ltx_catalogue.csv',
}
ED = re.compile(r'ed2k://\|file\|([^|\r\n]{1,1500})\|([1-9][0-9]{0,15})\|([a-f0-9]{32})\|(?:h=([A-Z2-7]{32})\|)?/', re.I)
MAG = re.compile(r'magnet:\?([^|\s"<>]{1,8192})', re.I)


def check(ok, why):
    if not ok:
        raise ValueError(why)


def fetch(name, folder):
    if folder:
        return (folder / name).read_text(encoding='utf-8-sig')
    for attempt in range(3):
        try:
            with urlopen('https://raw.githubusercontent.com/' + URLS[name], timeout=60) as r:
                data = r.read(64*1024**2+1)
            check(0 < len(data) <= 64*1024**2, name+' 数据大小异常')
            return data.decode('utf-8-sig')
        except OSError:
            if attempt == 2:
                repo, member = URLS[name].split('/main/',1)
                with urlopen('https://codeload.github.com/'+repo+'/zip/refs/heads/main',timeout=90) as resp:
                    blob = resp.read(96*1024**2+1)
                check(len(blob)<=96*1024**2, '上游压缩包过大')
                with zipfile.ZipFile(io.BytesIO(blob)) as z:
                    entry = z.getinfo(repo.split('/')[1]+'-main/'+member)
                    check(0 < entry.file_size <= 64*1024**2,'压缩包内文件过大')
                    return z.read(entry).decode('utf-8-sig')
            time.sleep(3 * (attempt+1))


def key(row):
    c = unicodedata.normalize('NFKC', row.get('code') or '').strip().upper()
    c = c.replace('‐','-').replace('–','-')
    return c if re.fullmatch(r'[A-Z0-9][A-Z0-9._+-]{1,63}', c) else ''


def index(rows, name):
    result = {}
    for row in rows:
        k = key(row)
        if not k and name != '本站':
            continue
        check(k and k not in result, name+' 编号重复或本站编号不规范，保留原版')
        result[k] = row
    check(len(result) >= 1000, name+' 条目过少')
    return result


def plain(v):
    return re.sub(r'[\x00-\x1f<>"\x7f]', ' ', v).strip()[:450] if isinstance(v,str) else ''


def number(v, maxval):
    try:
        x = float(v)
        return x if 0 < x <= maxval else 0
    except (TypeError,ValueError):
        return 0


def stamp(x):
    if number(x,4102444800000) >= 1000000000000:
        return int(float(x))
    try:
        return int(datetime.strptime(str(x)[:10],'%Y-%m-%d').replace(tzinfo=timezone.utc).timestamp()*1000)
    except ValueError:
        return 0


def safe_url(v, field):
    if not isinstance(v,str) or not v or len(v)>1500:
        return ''
    if v.startswith('/api/img?'):
        v = parse_qs(urlsplit(v).query).get('u',[''])[0]
    if not re.fullmatch(r'https?://[A-Za-z0-9.-]+/[^\s"<>\x00-\x1f\\]*',v):
        return ''
    host = urlsplit(v).hostname
    v = 'https://' + v.split('://',1)[1]
    if field == 'url':
        return v if host in ('javdb.com','www.javbus.com','javdb570.com') else ''
    if field == 'subtitle':
        return v if host == 'www.subtitlecat.com' else ''
    if host in ('pics.dmm.co.jp','cf.javfree.me','javfree.me') or re.fullmatch(r'c[0-5]\.jdbstatic\.com',host):
        return '/api/img?w=' + ('360&h=500' if field=='cover' else '900') + '&u=' + quote(v,safe='')
    if host in ('awsimgsrc.dmm.com','awsimgsrc.dmm.co.jp','image.mgstage.com','dl.getchu.com','pic.duga.jp','img.javstore.net','img2.javstore.net') or re.fullmatch(r'img\d{1,4}\.pixhost\.to',host):
        return v
    return ''


def parse_links(v):
    if not isinstance(v,str):
        return
    for m in ED.finditer(v):
        name,size,h,extra = m.groups()
        name = unquote(name)
        tagged = re.fullmatch(r'\[url\]([^/\[\]]+)\[/url\]',name,re.I)
        if tagged:
            name = tagged[1]
        if re.search(r'[\x00-\x1f\x7f/\\|\ufffd\u202a-\u202e]',name) or not re.search(r'\.(mp4|mkv|avi|mov|wmv|m4v|ts|webm|flv|mpg|m2ts)$',name,re.I):
            continue
        h = h.upper()
        tail = 'h='+extra.upper()+'|' if extra else ''
        yield ('ed2k',h,size), 'ed2k://|file|'+quote(name,safe='-_.~')+'|'+size+'|'+h+'|'+tail+'/'
    for m in MAG.finditer(v):
        for xt in parse_qs(m[1]).get('xt',[]):
            if not xt.upper().startswith('URN:BTIH:'):
                continue
            h = xt[9:].upper()
            if re.fullmatch('[A-Z2-7]{32}',h):
                h = base64.b32decode(h).hex().upper()
            if re.fullmatch('[0-9A-F]{40}',h):
                yield ('magnet',h,'0'),'magnet:?xt=urn:btih:'+h


def merge_links(item, sources):
    existing = list(dict.fromkeys(x for x in [item.get('link'),*item.get('links',[])] if x))
    pending = list(item.get('pending_links') or [])
    known = {ident for val in existing for ident,_ in parse_links(val)}
    more = {}
    for row in sources:
        vals = row.get('links') or []
        if isinstance(vals,str):
            vals = [vals]
        for v in [row.get('link'),*vals]:
            for ident,uri in parse_links(v):
                if ident in known:
                    continue
                more.setdefault(ident,[uri,False])
                if v in (row.get('pending_links') or []) or (row.get('linkPending') and row.get('link')==v):
                    more[ident][1] = True
    for ident,(uri,wait) in sorted(more.items(),key=lambda pair:(pair[1][1],-int(pair[0][2]))):
        existing.append(uri)
        if wait and uri not in pending:
            pending.append(uri)
    item['links'] = existing
    item['pending_links'] = pending
    if existing:
        main = item.get('link') or next((x for x in existing if x not in pending),existing[0])
        item['link'] = main
        item['linkType'] = 'ed2k' if main.lower().startswith('ed2k:') else 'magnet'
        item['linkPending'] = main in pending
        m = ED.fullmatch(main)
        if m and not item.get('size'):
            item['size'] = int(m[2])


def enrich(it, refs, genres, byname):
    k = key(it)
    for r in refs:
        if r.get('pending') is False:
            it['pending'] = False
            if 'confirmed' in it:
                it['confirmed'] = True
        for f in ('title','title_zh','maker','director','series','date'):
            if not it.get(f) or it[f]==k or (f=='title_zh' and it[f]==it.get('title')):
                it[f] = plain(r.get(f)) or it.get(f,'')
        for f in ('cover','shot','url','subtitle'):
            if not it.get(f):
                it[f] = safe_url(r.get(f),f)
        if not it.get('actors'):
            actors = r.get('actors') or []
            if isinstance(actors,str):
                actors = actors.split('|')
            it['actors'] = [plain(a) for a in actors if plain(a)][:80]
        if not it.get('added_at'):
            it['added_at'] = stamp(r.get('added_at'))
        if not it.get('score'):
            it['score'] = number(r.get('rawScore'),5) or number(r.get('score'),5)
        if not it.get('rawScore'):
            it['rawScore'] = it['score']
        if not it.get('votes'):
            it['votes'] = int(number(r.get('votes'),100000000))
        if not it.get('size'):
            it['size'] = int(number(r.get('size'),10**14))
        tags = list(it.get('genres',[]))
        if isinstance(r.get('genres'),list):
            tags.extend(tag for tag in r['genres'] if isinstance(tag,str) and re.fullmatch(r'c\d+=\d+',tag))
        it['genres'] = list(dict.fromkeys(byname.get(t,t) for t in tags))
    it['title'] = it.get('title') or it.get('title_zh') or k
    merge_links(it,refs)


def stats(d):
    return [len(d),*[sum(bool(i.get(k)) for i in d.values()) for k in ('links','cover','shot','subtitle','genres','score')],sum(len(i.get('links',[]))>1 for i in d.values())]


def run(folder, preview):
    db = ROOT / 'data/movies.json'
    root = json.loads(db.read_bytes())
    site = index(root['items'],'本站')
    hub = json.loads(fetch('hub',folder))
    large = json.loads(fetch('large',folder))
    csv.field_size_limit(4194304)
    table = csv.DictReader(io.StringIO(fetch('csv',folder)))
    check({'links','code','cover','shot','title'} <= set(table.fieldnames or []),'CSV 列缺失')
    sources = [index(hub['items'],'hub'),index(large['items'],'LargeFace'),index(table,'liqman')]
    for src in sources:
        check(sum(bool(x.get('links')) for x in src.values())>500,'上游链接数量异常')
    genres = root.get('genres',{})
    if not isinstance(genres,dict):
        genres = {}
    for ref in (hub,large):
        for k,v in ref.get('genres',{}).items():
            if re.fullmatch(r'c\d+=\d+',k) and isinstance(v,list) and len(v)>=3 and all(plain(z) for z in v[:3]):
                genres.setdefault(k,[plain(z) for z in v[:3]])
    byname = {name:k for k,v in genres.items() if re.fullmatch(r'c\d+=\d+',k) for name in v if name != k}
    root['genres'] = genres
    before = stats(site)
    original = json.loads(db.read_bytes())
    check(len(site) <= len(set().union(*sources,site)) <= 2*len(site),'新增编号异常')
    for k in sorted(set().union(*sources)):
        refs = [src[k] for src in sources if k in src]
        if k not in site:
            it = dict(code=k,added_at=0,actors=[],genres=[],title='',title_zh='',date='',maker='',director='',series='',link='',links=[],linkType='',linkPending=True,pending_links=[],pending=True,cover='',shot='',url='',subtitle='',votes=0,score=0,rawScore=0,size=0,waiting=False,missing=False,comments=0,likers=0,people=0,lists=0)
            root['items'].append(it)
            site[k] = it
        enrich(site[k],refs,genres,byname)
    for it in root['items']:
        for t in it.get('genres',[]):
            if t and t not in genres:
                genres[t] = [t,t,t]
    for old in original['items']:
        cur = site[key(old)]
        check(set(old.get('links',[])) <= set(cur.get('links',[])), '已有链接丢失')
        check(all(not old.get(f) or old[f]==cur.get(f) for f in ('link','cover','shot','subtitle')), '已有字段变化')
    if root != original:
        root['updated_at'] = datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
    after = stats(site)
    miss = sum(not v.get('links') and any(s.get(k,{}).get('links') for s in sources) for k,v in site.items())
    size = publish(db,root,preview)
    report = ['## 三源合并检查', '','|项目|原有|合并后|变化|','|---|---:|---:|---:|']
    for label,x,y in zip(['编号','有链接','有封面','有预览图','有字幕','有分类','有评分','多版本'],before,after):
        report.append(f'|{label}|{x}|{y}|{y-x:+d}|')
    report.extend(['',f'缺链接 {after[0]-after[1]} 条，其中上游有值但未通过格式检查 {miss} 条。',f'主文件 {size/1048576:.2f} MiB。仅核对索引，未验证文件内容或下载可用性。',''])
    print('\n'.join(report))
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf8') as log:
            log.write('\n'.join(report)+'\n')


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--fixtures',type=Path,help='本地 hub、large 和 csv 所在目录')
    p.add_argument('--preview',action='store_true')
    args = p.parse_args()
    run(args.fixtures,args.preview)
