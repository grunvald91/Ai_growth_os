import csv
import json
import html
from app.content.sol10.media import ff,decode
from .controls import cases


def write(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2))


async def controls(film,baseline,out):
    from itertools import chain
    from .endtoend import cases as endtoend_cases
    results = []
    for ordinal,(n,category,assets,k) in enumerate(chain(cases(film,out),endtoend_cases(film,out)),1):
        rev = ordinal*100
        folder = out/str(n)
        folder.mkdir(exist_ok=True)
        before = await film.inspect(assets,rev)
        findings = [x for i,x in before['issues'].items() if i not in baseline['issues']]
        match = next((x for x in findings if x['category']==category),None)
        # Critic and executor do not receive the mutation id, category or a
        # clean component manifest. Compare only after the transaction ends.
        log_start=len(film.builder.log)
        state,after = await film.repair(assets,{},rev)
        rebuild_operations=film.builder.log[log_start:]
        fixed = json.loads(film.read(state['head']))
        ok = bool(match and fixed!=assets and after['issues']==baseline['issues']
                  and state['history'] and state['history'][-1]['result']=='accepted'
                  and all(r['method']!='restore_verified_component' for r in state['history'])
                  and after['missing']==baseline['missing'])
        if k=='container':
            master = film.read(json.loads(film.read(fixed[k]))['sha256'])
            (folder/'after.mp4').write_bytes(master)
            meta,frames,audio = decode(master)
            assert meta['frames']==json.loads(film.read(film.assets['approved/frames']))
            for tag in ('before','after'):
                if n==24 and tag=='before':
                    continue
                frame = (match['frame_start']+match['frame_end'])//2 if match else 0
                ff('-i',folder/(tag+'.mp4'),'-vf',f"select='eq(n,{frame})'",'-frames:v','1',folder/(tag+'.png'))
                ff('-i',folder/(tag+'.mp4'),'-vn','-ar','48000',folder/(tag+'.wav'))
        elif k.startswith('media/'):
            for tag,doc in [('before',assets),('after',fixed)]:
                (folder/(tag+'.wav')).write_bytes(film.read(doc[k]))
        else:
            for tag,doc in [('before',assets),('after',fixed)]:
                (folder/(tag+'.json')).write_bytes(film.read(doc[k]))
        from hashlib import sha256
        original=film.assets
        changed=sorted(k for k in fixed if fixed[k]!=assets[k])
        unaffected=sorted(k for k in fixed if fixed[k]==assets[k])
        original_picture=json.loads(film.read(original['container']))['sha256']
        final_picture=json.loads(film.read(fixed['container']))['sha256']
        write(folder/'revisions.json',dict(initial=state['initial'],head=state['head'],changed=changed,
                 unchanged=unaffected,before=assets,after=fixed,accepted_before=original,
                 original_mp4=original_picture,final_mp4=final_picture))
        if n in (17,18,20,21,25,26,27,28,33,34,36,37,38):
            ok=ok and all(fixed[k]==assets[k] for k in assets if k.startswith('media/video/') or k=='picture_source')
        speech_lines=sorted({x['action_id'] for x in findings if x['category']=='speech_delivery'})
        if n in (25,26,27,28,33,34,36,37,38):
            # The mutation harness alone knows the altered interval. A second
            # untouched utterance must not be accused after tandem AAC.
            from app.content.sol10.pipeline import read
            lines=read(film.builder.source/'dialogue/speech-timeline.json')['lines']
            expected_lines=sorted(x['lineId'] for x in lines) if n==25 else (
                [] if n in (33,34) else [lines[0]['lineId']])
            ok=ok and speech_lines==expected_lines
        if k!='container':
            # These mutations changed a component only. The accepted encoded
            # master must remain exactly the independent picture/audio delivery.
            ok=ok and final_picture==original_picture
        print(n,category,ok,[x['category'] for x in findings][:6],before['missing'],state.get('errors'),flush=True)
        write(folder/'before-review.json',before)
        write(folder/'after-review.json',after)
        labels={25:'all speech replaced by ambience',26:'one line replaced by ambience',27:'line replaced with another',
                28:'line ending removed',29:'actual render with one articulated frame',30:'actor hidden in rendered action',
                31:'wrong digits in rendered watch',32:'parcel hidden in rendered scene',33:'sustained motor effect',
                34:'step absent with correct cue journal',35:'held video frame during speech',36:'line delayed',
                37:'line beginning removed',38:'line strongly attenuated',39:'one articulated frame in trace',40:'one visible speaker frame in trace'}
        results.append(dict(id=n,project=film.project,defect=category,mutation=labels.get(n,category),component=k,detected=bool(match),
                            critic=match and match['critic_role'],owner=match and match['responsible_role'],
                            observed=match and match['observed'],kind='mp4' if k=='container' else 'component',method=state['history'][0]['method'] if state['history'] else None,iterations=len(state['history']),
                            verified=ok,history=state['history'],rebuild_operations=rebuild_operations,speech_lines=speech_lines,status=after['status']))
    return results


async def codec_control(film,baseline,out):
    """Negative control: no defect injected, merely transcode AAC again."""
    from .endtoend import source
    from hashlib import sha256
    folder=out/'codec-negative'/film.project
    folder.mkdir(parents=True,exist_ok=True)
    master=source(film,film.assets)
    target=folder/'reencoded.mp4'
    ff('-i',master,'-c:v','copy','-c:a','aac','-b:a','256k',target)
    assets=dict(film.assets)
    film.master(target.read_bytes(),assets)
    report=await film.inspect(assets,6500)
    picture=lambda p:sha256(ff('-i',p,'-map','0:v:0','-c:v','copy','-f','h264','-')).hexdigest()
    new=[x for k,x in report['issues'].items() if k not in baseline['issues']]
    record=dict(project=film.project,new_findings=new,verified=not new and report['missing']==baseline['missing']
                and picture(master)==picture(target),picture_before=picture(master),picture_after=picture(target))
    write(folder/'review.json',report)
    write(folder/'result.json',record)
    print('codec-negative',film.project,record['verified'],[x['category'] for x in new],flush=True)
    return record

def summarize(out,films,results,combined):
    results.sort(key=lambda x:x['id'])
    codec=[r['codec_negative'] for r in films.values()]
    write(out/'codec-negative.json',codec)
    write(out/'quality.json',dict(films=films,controls=results,combined=combined,codec_negative=codec,real_models='not_run',real_semantic_critics='not_run',speech_synthesis='local SOL-09 Silero',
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
            'Unnormalized correlation could align a quiet event with a later louder one.',
            'Automatic stereo-to-mono gain and tandem AAC phase distortion caused spurious speech findings; channel projection is equalized, with full-band and speech-band witnesses.'],
        codec_negative=codec,
        unresolved='See clean-findings.json. No independent human labels supplied.'))
    write(out/'repair-history.json',{k:r.get('repair') for k,r in films.items() if 'repair' in r})
    write(out/'routing.json',[x['history'] for x in results]+[x['history'] for x in combined])
    write(out/'combined.json',combined)
    graph={'motion':['render','events'],'events':['sound_plan'],'sound_plan':['mix'],
           'speech':['measured_duration','articulation','mix'],'articulation':['render'],
           'camera':['render'],'render':['picture_revision','decode'],'picture_revision':['mux'],
           'effect':['mix'],'mix':['mux'],'mux':['decode'],'decode':['critics'],'critics':['accept_or_rollback']}
    write(out/'dependencies.json',dict(graph=graph,executed={str(x['id']):dict(rechecks=x['history'],rebuild=x.get('rebuild_operations',x.get('operations',[]))) for x in results+combined}))
    write(out/'revision-checksums.json',{str(x['id']):json.loads((out/str(x['id'])/'revisions.json').read_text())
          for x in results})
    write(out/'rechecks.json',results)
    write(out/'cache.json',{k:r['replay'] for k,r in films.items()})
    write(out/'clean-findings.json',{k:r['issues'] for k,r in films.items()})
    fields = ['id','project','defect','mutation','component','kind','detected','critic','owner','observed','method','iterations','verified','status']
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
    <a href="clean-findings.json">Замечания на исходных фильмах</a> · <a href="dependencies.json">Граф зависимостей</a> · <a href="revision-checksums.json">Контрольные суммы</a></p><table>"""
    page += '<tr>'+''.join('<th>'+k+'</th>' for k in fields)+'</tr>'
    for x in results:
        page += '<tr>'+''.join('<td>'+html.escape(str(x[k]))+'</td>' for k in fields)+'</tr>'
    page += '</table><h2>Комбинированные испытания</h2>'
    for x in combined:
        d='combined-'+x['id']
        page += '<p>'+html.escape(str((x['id'],x['verified'],x['resumed'])))+' · '+ ' · '.join(
            '<a href="'+d+'/'+name+'">'+name+'</a>' for name in ('result.json','before.mp4','after.mp4','before.wav','after.wav'))+'</p>'
    page += '<h2>Отрицательные AAC-контроли</h2><p><a href="codec-negative.json">Пять повторных кодирований без внесения дефекта</a></p>'
    page += '<h2>Исходные фильмы</h2>'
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
    assert [r['id'] for r in results]==list(range(1,41)) and all(x['verified'] for x in results) and len(combined)==3 and all(x['verified'] for x in combined) and len(codec)==5 and all(x['verified'] for x in codec)

