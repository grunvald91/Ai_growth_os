"""Bounded duration policy. Speech estimates are explicitly not measured WAV."""
from .offline import MIN
from app.content.sol07.verify import speech_seconds

FINAL_HOLD=.5

def propose(plan, requested, cta=''):
    by_id={l['id']:l for l in plan['lines']}
    bounds=[]
    for a,f in zip(plan['actions'],plan['outline']['fragments'],strict=True):
        physical=MIN[a['action_type']]
        if a['action_type']=='knock_gate':
            physical=max(physical,(a.get('repeat_count') or 3)*.65)
        speech=sum(speech_seconds(dict(text=by_id[l]['text'],pace='normal',pauses=[])) for l in f['approved_line_ids'])
        low=max(physical,speech+.35 if speech else 0)
        # Bounded variation of natural action pace. Only a visibly stationary
        # facial/speech or watch action may use an additional reaction pause.
        pause=.9 if a['action_type'] in ('stand','observe_time','observe_prop') else 0.
        high=max(low,physical*1.35+pause,speech+.85 if speech else 0)
        bounds.append(dict(fragment=f['id'],physical_minimum=physical,speech_estimated=speech,
                           emotional_pause_max=pause,minimum=low,maximum=high))
    cta_est=speech_seconds(dict(text=cta,pace='normal',pauses=[])) if cta else 0
    lo=sum(x['minimum'] for x in bounds)+FINAL_HOLD+cta_est
    hi=sum(x['maximum'] for x in bounds)+FINAL_HOLD+cta_est
    recommended=(lo+hi)/2
    target=recommended if requested=='auto' else requested
    selected=min(hi,max(lo,target))
    ratio=0 if requested=='auto' else abs(selected-target)/target
    result=dict(requested=requested,minimum_seconds=round(lo,3),maximum_seconds=round(hi,3),
                recommended_seconds=round(recommended,3),selected_seconds=round(selected,3),
                estimated_deviation=ratio,transition_and_terminal_seconds=FINAL_HOLD,
                cta_estimated_seconds=cta_est,fragments=bounds,speech_measurement='preliminary_estimate',
                status='achievable' if ratio<=.10 else 'duration_unachievable')
    if ratio>.10:
        result['reason']='Requested duration is outside calibrated pace / meaningful reaction bounds; no filler or unnatural acceleration'
        return result
    fraction=(selected-lo)/(hi-lo) if hi>lo else 0
    for f,b in zip(plan['outline']['fragments'],bounds,strict=True):
        f['action_seconds']=round(b['minimum']+(b['maximum']-b['minimum'])*fraction,3)
    return result

def verify_actual(report,seconds,*,measured):
    deviation=0 if report['requested']=='auto' else abs(seconds-report['requested'])/report['requested']
    return dict(report,actual_seconds=seconds,actual_deviation=deviation,
                speech_measurement='decoded_wav' if measured else 'compiled_estimate',
                status='achievable' if deviation<=.10 else 'duration_unachievable')
