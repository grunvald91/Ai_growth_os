"""Generate a traceable capability inventory; no provider requests."""
from __future__ import annotations
import html
import json
from pathlib import Path
import re
import subprocess

from app.content.sol06.contracts import ROLES as R6
from app.content.sol07.contracts import PLAN_ROLES, LOCAL_ROLES, FACT_ROLES, AUDIT_ROLES, CTA_ROLES
from app.content.sol08.contracts import ROLES as R8, Motion, Capability, Color
from app.content.sol09.contracts import ROLES as R9
from app.content.sol10.engine import BRIEFS
from app.content.sol11.offline import MIN, DISPLAY
from scripts.sol04.voice import VOICES
from app.content.sol09.prosody import EMOTIONS

ROOT=Path(__file__).resolve().parents[2]
BASE='fa2c46362449621d9099d5794e816eb057916672'

# The code-level inventory is deliberately distinguishable from measured results.
STAGES = [
('SOL-01','Renderer feasibility probe','scripts/sol01/scene.mjs','Original fixed scene; not a runtime planner.','fixed scene -> PNG/MP4','Three.js/Chromium/FFmpeg'),
('SOL-02','Typed project and playback','scripts/sol02/project.mjs','Closed actions, resource claims, half-open frame clock; demo project separate.','project schema -> frame states, claims','deterministic compiler'),
('SOL-03','Rig, locomotion, set and physical diagnostics','scripts/sol03/story.mjs','Original story.mjs choreographs one story; actor/motion/sets/geometry reused by SOL-08.','typed endpoints -> articulated geometry and contact trace','analytical IK and gait'),
('SOL-04','Voice and facial performance','scripts/sol04/voice.py','Russian pinned Silero; legacy direction.json and stress map contain fixture text; mouth classes approximate audio, not phonemes.','approved line/voice -> WAV; measured PCM -> face states','Silero local + acoustic envelopes'),
('SOL-05','Sound, score and mixing','scripts/sol05/mix.py','Procedural licensed resources, bounded event catalog; original cues.mjs acceptance clock; mix generalized by SOL-09.','observed event cues + speech -> WAV stems and MP4','procedural/DSP/FFmpeg'),
('SOL-06','Role orchestration','app/content/sol06/engine.py','Typed scoped requests; content-addressed operations and revision guards; live adapter restricted to existing gateway.','role graph / projected context -> validated results and journal','DAG + persistent store'),
('SOL-07','Scenario roles','app/content/sol07/pipeline.py','FixtureAdapter returns prepared outlines/local rows. Real text adapter prepared separately; no neural claim in CI.','Brief -> approved scenario passport','closed contracts + independent checks'),
('SOL-08','Semantic staging','scripts/sol08/compile.mjs','Fixed calibrated geometry, single location and one primitive per atomic action; exact prose table is only a fixture.','passport + scoped staging roles -> SOL-02 project','typed semantic rules + shared renderer'),
('SOL-09','Automatic audio','scripts/sol09/demo.py','FixtureRoles gives synthetic audio choices; local speech/render/mix real; legacy demonstration-name branches are retained for existing tests.','assembled bundle -> measured dialogue, physical effects, MP4','local PCM/DSP/FFmpeg'),
('SOL-10','Independent review and transactional repair','app/content/sol10/pipeline.py','Code checks actual MP4 and components; semantic model not available by default; repair recipes limited, rollback/review_required.','approved and delivered media -> issues, transaction and result','deterministic measurement; optional advisory adapter'),
]
FIXTURE_PATHS={'scripts/sol01/scene.mjs','scripts/sol03/story.mjs','scripts/sol04/direction.json',
               'scripts/sol05/cues.mjs','scripts/sol07/fixtures.py','scripts/sol08/semantic_fixtures.py',
               'scripts/sol08/demo.py','scripts/sol09/fixtures.py','scripts/sol10/controls.py','scripts/sol10/endtoend.py'}
PATTERN=re.compile(r'not-today|courier-cta|doorstep|homecoming|CLAUSES|PARAPHRASES|opening-line|clock-line|closing-line|'
                   r"\b(?:courier|customer|hero-voice)\b|\b(?:frame|f)\s*(?:===|==|>=|<=)\s*\d+|"
                   r"\b(?:name|project)\s*(?:===|==| in )|\bs[1-8]\b")
LIMITATIONS=[
    'Offline syntax covers only complete, bounded Russian clauses. No arbitrary text understanding.',
    'Unknown clauses fail closed; no automatic semantic rewrite or unsupported action imitation.',
    'Single outdoor calibrated set, optional house/car; one instance per prop constructor.',
    'One or two actors; independent reciprocal walking/crowd paths not calibrated.',
    'No pickup of a free/ground parcel, noticing absence, general object manipulation, underwater, flight or destruction.',
    'Look at held parcel, unladen stumble and approach to holder are new universal primitives; verify actual frames before claiming acceptance.',
    '24 fps, 720x1280, voxel; other formats and styles return structured unsupported.',
    'Local Russian speech only. ASR depends on preinstalled local weights; no external ASR required for delivery checks.',
    'Emotion presets and facial labels do not establish perceptual emotion; new approximate smile/embarrassment expressions are unverified semantically.',
    'SOL-09 checkpoints are phase-level for picture; speech/action edits may rerender the whole picture. SOL-10 repairs have scoped executors; not all issues repairable.',
    'No real image/audio/multimodal model transport wired to SOL-10 in this trial; review_required remains mandatory.',
]
ACTIONS={
 'open_gate':('door/car','closed; reachable handle','open','handle, latch'),
 'close_gate':('door/car','open; calibrated stance','closed','handle, latch'),
 'cross_out':('door','inside; open passage','outside','steps'),
 'cross_in':('door','near gate; open','inside','steps'),
 'observe_time':('watch','watch worn by actor','time seen','none'),
 'approach_vehicle':('car','standing; calibrated path','near vehicle','steps'),
 'board_vehicle':('car','near car; open door','seated','seat, cloth'),
 'failed_ignition':('car','seated; power off','power off','key, starter'),
 'react_failure':('car','failed ignition; seated','disappointed','none'),
 'run_carrying':('parcel','held','running','steps, cloth'),
 'trip_on':('curb','running; fixed curb','unstable','obstacle hit'),
 'release_prop':('parcel','held; unstable','in flight','rustle'),
 'catch_prop':('parcel','in flight','held','catch'),
 'regain_balance':('none','unstable','stable','steps if measured'),
 'approach_person':('actor','standing','near recipient','steps'),
 'handover_prop':('parcel, actor','near recipient; held','recipient holds','transfer'),
 'approach_gate':('door','outside; standing','near gate','steps'),
 'stand':('none','standing','idle / speech','speech if approved'),
 'knock_gate':('door','near closed gate','knock','three knuckle impacts'),
 'run_toward_vehicle':('car','standing','running toward vehicle','steps, cloth'),
 'observe_prop':('parcel','held by actor','attention to parcel','none'),
 'withdraw_gate':('door','near gate; standing','outside sweep zone','steps'),
 'clear_threshold':('door','outside open doorway','clear departure path','steps'),
 'approach_holder':('actor, parcel','recipient standing; holder has parcel','near holder','steps'),
}


def roles():
    out=[]
    for phase,mapping in [('SOL-06',R6),('SOL-07-plan',PLAN_ROLES),('SOL-07-local',LOCAL_ROLES),
                          ('SOL-07-fact',FACT_ROLES),('SOL-07-audit',AUDIT_ROLES),('SOL-07-cta',CTA_ROLES),
                          ('SOL-08',R8),('SOL-09',R9)]:
        for name,c in mapping.items():
            out.append(dict(stage=phase,role=name,purpose=c.instruction,input=list(c.context_fields),
                            output=c.output_field,output_schema=getattr(c,'response_schema',None),
                            algorithm=c.model,provider=c.provider,stub=c.provider=='stub',
                            live='SOL-06 LiveModelAdapter; role assignments required' if phase.startswith(('SOL-06','SOL-07')) else
                            'closed role contract; adapter injection; live assignment not yet validated',
                            scope=c.item_scope,timeout=c.timeout_seconds if hasattr(c,'timeout_seconds') else None,
                            limitations='bounded contract; offline role replies are not independent semantic evidence'))
    for role,desc in BRIEFS.items():
        out.append(dict(stage='SOL-10',role=role,purpose=desc,input='one bounded evidence unit',
                        output='findings',algorithm='local measurements + optional semantic opinions',
                        stub=True,live='semantic callback interface; media transport not available in SOL-11',
                        limitations='no real semantic verdict in offline run'))
    return out


def audit(out):
    out.mkdir(parents=True,exist_ok=True)
    inventories=[]
    for folder in [ROOT/'scripts'/f'sol{i:02}' for i in range(1,11)]+[ROOT/'app/content'/f'sol{i:02}' for i in range(6,11)]:
        for path in sorted(folder.glob('*')):
            if path.suffix not in {'.py','.mjs','.json'} or path.name=='package-lock.json':
                continue
            rel=path.relative_to(ROOT).as_posix()
            for n,line in enumerate(path.read_text(encoding='utf-8').splitlines(),1):
                if PATTERN.search(line):
                    inventories.append(dict(path=rel,line=n,source=line[:350],classification=
                        'fixture_or_legacy_demo' if rel in FIXTURE_PATHS or '.test.' in rel or 'test_' in rel else
                        'review_required_runtime_or_mixed'))
    catalog=dict(actors=['sol03_voxel'],wardrobe=list(Color.__args__),locations=['yard','street'],
                 props=list(Capability.__args__),motions=list(Motion.__args__),voices=sorted(VOICES),
                 speech_emotions=list(EMOTIONS),facial_emotions=['neutral','surprised','afraid','disappointed','joyful','embarrassed'],
                 camera=dict(scale=['wide','medium','close'],angles=['front','side','three_quarter'],movement=['fixed','follow']),
                 actions={name:dict(objects=row[0],preconditions=row[1],result=row[2],sounds=row[3],
                     spatial_scope='calibrated SOL-08 constructor/path; exact bounds and collisions via compiler and renderer',
                     limits='single set, typed states, fixed motion minima; no arbitrary trajectory inference') for name,row in ACTIONS.items()})
    matrix=dict(base=BASE,stages=[dict(zip(('stage','purpose','source','fixture_dependency','contract','implementation'),row)) for row in STAGES],
                roles=roles(),catalog=catalog,hardcode_inventory=inventories,limitations=LIMITATIONS,
                inventory_note='Static lexical inventory is a review aid, not a proof of absence of hidden coupling.',
                real_models=dict(status='not_run',source='app/core/config.py and app/content/sol06/providers.py',
                    suggested={'planning':'existing llm_model (kimi-2.7)','independent_text_review':'distinct existing fallback grok-4.7',
                               'bounded_format_tasks':'dispatcher/schema repair model deepseek-v4.1-flash',
                               'image/audio_critics':'select only after verified media capability; currently not configured'},
                    note='Names are configured defaults, not a current provider availability or quality assertion.'))
    (out/'capability-matrix.json').write_text(json.dumps(matrix,ensure_ascii=False,indent=2)+'\n')
    (out/'catalog.json').write_text(json.dumps(catalog,ensure_ascii=False,indent=2)+'\n')
    (out/'roles.json').write_text(json.dumps(matrix['roles'],ensure_ascii=False,indent=2)+'\n')
    (out/'simulators.json').write_text(json.dumps([r for r in matrix['roles'] if r.get('stub')],ensure_ascii=False,indent=2)+'\n')
    esc=lambda x:html.escape(str(x))
    table=lambda rows,fields:'<table><thead><tr>'+''.join('<th>'+esc(k)+'</th>' for k in fields)+'</tr></thead><tbody>'+''.join(
        '<tr>'+''.join('<td>'+esc(row.get(k,''))+'</td>' for k in fields)+'</tr>' for row in rows)+'</tbody></table>'
    body='<h1>SOL-11 capability audit</h1><p>Accepted base: '+BASE+'</p><p>Offline simulations only. Real semantic quality unverified.</p>'
    body+='<h2>SOL-01–10</h2>'+table(matrix['stages'],('stage','purpose','source','fixture_dependency','contract','implementation'))
    body+='<h2>Roles</h2>'+table(matrix['roles'],('stage','role','input','output','algorithm','live','limitations'))
    body+='<h2>Limitations</h2><ul>'+''.join('<li>'+esc(x)+'</li>' for x in LIMITATIONS)+'</ul>'
    body+='<h2>Static hardcoded reference inventory</h2><p>'+esc(matrix['inventory_note'])+'</p>'+table(inventories,('path','line','classification','source'))
    (out/'capabilities.html').write_text('<!doctype html><meta charset="utf-8"><style>body{font:15px system-ui;max-width:1450px;margin:2rem auto;padding:1rem}table{border-collapse:collapse;width:100%;margin-bottom:2rem}th,td{text-align:left;vertical-align:top;padding:.45rem;border:1px solid #ccc;overflow-wrap:anywhere}th{background:#e8eef4}tr:nth-child(even){background:#f5f7fa}</style>'+body+'\n')


if __name__=='__main__':
    import sys
    audit(Path(sys.argv[1]))
