"""Compare actual revision outputs and cache receipts against one baseline."""

def compare_revision(case, before, after):
    affected={line for line,h in after['lines'].items() if before['lines'][line]!=h}
    rebuild_picture=case in ('voice','intonation')
    rebuild_speech=rebuild_picture or case=='cta-duration'
    rebuild_mix=case not in ('repeat','music-off')
    if after['render']['executed']!=rebuild_picture or after['mix']['executed']!=rebuild_mix:
        raise ValueError(f'Unexpected render or mix invalidation for {case}: '+str((after['render']['executed'],after['mix']['executed'])))
    if after['preflight']['executed']:
        raise ValueError('Audio edit rebuilt physical preflight')
    if after['syntheses']!=len(affected) or bool(affected)!=rebuild_speech:
        raise ValueError(f'Unexpected speech synthesis invalidation for {case}: {sorted(affected)}')
    roles={
        'voice':{'voice_casting_director','speech_performance_director','audiovisual_editor'},
        'intonation':{'speech_performance_director','audiovisual_editor'},
        'effect':{'action_sound_designer'},'ambience':{'ambience_designer'},'music':{'music_editor'},
        'music-off':set(),'cta-duration':{'speech_performance_director','audiovisual_editor'},'repeat':set(),
    }[case]
    if {r['role'] for r in after['provider_calls']}-roles:
        raise ValueError(f'Unrelated role invoked for {case}')
    if case=='cta-duration' and (affected!={'line-cta'} or before['speech_durations']['line-cta']==after['speech_durations']['line-cta']):
        raise ValueError('CTA edit did not isolate a measured duration change')
    old,new=before['mix']['artifacts'],after['mix']['artifacts']
    mix_changed=sorted(k for k in old.keys()&new.keys() if k.endswith('.wav') and old[k]!=new[k])
    if not rebuild_picture:
        assert after['render']['artifacts']==before['render']['artifacts']
    if not rebuild_mix:
        assert old==new
    else:
        expected={'effect':'actions.wav','ambience':'atmosphere.wav','music':'music.wav'}.get(case,'speech.wav')
        assert expected in mix_changed
        if not rebuild_speech:
            assert not ({'speech.wav','actions.wav','music.wav','atmosphere.wav'}-{expected}).intersection(mix_changed)
    if case=='music-off':
        assert after['selected_master_sha256']==old['ServGo-SOL-05-no-music.mp4']
        assert after['selected_master_sha256']!=before['selected_master_sha256']
    return {'case':case,'roles':after['provider_calls'],'synthesis_count':after['syntheses'],
        'changed_lines':sorted(affected),'unchanged_lines':sorted(before['lines'].keys()-affected),
        'changed_mix_wavs':mix_changed,'unchanged_mix_wavs':sorted(k for k in old.keys()&new.keys() if k.endswith('.wav') and old[k]==new[k]),
        'before':before,'after':after}
