"""One-time read-only audit of a bottle-bottom storyboard, restricted to owner workspaces."""
import hashlib
import json
import re
from pathlib import Path


def topic_score(value):
    value = str(value or '').casefold().replace('ё', 'е')
    bottom = bool(re.search(r'\bдн[оауе]|днищ|доныш|снизу|основани', value))
    shape = bool(re.search(r'лепест|нож[екк]|выступ|углублен|бугор|выпукл|ребр|впадин|пятилуч|пятиконеч', value))
    five = bool(re.search(r'пять|пяти|\b5\b', value))
    cola = bool(re.search(r'\bкол[аыуеой]|кока|coca|cola|пепси', value))
    bottle = bool(re.search(r'бутыл|газиров|газирован|\bпэт\b', value))
    if not ((cola or bottle) and (bottom or shape) and (shape or five or bottom)):
        return 0
    return 3 * cola + 2 * bottle + 2 * bottom + 2 * shape + five


def json_file(path, limit):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError('invalid_file')
    raw = path.read_bytes()
    if len(raw) > limit:
        raise ValueError('oversize')
    return raw, json.loads(raw)


def stage(directory, manifest, name):
    info = manifest.get('stages', {}).get(name)
    if not isinstance(info, dict):
        return {'status': 'missing'}
    if info.get('status') != 'complete':
        return {'status': 'not_complete'}
    try:
        raw, value = json_file(directory / (name + '.data'), 256000)
        if len(raw) != info.get('size_bytes') or hashlib.sha256(raw).hexdigest() != info.get('sha256'):
            raise ValueError('bad_integrity')
        return {'status': 'complete', 'value': value}
    except (OSError, ValueError, TypeError):
        return {'status': 'integrity_failed'}


def beats(story):
    if not isinstance(story, dict):
        return []
    return [{'scene': i + 1, 'beat': j + 1, 'narration': b.get('narration'), 'visual': b.get('visual')}
            for i, s in enumerate(story.get('scenes', []))
            for j, b in enumerate(s.get('beats', []))]


def collect():
    from sqlalchemy import select, func
    from app.core.config import get_settings
    from app.db.session import SessionLocal
    from app.models.domain import Task, Product, Artifact, AgentRun
    from app.content.whiteboard.jobs import AGENT, job_directory
    settings = get_settings()
    with SessionLocal() as db:
        # Never inspect other companies. Fail closed if there are duplicate names.
        products = list(db.scalars(select(Product).where(
            (func.lower(Product.name).in_(['grunvaldlab', 'servgo'])) &
            (func.lower(Product.slug).in_(['grunvaldlab', 'servgo'])))))
        if not products or len(products) > 2 or len({p.name.casefold() for p in products}) != len(products):
            return {'status': 'scope_unresolved'}
        allowed = {p.id for p in products}
        tasks = list(db.scalars(select(Task).where(Task.product_id.in_(allowed))
                                .order_by(Task.created_at.desc()).limit(500)))
        candidates = []
        close_titles = []
        for t in tasks:
            score = topic_score(f'{t.title} {t.description or ""}')
            if score < 2:
                continue
            close_titles.append(t.description or t.title)
            items = list(db.scalars(select(Artifact).where(
                Artifact.product_id == t.product_id, Artifact.task_id == t.id,
                Artifact.kind.in_(['whiteboard_request', 'whiteboard_job_state', 'video_script']))))
            source = next((a for a in items if a.kind == 'whiteboard_request'), None)
            req = json.loads(source.content).get('request', {}) if source is not None else {}
            scripts = [a for a in items if a.kind == 'video_script']
            if source is not None and req.get('product_id') != str(t.product_id):
                continue
            if source is None and not scripts:
                continue
            if max(score, topic_score(req.get('topic'))) >= 4:
                candidates.append((max(score, topic_score(req.get('topic'))), t, req, items, scripts))
        if not candidates:
            return {'status': 'no_match', 'nearby_titles': close_titles[:15],
                    'recent_whiteboard_titles': [t.description for t in tasks if t.assigned_agent == AGENT][:12]}
        score, t, req, items, scripts = max(candidates, key=lambda row: row[0])
        if scripts and not req:
            return {'status':'video_script', 'title':t.description or t.title, 'task_id':str(t.id),
                    'scripts':[{'version':a.version,'content':a.content[:24000]}
                               for a in sorted(scripts,key=lambda a:a.version)[-3:]]}
        rows = {a.kind: json.loads(a.content) for a in items if a.kind != 'video_script'}
        directory = job_directory(settings.products_root, t.product_id, t.id) / 'stages'
        if directory.is_symlink():
            return {'status':'invalid_directory'}
        _, manifest = json_file(directory / 'manifest.json', 64000)
        identity = {k: manifest[k] for k in ('request','models','visual_review','image_provider') if k in manifest}
        if (hashlib.sha256(json.dumps(identity,sort_keys=True,ensure_ascii=False).encode()).hexdigest() != manifest.get('fingerprint')
                or manifest.get('request',{}).get('product_id') != str(t.product_id)
                or manifest.get('request',{}).get('topic') != req.get('topic')):
            return {'status':'manifest_mismatch'}
        stages = {}
        for name in ('storyboard-draft','storyboard-quality','storyboard','science-review','science-sources'):
            result = stage(directory, manifest, name)
            item = {'status':result['status']}
            if result['status'] == 'complete':
                value = result['value']
                if name == 'storyboard-quality':
                    item.update(review_status=value.get('status'), reason=value.get('reason'), beats=beats(value.get('storyboard')))
                elif name.startswith('storyboard'):
                    item['beats'] = beats(value)
                elif name == 'science-review':
                    item['assessment'] = value
                elif name == 'science-sources':
                    item['sources'] = [{'id': x.get('id'), 'url': x.get('url')} for x in value.get('sources', [])]
            stages[name] = item
        runs = list(db.scalars(select(AgentRun).where(AgentRun.task_id == t.id)))
        state = rows.get('whiteboard_job_state',{})
        return {'status':'ok','task_id':str(t.id),'created_at':str(t.created_at),'product_id':str(t.product_id),
                'request':{k:req.get(k) for k in ('topic','source_script','background_notes','reference_materials','visual_style','duration_seconds','cta_position','science_mode','science_policy_version','quality_policy_version')},
                'models':manifest.get('models'), 'stages':stages,
                'review_result':state.get('storyboard_quality_result'),
                'runs':[{'agent':r.agent_name,'model':r.model,'status':r.status} for r in runs]}


if __name__ == '__main__':
    try:
        report = collect()
        encoded = json.dumps(report,ensure_ascii=False)
        if len(encoded.encode()) > 180000:
            encoded = json.dumps({'status':'report_oversize'})
    except Exception:
        # No exception details or raw provider output enter public logs.
        encoded = json.dumps({'status':'diagnostic_failed'})
    print(encoded)
