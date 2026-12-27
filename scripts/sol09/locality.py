"""CI changes one concern at a time. Receipts cover only synthetic decisions."""
from copy import deepcopy

from app.content.sol09.pipeline import Pipeline


async def exercise(root,name,factory,cast,performance,effects,ambience,music,editor):
    source=[*cast,*performance,*effects,*ambience,*music,*editor]
    actor=cast[0][2]
    voice_task=cast[0][0]
    line_task=performance[0][0]
    effect_task=effects[0][0]
    ambient_task=ambience[0][0]
    music_task=music[0][0]
    editor_task=editor[0][0]
    expected_voice={voice_task,*[t[0] for t in performance if t[3]['cue']['speaker']==actor]}

    def change(case):
        destination=[]
        expected=set()
        for label,role,item,row in deepcopy(source):
            if case=='music-off' and label==music_task:
                continue
            if case=='voice' and label==voice_task:
                row['preference']='ru_roman'
                expected=expected_voice
            if case=='voice' and role=='speech_performance_director' and row['cue']['speaker']==actor:
                row['voice']['voice']='ru_roman'
            if case=='intonation' and label==line_task:
                row['preference']='alert'
                expected={line_task}
            if case=='effect' and label==effect_task:
                row['preference']=2
                expected={effect_task}
            if case=='ambience' and label==ambient_task:
                row['preference']=.55
                expected={ambient_task}
            if case=='music' and label==music_task:
                row['preference']='quiet'
                expected={music_task}
            if case=='cta-duration' and label==editor_task:
                row['speech']=[*row['speech'],{'line_id':'line-cta','samples_48k':192000}]
                expected={editor_task}
            destination.append((label,role,item,row))
        return destination,expected

    cases=['voice','intonation','effect','ambience','music','music-off','cta-duration','repeat']
    results=[]
    for case in cases:
        adapter=factory()
        tasks,expected=change(case)
        # Separate independent experiment namespaces prevent edits from
        # making a later case depend on a prior mutation.
        project=name+'-check-'+case
        args=dict(tenant='public-fixture',project=project)
        def scoped(rows):
            return [(label,role,project if role=='music_editor' else item,row) for label,role,item,row in rows]
        tasks=scoped(tasks)
        original=await Pipeline(root,adapter).run(**args,revision=1,tasks=scoped(source))
        if original['status']!='complete':
            raise ValueError(f'Cache experiment seed failed: {case}')
        adapter.calls.clear()
        changed=await Pipeline(root,adapter).run(**args,revision=2,tasks=tasks)
        addresses={(t[1],t[2]):t[0] for t in tasks}
        actual={addresses[c['role'],c['scope']] for c in adapter.calls}
        if changed['status']!='complete' or actual!=expected:
            raise ValueError(f'Unbounded cache invalidation for {case}: {sorted(actual)} vs {sorted(expected)}')
        results.append({'case':case,'provider_calls':sorted(actual),'passed':True})
    return results
