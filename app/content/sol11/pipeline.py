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
from .offline import make_plan, Unsupported, REPO
from .roles import ScenarioChoices, StagingChoices
from .catalog import planning_catalog

MODE='bounded_offline_grammar_and_simulated_roles'


class LineEdit(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    before: Annotated[str,Field(min_length=1,max_length=320)]
    after: Annotated[str,Field(min_length=1,max_length=320)]


class Request(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    description: Annotated[str,Field(min_length=8,max_length=400)]
    language: Annotated[str,Field(min_length=2,max_length=32)]='ru'
    seconds: Annotated[int,Field(ge=5,le=60)]=18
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
                   repair_budget=12):
    req=Request.model_validate(req)
    key(project)
    if len(project)>58:
        raise ValueError('project identifier too long')
    if type(revision) is not int or not 1<=revision<=100000:
        raise ValueError('invalid revision')
    # The CLI is for the local operator. Do not mount this directory in a
    # public tenant API: the platform must supply authenticated tenant IDs.
    state=Path(state).absolute()/digest(['sol11-operator',project])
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
        result=await _generate(req,state,out,'sol11-'+project,revision,model,plan_only,repair_budget)
        write(out/'result.json',result)
        return result


async def _generate(req,state,out,name,revision,model,plan_only,repair_budget):
    base=dict(mode=MODE,real_model_calls=0,semantic_quality_confirmed=False,publish_allowed=False)
    problems=invalid(req)
    if problems:
        return dict(base,status='unsupported_capability',limitations=problems)
    try:
        composed=make_plan(req.description,req.seconds)
    except Unsupported as exc:
        return dict(base,status='unsupported_capability',limitations=exc.details)
    if req.line_edit:
        matches=[l for l in composed['lines'] if l['text']==req.line_edit.before]
        if len(matches)!=1:
            return dict(base,status='review_required',limitations=[dict(missing='unique approved line for revision')])
        line=matches[0]
        line['text']=req.line_edit.after
        fragment=next(f for f in composed['outline']['fragments'] if line['id'] in f['approved_line_ids'])
        fragment['action_seconds']=max(fragment['action_seconds'],len(line['text'].split())/2+.7)
    write(out/'composed-plan.json',composed)
    adapter=ScenarioChoices(composed)
    brief={'topic':req.description,'genre':'fiction','duration':'auto',
           'approved_lines':composed['lines'],'cta_position':'end' if req.cta else 'off'}
    if req.cta:
        brief['cta']=req.cta
    scenario=await ScenarioPipeline(state/'scenario',adapter,capability_catalog=planning_catalog()).run(tenant_id='local-operator',project_id=name,
                                           revision=revision,brief=brief,evidence=[])
    write(out/'scenario.json',scenario)
    if scenario['status']!='complete' or not scenario.get('passport',{}).get('handoff_ready'):
        return dict(base,status='review_required',stage='scenario',scenario_status=scenario['status'])
    passport=scenario['passport']
    choices=StagingChoices()
    staging=await StagingPipeline(state/'staging',choices).run(tenant_id='local-operator',project_id=name,
                                                              revision=revision,passport=passport)
    write(out/'staging.json',staging)
    write(out/'roles.json',dict(mode=MODE,scenario=adapter.calls,staging=choices.calls))
    if staging['status']!='planned':
        return dict(base,status='unsupported_capability' if staging['status']=='unsupported' else 'review_required',
                    stage='staging',limitations=staging.get('unsupported',[]))
    inputs=out/'inputs'
    inputs.mkdir(exist_ok=True)
    planfile=inputs/(name+'-plan.json')
    bundlefile=inputs/(name+'-base-bundle.json')
    write(planfile,{k:v for k,v in staging.items() if k!='run'})
    subprocess.run(['node','scripts/sol11/assemble.mjs',str(planfile),str(bundlefile)],cwd=REPO,check=True,timeout=30)
    bundle=read(bundlefile)
    if bundle['status']!='assembled':
        return dict(base,status='unsupported_capability' if bundle['status']=='unsupported' else 'review_required',
                    stage='compiler',limitations=bundle.get('unsupported',[]),compiler=bundle)
    planned=dict(base,stage='assembled',duration_frames=bundle['project']['frames'],
                 duration_seconds=bundle['project']['frames']/bundle['project']['fps'],requested_seconds=req.seconds,
                 role_calls=len(adapter.calls)+len(choices.calls),status='planned')
    if plan_only:
        return planned
    if not model or not Path(model).is_file():
        return dict(planned,status='review_required',stage='audio',limitations=[dict(missing='pinned local Silero weights')])
    from scripts.sol09.demo import build
    media_dir=out/'media'
    try:
        evidence=await build(SimpleNamespace(name=name,inputs=inputs,out=media_dir,state=state/'media',model=Path(model)),
                             revision=revision,music_enabled=req.music,frame_cache=True)
    except (ValueError,RuntimeError,subprocess.SubprocessError,OSError) as exc:
        return dict(planned,status='review_required',stage='media',error=type(exc).__name__,reason=str(exc)[:500])
    from app.content.sol10.pipeline import Film
    from scripts.sol10.rebuild import Rebuild
    film=Film(state/'quality','local-operator',name).load(passport,media_dir)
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
        write(out/'quality.json',quality)
        write(out/'repairs.json',dict(transaction=transaction,rebuild_operations=film.builder.log,
                                     initial=film.assets,final=current))
        replay=await film.inspect(current,transaction['revision'])
        write(out/'cache.json',dict(scenario_calls=adapter.calls,staging_calls=choices.calls,media=evidence,
                                    quality_replay=replay['operations']))
        return dict(planned,status=quality['status'],stage='quality',mp4='result.mp4',
                    issues=len(quality['issues']),blocking=sum(x['severity'] in ('P0','P1') for x in quality['issues'].values()),missing=quality['missing'],
                    publish_allowed=False,semantic_quality_confirmed=False)
    finally:
        film.builder.close()


def read_bytes_json(data):
    return json.loads(data)
