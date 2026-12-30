"""Private operator CLI integration. No HTTP endpoint or public tenant selection."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from app.content.sol06.store import digest, key
from app.content.checkpoint_io import atomic_write, DirectoryLock
from app.content.sol07.pipeline import ScenarioPipeline
from app.content.sol08.pipeline import Pipeline as StagingPipeline
from .offline import make_plan, Unsupported
from .roles import ScenarioChoices, StagingChoices
from .catalog import planning_catalog
from .intent import audit, blocked
from .duration import propose, verify_actual
from .modes import Execution
from .handoff import assemble_staging

MODE='bounded_offline_grammar_and_simulated_roles'


class LineEdit(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    before: Annotated[str,Field(min_length=1,max_length=320)]
    after: Annotated[str,Field(min_length=1,max_length=320)]
    line_id: str | None=None


class Request(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    description: Annotated[str,Field(min_length=8,max_length=400)]
    language: Annotated[str,Field(min_length=2,max_length=32)]='ru'
    seconds: Annotated[int,Field(ge=5,le=60)] | Literal['auto']=18
    aspect: Annotated[str,Field(min_length=3,max_length=12)]='9:16'
    music: bool=False
    cta: Annotated[str,Field(max_length=180)]=''
    style: Annotated[str,Field(min_length=1,max_length=64)]='voxel'
    line_edit: LineEdit | None=None


def write(path,value):
    atomic_write(path.parent,path,json.dumps(value,ensure_ascii=False,indent=2).encode()+b'\n')


def read(path):
    return json.loads(path.read_bytes())


def invalid(req):
    limitations=[]
    for field,expected in [('language','ru'),('aspect','9:16'),('style','voxel')]:
        if getattr(req,field)!=expected:
            limitations.append(dict(missing=field,requested=getattr(req,field),supported=[expected]))
    return limitations


async def generate(req, *, state, out, project, revision=1, model=None, plan_only=False,
                   repair_budget=12, execution=None):
    req=Request.model_validate(req)
    execution=execution or Execution()
    if execution.mode=='live':
        raise ValueError('Live source analysis is not accepted; use separately authorized experimental entry point')
    key(project)
    if len(project)>58:
        raise ValueError('project identifier too long')
    if type(revision) is not int or not 1<=revision<=100000:
        raise ValueError('invalid revision')
    # The CLI is for the local operator. Do not mount this directory in a
    # public tenant API: the platform must supply authenticated tenant IDs.
    namespace=['sol11-operator',project]
    if execution.mode!='offline':
        namespace.extend([execution.mode,execution.assignments])
    state=Path(state).absolute()/digest(namespace)
    out=Path(out).absolute()
    state.mkdir(parents=True,exist_ok=True)
    out.mkdir(parents=True,exist_ok=True)
    with DirectoryLock(state/'sol11.lock'):
        receipt=state/'request.json'
        old=read(receipt) if receipt.exists() else None
        if old and (revision<old['revision'] or revision==old['revision'] and old['request']!=req.model_dump()):
            raise ValueError('immutable request revision; use a new revision for edits')
        write(receipt,dict(revision=revision,request=req.model_dump()))
        write(out/'request.json',req.model_dump())
        result=await _generate(req,state,out,'sol11-'+project,revision,model,plan_only,repair_budget,execution)
        write(out/'result.json',result)
        return result


async def _generate(req,state,out,name,revision,model,plan_only,repair_budget,execution):
    base=dict(mode=MODE,executor_mode=execution.mode,real_model_calls=0 if not execution.adapters else None,semantic_quality_confirmed=False,publish_allowed=False)
    problems=invalid(req)
    if problems:
        return dict(base,status='unsupported_capability',limitations=problems)
    try:
        composed=make_plan(req.description,req.seconds)
    except Unsupported as exc:
        report=blocked(req.description,exc.details)
        write(out/'meaning.json',report)
        return dict(base,status=report['status'],limitations=exc.details)
    approved_edit=None
    if req.line_edit:
        matches=[l for l in composed['lines'] if l['text']==req.line_edit.before and (req.line_edit.line_id is None or l['id']==req.line_edit.line_id)]
        if len(matches)!=1:
            return dict(base,status='clarification_required',limitations=[dict(missing='unique approved line for revision')])
        line=matches[0]
        approved_edit=dict(id=line['id'],before=req.line_edit.before,after=req.line_edit.after)
        line['text']=req.line_edit.after
        fragment=next(f for f in composed['outline']['fragments'] if line['id'] in f['approved_line_ids'])
        fragment['action_seconds']=max(fragment['action_seconds'],len(line['text'].split())/2+.7)
    duration=propose(composed,req.seconds,req.cta)
    write(out/'duration.json',duration)
    write(out/'composed-plan.json',composed)
    if duration['status']!='achievable':
        write(out/'meaning.json',blocked(req.description,[dict(status='unresolved',clause=req.description,missing='duration')]))
        return dict(base,status='duration_unachievable',stage='duration',duration=duration)
    adapter,scenario_assignment=execution.select('scenario',ScenarioChoices(composed))
    brief={'topic':req.description,'genre':'fiction','duration':'auto',
           'approved_lines':composed['lines'],'cta_position':'end' if req.cta else 'off'}
    if req.cta:
        brief['cta']=req.cta
    line_ids={l['id'] for l in composed['lines']}
    directions={a['source_fragment_id']+'-line':a['emotion'] for a in composed['actions']
                if a['source_fragment_id']+'-line' in line_ids}
    catalog={**planning_catalog(),'source_line_directions':directions}
    scenario=await ScenarioPipeline(state/'scenario',adapter,assignments=scenario_assignment,capability_catalog=catalog).run(tenant_id='local-operator',project_id=name,
                                           revision=revision,brief=brief,evidence=[])
    write(out/'scenario.json',scenario)
    if scenario['status']!='complete' or not scenario.get('passport',{}).get('handoff_ready'):
        return dict(base,status='review_required',stage='scenario',scenario_status=scenario['status'])
    passport=scenario['passport']
    choices,staging_assignment=execution.select('staging',StagingChoices())
    staging=await StagingPipeline(state/'staging',choices,assignments=staging_assignment).run(tenant_id='local-operator',project_id=name,
                                                              revision=revision,passport=passport)
    write(out/'staging.json',staging)
    write(out/'roles.json',dict(mode=MODE,scenario=getattr(adapter,'calls',[]),staging=getattr(choices,'calls',[])))
    if staging['status']!='planned':
        return dict(base,status='unsupported_capability' if staging['status']=='unsupported' else 'review_required',
                    stage='staging',limitations=staging.get('unsupported',[]))
    meaning=audit(req.description,staging,approved_edit)
    write(out/'meaning.json',meaning)
    if meaning['status']!='fulfilled':
        return dict(base,status=meaning['status'],stage='meaning',limitations=meaning['errors'])
    inputs=out/'inputs'
    bundle=assemble_staging(staging,meaning,inputs,name)
    if bundle['status']!='assembled':
        return dict(base,status='unsupported_capability' if bundle['status']=='unsupported' else 'review_required',
                    stage='compiler',limitations=bundle.get('unsupported',[]),compiler=bundle)
    planned=dict(base,stage='assembled',duration_frames=bundle['project']['frames'],
                 duration_seconds=bundle['project']['frames']/bundle['project']['fps'],requested_seconds=req.seconds,
                 role_calls=len(getattr(adapter,'calls',[]))+len(getattr(choices,'calls',[])),status='planned')
    duration=verify_actual(duration,planned['duration_seconds'],measured=False)
    write(out/'duration.json',duration)
    if duration['status']!='achievable':
        return dict(planned,status='duration_unachievable',stage='duration',duration=duration)
    if plan_only:
        return planned
    return await deliver_media(state=state,out=out,name=name,inputs=inputs,passport=passport,
        revision=revision,model=model,music_enabled=req.music,duration=duration,planned=planned,
        execution=execution,repair_budget=repair_budget,
        role_logs=dict(scenario_calls=getattr(adapter,'calls',[]),staging_calls=getattr(choices,'calls',[])))


async def deliver_media(*,state,out,name,inputs,passport,revision,model,music_enabled,
                        duration,planned,execution,repair_budget=12,role_logs=None):
    """Existing local SOL-09 -> SOL-10 path, also exercised by mock live handoff.

    Only private, approved compiled inputs; live media roles are not enabled.
    """
    if execution.mode=='live':
        raise ValueError('live media generation is not authorized by text trial')
    if not model or not Path(model).is_file():
        return dict(planned,status='review_required',stage='audio',limitations=[dict(missing='pinned local Silero weights')])
    from scripts.sol09.demo import build
    media_dir=out/'media'
    try:
        evidence=await build(SimpleNamespace(name=name,inputs=inputs,out=media_dir,state=state/'media',model=Path(model)),
                             revision=revision,music_enabled=music_enabled,frame_cache=True,execution=execution)
    except (ValueError,RuntimeError,subprocess.SubprocessError,OSError) as exc:
        return dict(planned,status='review_required',stage='media',error=type(exc).__name__,reason=str(exc)[:500])
    # The final delivered project may be extended by measured WAV scheduling.
    # Inspect the actual master duration before accepting it for review.
    from app.content.sol10.pipeline import Film
    from scripts.sol10.rebuild import Rebuild
    quality_adapter,quality_assignment=execution.select('quality',None)
    semantic=None
    if quality_adapter is not None:
        if not isinstance(quality_assignment,dict) or set(quality_assignment)!={'model'} or not quality_assignment['model']:
            raise ValueError('simulated quality model assignment required')
        semantic=('stub',quality_assignment['model'],quality_adapter)
    film=Film(state/'quality','local-operator',name,semantic=semantic).load(passport,media_dir)
    film.builder=Rebuild(film,media_dir,model)
    try:
        repair_revision=revision*100
        session=film.root/('repair-'+str(repair_revision)+'.json')
        if not session.exists():
            initial=await film.inspect(film.assets,repair_revision)
            write(out/'quality-before.json',initial)
        transaction,quality=await film.repair(film.assets,{},repair_revision,budget=repair_budget)
        current=read_bytes_json(film.read(transaction['head']))
        final=film.read(read_bytes_json(film.read(current['container']))['sha256'])
        (out/'result.mp4').write_bytes(final)
        actual_seconds=float(subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=duration','-of','default=noprint_wrappers=1:nokey=1',str(out/'result.mp4')],text=True).strip())
        duration=verify_actual(duration,actual_seconds,measured=True)
        measured=read(media_dir/'dialogue/speech-timeline.json')['lines']
        duration['speech_lines_measured']=[dict(line_id=l['lineId'],seconds=(l['endSample']-l['startSample'])/48000) for l in measured]
        duration['speech_total_measured_seconds']=sum(x['seconds'] for x in duration['speech_lines_measured'])
        write(out/'duration.json',duration)
        write(out/'quality.json',quality)
        write(out/'repairs.json',dict(transaction=transaction,rebuild_operations=film.builder.log,
                                     initial=film.assets,final=current))
        replay=await film.inspect(current,transaction['revision'])
        write(out/'cache.json',dict(role_logs or {},media=evidence,quality_replay=replay['operations']))
        return dict(planned,actual_duration_seconds=actual_seconds,status=quality['status'] if duration['status']=='achievable' else 'duration_unachievable',stage='quality',mp4='result.mp4',
                    issues=len(quality['issues']),blocking=sum(x['severity'] in ('P0','P1') for x in quality['issues'].values()),missing=quality['missing'],
                    publish_allowed=False,semantic_quality_confirmed=False)
    finally:
        film.builder.close()


def read_bytes_json(data):
    return json.loads(data)
