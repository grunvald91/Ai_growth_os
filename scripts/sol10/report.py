import csv
import json
import html
from app.content.sol10.media import ff,decode
from .controls import cases


def write(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2))


async def controls(film,baseline,out):
    results = []
    for n,category,assets,k in cases(film,out):
        rev = n*100
        folder = out/str(n)
        folder.mkdir(exist_ok=True)
        before = await film.inspect(assets,rev)
        findings = [x for i,x in before['issues'].items() if i not in baseline['issues']]
        match = next((x for x in findings if x['category']==category),None)
        # Critic and executor do not receive the mutation id, category or a
        # clean component manifest. Compare only after the transaction ends.
        state,after = await film.repair(assets,{},rev)
        fixed = json.loads(film.read(state['head']))
        ok = bool(match and fixed!=assets and after['issues']==baseline['issues']
                  and state['history'] and state['history'][-1]['result']=='accepted'
                  and all(r['method']!='restore_verified_component' for r in state['history'])
                  and after['missing']==baseline['missing'])
        print(n,category,ok,[x['category'] for x in findings][:6],before['missing'],state.get('errors'),flush=True)
        if k=='container':
            master = film.read(json.loads(film.read(fixed[k]))['sha256'])
            (folder/'after.mp4').write_bytes(master)
            meta,frames,audio = decode(master)
            assert meta['frames']==json.loads(film.read(film.assets['approved/frames']))
            for tag in ('before','after'):
                if n==24 and tag=='before':
                    continue
                ff('-ss','0.60','-i',folder/(tag+'.mp4'),'-frames:v','1',folder/(tag+'.png'))
                ff('-i',folder/(tag+'.mp4'),'-vn','-ar','48000',folder/(tag+'.wav'))
        elif k.startswith('media/'):
            for tag,doc in [('before',assets),('after',fixed)]:
                (folder/(tag+'.wav')).write_bytes(film.read(doc[k]))
        else:
            for tag,doc in [('before',assets),('after',fixed)]:
                (folder/(tag+'.json')).write_bytes(film.read(doc[k]))
        write(folder/'before-review.json',before)
        write(folder/'after-review.json',after)
        results.append(dict(id=n,project=film.project,defect=category,component=k,detected=bool(match),
                            critic=match and match['critic_role'],owner=match and match['responsible_role'],
                            observed=match and match['observed'],method=state['history'][0]['method'] if state['history'] else None,iterations=len(state['history']),
                            verified=ok,history=state['history'],status=after['status']))
    return results


def summarize(out,films,results):
    results.sort(key=lambda x:x['id'])
    write(out/'quality.json',dict(films=films,controls=results,real_models='not_run',real_semantic_critics='not_run',speech_synthesis='local SOL-09 Silero',
          simulator='see simulator.json; transport and evidence only',status='review_required'))
    write(out/'simulator.json',{k:r['simulator'] for k,r in films.items()})
    write(out/'false-positives.json',dict(
        resolved_during_calibration=[
            'Homecoming frames 8 and 53 are the planned watch insert with a visible dial and FOV change.',
            'Starter cranking with power=starting and no motion is not a successful start.',
            'Boarding is not walking. Knee extension applies only to the moving actor.',
            'Release and catch can change the holder at a fragment boundary.',
            'A completed gate action can change openness at the next frame.',
            'A courier knocking while holding a parcel needs one supporting hand.',
            'Unnormalized correlation could align a quiet event with a later louder one.'],
        unresolved='See clean-findings.json. No independent human labels supplied.'))
    write(out/'repair-history.json',{k:r.get('repair') for k,r in films.items() if 'repair' in r})
    write(out/'routing.json',[x['history'] for x in results])
    write(out/'rechecks.json',results)
    write(out/'cache.json',{k:r['replay'] for k,r in films.items()})
    write(out/'clean-findings.json',{k:r['issues'] for k,r in films.items()})
    fields = ['id','project','defect','component','detected','critic','owner','observed','method','iterations','verified','status']
    with (out/'controls.csv').open('w',newline='') as stream:
        writer = csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore')
        writer.writeheader()
        writer.writerows(results)
    page = """<!doctype html><meta charset=utf-8><title>SOL-10</title>
    <style>body{font:16px system-ui;margin:3rem;color:#203047}table{border-collapse:collapse}
    td,th{padding:.5rem;border-bottom:1px solid #ccc;text-align:left}th{background:#edf4ff}</style>
    <h1>SOL-10 · Контроль качества</h1><p>Требуется ревью. Статус семантических моделей и локального распознавания указан в quality.json.
    Эмоция проверяется только по динамике сигнала. Восстановление по исходной постановке без эталонной копии результата. Для дефектов журналов повторно вычисляются данные сцены.</p>
    <p><a href="quality.json">JSON</a> · <a href="controls.csv">CSV</a> ·
    <a href="clean-findings.json">Замечания на исходных фильмах</a></p><table>"""
    page += '<tr>'+''.join('<th>'+k+'</th>' for k in fields)+'</tr>'
    for x in results:
        page += '<tr>'+''.join('<td>'+html.escape(str(x[k]))+'</td>' for k in fields)+'</tr>'
    page += '</table><h2>Исходные фильмы</h2>'
    for name,r in films.items():
        page += '<h3>'+html.escape(name)+'</h3>'
        for x in r['issues'].values():
            page += '<p>'+html.escape(str((x['category'],x['frame_start'],x['observed'])))+'</p>'
        if not r['issues']:
            page += '<p>Нет замечаний детерминированных проверок.</p>'
    page += '<p><a href="repairs/not-today/candidate.mp4">Исправленные движение руки и ракурс часов</a> · <a href="repairs/not-today/candidate.json">Проверка сегментов MP4</a></p>'
    page += '<h2>Материалы проверки</h2>'
    for x in results:
        folder = out/str(x['id'])
        page += '<p>'+str(x['id'])+' · '+ ' · '.join(
            '<a href="'+str(x['id'])+'/'+p.name+'">'+p.name+'</a>' for p in sorted(folder.iterdir()))+'</p>'
    (out/'index.html').write_text(page)
    assert [r['id'] for r in results]==list(range(1,25)) and all(x['verified'] for x in results)
