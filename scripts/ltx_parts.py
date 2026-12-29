"""Write a compatible full snapshot and content-addressed chunks."""
import hashlib
import json
from pathlib import Path


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(',',':')).encode()


def publish(path, root, preview=False):
    path = Path(path)
    folder = path.parent / 'ltx-parts'
    items = root['items']
    payload = encode(root)
    if len(payload) >= 25 * 1024**2:
        raise ValueError('主数据达到 25 MiB，请先迁移到纯分片存储')
    if preview:
        return len(payload)
    folder.mkdir(exist_ok=True)
    manifest = {k:v for k,v in root.items() if k!='items'}
    manifest['parts'] = []
    manifest['total'] = len(items)
    for n in range(0,len(items),750):
        buf = encode(items[n:n+750])
        name = hashlib.sha256(buf).hexdigest()[:24]+'.json'
        manifest['parts'].append(name)
        (folder/name).write_bytes(buf)
    for p in folder.glob('*.json'):
        if p.name not in manifest['parts'] and len(p.stem)==24:
            p.unlink()
    (path.parent/'ltx-index.json').write_bytes(encode(manifest))
    subtitles = path.parent/'subtitles.json'
    sub = json.loads(subtitles.read_bytes()) if subtitles.exists() else {}
    sub['codes'] = sorted(set(sub.get('codes',[])) | {x['code'] for x in items if x.get('subtitle')})
    subtitles.write_bytes(encode(sub))
    path.write_bytes(payload)
    return len(payload)
