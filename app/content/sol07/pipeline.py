"""Scenario-only staged DAGs, run by SOL-06; no new model transport or queue."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from uuid import UUID

import httpx

from app.content.sol06.engine import Orchestrator, Step
from app.content.sol06.store import ProjectStore, StaleRevision, encode
from app.content.whiteboard.contracts import WhiteboardRequest
from app.content.whiteboard.science import retrieved_references
from .contracts import Brief, Source, PLAN_ROLES, LOCAL_ROLES, FACT_ROLES, AUDIT_ROLES, CTA_ROLES
from .domain import ScenarioDomain, supported, verify_semantics, transitions
from .verify import verify, verify_audits, cta_context, verify_cta, NEUTRAL_CTA

MAX_CORRECTIONS=2
ALL_ROLES=set(PLAN_ROLES)|set(LOCAL_ROLES)|set(FACT_ROLES)|set(AUDIT_ROLES)|set(CTA_ROLES)
CHECKERS={'qa_story',*FACT_ROLES,*AUDIT_ROLES,*CTA_ROLES}


async def collect_evidence(brief, product_id):
    """Use existing bounded ServGo source discovery, not URLs invented by a model."""
    if (brief.genre!='information' and not brief.research_fiction) or len(brief.subject)<8:
        return []
    request=WhiteboardRequest(product_id=product_id,topic=brief.subject,
                              source_script=brief.source_script,reference_materials=brief.references,
                              science_mode='scientific')
    try:
        return await retrieved_references(request)
    except (httpx.HTTPError,TimeoutError):
        return []


def role_set(defaults, assignments):
    result={}
    for name,cfg in defaults.items():
        assignment=assignments.get(name)
        if assignment is not None:
            cfg=replace(cfg,provider=assignment[0],model=assignment[1])
        result[name]=cfg
    return result


def unwrap(result,step):
    return next(iter(result['results'][step].values()))


def local_graph(outline):
    graph=[]
    for f in outline['fragments']:
        fid=f['id']
        ids={role:fid+'.'+role for role in LOCAL_ROLES}
        for role,parents in (
            ('screenwriter',()),('dramaturge',('screenwriter',)),
            ('dialogue_writer',('screenwriter','dramaturge')),
            ('director',('screenwriter','dramaturge','dialogue_writer')),
            ('qa_story',('screenwriter','dramaturge','dialogue_writer','director')),
        ):
            graph.append(Step(ids[role],role,fid,tuple(ids[k] for k in parents)))
    return graph


def collect_rows(run,outline):
    return {f['id']:{cfg.output_field:unwrap(run,f['id']+'.'+role)
                     for role,cfg in LOCAL_ROLES.items()}
            for f in outline['fragments']}


class ScenarioPipeline:
    def __init__(self,root,adapter,*,assignments=None,max_parallel=3,evidence_loader=collect_evidence,capability_catalog=None):
        self.root=Path(root)
        self.adapter=adapter
        self.assignments=dict(assignments or {})
        if set(self.assignments)-ALL_ROLES:
            raise ValueError('unknown scenario model assignment')
        # In live mode the independent critic cannot share an author model.
        if self.assignments:
            if set(self.assignments)!=ALL_ROLES:
                raise ValueError('explicit model assignment required for all scenario roles')
            if any(self.assignments[c][1]==self.assignments[a][1] for c in CHECKERS for a in ALL_ROLES-CHECKERS):
                raise ValueError('independent critic model required')
        self.evidence_loader=evidence_loader
        self.max_parallel=max_parallel
        self.capability_catalog=capability_catalog
        def scoped_roles(roles):
            configured=role_set(roles,self.assignments)
            if self.capability_catalog is not None:
                for name,cfg in configured.items():
                    if name in ('screenwriter','director'):
                        configured[name]=replace(cfg,context_fields=(*cfg.context_fields,'capability_catalog'),
                            version=cfg.version+'-catalog',
                            instruction=cfg.instruction+' Учитывай каталог движка: не изображай неподдерживаемые действия другим действием; не меняй смысл истории.')
                    elif name=='dialogue_writer' and 'source_line_directions' in self.capability_catalog:
                        configured[name]=replace(cfg,context_fields=(*cfg.context_fields,'source_line_directions'),
                            version=cfg.version+'-source-direction',
                            instruction=cfg.instruction+' Для утверждённой реплики скопируй авторскую эмоцию из source_line_directions; не выводи её из произносимых слов. Интонацию и голос реализует отдельный режиссёр речи SOL-09.')
            return configured
        self._engines={phase:Orchestrator(self.root/('sol07-'+phase),self.adapter,
            scoped_roles(roles),max_parallel=max_parallel,domain=ScenarioDomain())
            for phase,roles in (('research',{'researcher':PLAN_ROLES['researcher']}),('facts',FACT_ROLES),
                                ('plan',PLAN_ROLES),('fragments',LOCAL_ROLES),('audit',AUDIT_ROLES),('cta',CTA_ROLES))}

    def engine(self,phase,roles):
        return self._engines[phase]

    def resolve_operation(self,phase,**kwargs):
        return self._engines[phase].resolve_operation(**kwargs)

    async def run(self,*,tenant_id,project_id,revision,brief,evidence=None):
        """Tenant and project are authenticated host IDs; evidence is a trusted host snapshot.
        Use run_claimed_task at the production authorization boundary. No model or user
        payload may select either identity or the source loader.
        """
        brief=Brief.model_validate(brief)
        if type(revision) is not int or not 1<=revision<=715827882:
            raise ValueError('invalid scenario revision')
        control=ProjectStore(self.root/'sol07-control',tenant_id,project_id)
        with control.lock():
            return await self._run(tenant_id,project_id,revision,brief,evidence)

    async def _run(self,tenant,project,revision,brief,evidence):
        ident=dict(tenant_id=tenant,project_id=project)
        plan_store=ProjectStore(self.root/'sol07-plan',tenant,project)
        prior=plan_store.read()
        if revision<prior['revision']:
            raise StaleRevision('older scenario revision')
        old=prior.get('passport',{})
        if not old:
            old=ProjectStore(self.root/'sol07-research',tenant,project).read().get('passport',{})
        data=brief.model_dump()
        if revision==prior['revision'] and old.get('brief')!=data:
            raise StaleRevision('scenario revision cannot change in place')
        old_brief=old.get('brief',{})
        research_required=brief.genre=='information' or brief.research_fiction
        if not research_required:
            sources=[]
        elif evidence is not None:
            sources=evidence
        elif (old.get('phase') in ('plan','research') and (old_brief.get('genre')=='information' or old_brief.get('research_fiction'))
              and all(old_brief.get(k)==data[k] for k in ('topic','source_script','references'))):
            sources=old['evidence']
        else:
            # Authorization boundary supplies product UUID for actual lookup.
            # Unsupported or absent sources yield a truthful limited script, no retry loop.
            try:
                product_id=UUID(tenant)
            except ValueError:
                raise ValueError('use authorized product UUID or explicit trusted source snapshot') from None
            sources=await self.evidence_loader(brief,product_id)
        sources=[Source.model_validate(s).model_dump() for s in sources]
        if len(sources)>5:
            raise ValueError('too many sources')
        research=None
        raw_research=None
        fact_checks={}
        evidence_warnings=[]
        research_results={}
        research_steps={}
        if research_required:
            researched=await self.engine('research',PLAN_ROLES).run(**ident,revision=revision,
                passport={'phase':'research','brief':data,'evidence':sources},
                steps=[Step('researcher','researcher',project)],inputs={})
            if researched['status']!='complete':
                return {'status':'partial','stage':'research','planning':researched,'passport':None}
            raw_research=unwrap(researched,'researcher')
            research_results.update(researched['results'])
            research_steps.update(researched['steps'])
            candidates=list(supported(raw_research))
            if candidates:
                checked=await self.engine('facts',FACT_ROLES).run(**ident,revision=revision,
                    passport={'phase':'facts','brief':data,'evidence':sources,'research':raw_research},
                    steps=[Step('fact.'+x,'fact_checker',x) for x in candidates],inputs={})
                research_results.update(checked['results'])
                research_steps.update(checked['steps'])
                if checked['status']!='complete':
                    return {'status':'partial','stage':'facts','planning':{'results':research_results,'steps':research_steps},'passport':None}
                fact_checks={x:unwrap(checked,'fact.'+x) for x in candidates}
            research,evidence_warnings=verify_semantics(raw_research,fact_checks)
        # Excluded claims are retained for audit only, not supplied to the creative team.
        usable={**research,'facts':list(supported(research).values())} if research else None
        plan_doc={'phase':'plan','brief':data,'evidence':sources,'research':usable}
        if self.capability_catalog is not None:plan_doc['capability_catalog']=self.capability_catalog
        plan=[Step('screenwriter','screenwriter',project),
              Step('dramaturge','dramaturge',project,('screenwriter',))]
        planned=await self.engine('plan',PLAN_ROLES).run(**ident,revision=revision,passport=plan_doc,steps=plan,inputs={})
        planned['results']={**research_results,**planned['results']}
        planned['steps']={**research_steps,**planned['steps']}
        if planned['status']!='complete':
            return {'status':'partial','stage':'plan','planning':planned,'passport':None}
        outline=unwrap(planned,'screenwriter')
        dramaturgy=unwrap(planned,'dramaturge')
        base_doc={'phase':'fragments','brief':data,'outline':outline,'dramaturgy':dramaturgy,'research':usable}
        if self.capability_catalog is not None:base_doc['capability_catalog']=self.capability_catalog
        # Round revisions reserve exactly 3 ordinary SOL-06 revisions per user edit.
        # The saved snapshot is the repair ledger, so a process restart never replays
        # an already completed round or forgets its previous feedback.
        first=(revision-1)*3+1
        store=ProjectStore(self.root/'sol07-fragments',tenant,project)
        saved=store.read()
        if saved['revision']>first+MAX_CORRECTIONS:
            raise StaleRevision('older scenario fragment revision')
        round_no=max(0,saved['revision']-first)
        feedback={}
        corrections=[]
        if saved['revision']>=first:
            snapshot=saved['passport']
            if any(snapshot.get(k)!=v for k,v in base_doc.items()):
                raise StaleRevision('scenario plan changed within a revision')
            feedback=snapshot['feedback']
            corrections=snapshot['corrections']
        run=None
        while round_no<=MAX_CORRECTIONS:
            doc={**base_doc,'feedback':feedback,'corrections':corrections}
            graph=local_graph(outline)
            run=await self.engine('fragments',LOCAL_ROLES).run(**ident,revision=first+round_no,
                       passport=doc,steps=graph,inputs={})
            if run['status']!='complete':
                # Unknown provider results and all technical limits remain protected by SOL-06.
                return {'status':'partial','stage':'fragments','planning':planned,'fragments':run,
                        'corrections':corrections,'passport':None}
            rows=collect_rows(run,outline)
            issues,timeline,total=verify(brief,outline,dramaturgy,usable,rows)
            audit_graph=[Step('topic','topic_checker',project)]
            audit_graph.extend(Step('boundary.'+f['id'],'boundary_checker',f['id']) for f in outline['fragments'][1:])
            audit=await self.engine('audit',AUDIT_ROLES).run(**ident,revision=first+round_no,
                passport={'phase':'audit','brief':data,'outline':outline,'dramaturgy':dramaturgy,
                          'research':usable,'rows':rows},steps=audit_graph,inputs={})
            if audit['status']!='complete':
                return {'status':'partial','stage':'audit','planning':planned,'fragments':run,'audit':audit,
                        'corrections':corrections,'passport':None}
            topic_review=unwrap(audit,'topic')
            boundaries=[unwrap(audit,s.id) for s in audit_graph[1:]]
            issues.extend(verify_audits(brief,outline,usable,topic_review,boundaries))
            issues=list({(x['fragment_id'],x['agent'],x['code'],x['message']):x for x in issues}.values())
            blocking=[x for x in issues if x['severity']=='blocking']
            if not blocking or round_no==MAX_CORRECTIONS or topic_review['verdict']!='matching':
                break
            # Only the responsible role's own fragment receives a changed request.
            # Transitive consumers of a changed result can run again; siblings stay cached.
            per={}
            previous={(x['fragment_id'],x['agent'],x['code'],x['message'])
                      for correction in corrections for x in correction['issues']}
            scheduled=[]
            for x in blocking:
                signature=(x['fragment_id'],x['agent'],x['code'],x['message'])
                if x['agent']=='owner' or signature in previous:
                    continue
                per.setdefault(x['fragment_id'],{}).setdefault(x['agent'],[]).append(x)
                scheduled.append(x)
            if not scheduled:
                break
            feedback={fid:{agent:list(items) for agent,items in agents.items()}
                      for fid,agents in feedback.items()}
            for fid,agents in per.items():
                for agent,items in agents.items():
                    feedback.setdefault(fid,{})[agent]=[
                        {'round':round_no+1,'code':x['code'],'message':x['message']}
                        for x in items[:8]]
            next_corrections=corrections+[{'round':round_no+1,'issues':scheduled,
                                      'targets':{fid:sorted(agents) for fid,agents in per.items()}}]
            if len(encode(next_corrections))>60_000:
                break
            corrections=next_corrections
            round_no+=1
        # CTA does not participate in author feedback or trigger a creative
        # repair round. Check the final actual sequence, not a preliminary draft.
        cta=cta_context(brief,outline,timeline)
        cta_run=None
        cta_review=None
        cta_audit={'mode':'off'}
        if cta is not None:
            cta_audit={'mode':'neutral_template' if cta['text'] in NEUTRAL_CTA else 'independent',
                       'context':cta}
            if cta['text'] not in NEUTRAL_CTA:
                cta_run=await self.engine('cta',CTA_ROLES).run(**ident,revision=revision,
                    passport={'phase':'cta','brief':data,'outline':outline,'dramaturgy':dramaturgy,
                              'research':usable,'rows':rows,'cta':cta},
                    steps=[Step('cta','cta_checker',project)],inputs={})
                if cta_run['status']=='complete':
                    cta_review=unwrap(cta_run,'cta')
                cta_audit.update(status=cta_run['status'],review=cta_review)
            else:
                cta_audit['status']='complete'
        issues.extend(verify_cta(cta,usable,rows,cta_review))
        blocking=[x for x in issues if x['severity']=='blocking']
        spoken=[]
        mapping=[]
        for t in timeline:
            if t['kind']=='cta':
                spoken.append(t['text'])
                mapping.append({**t,'speaker':'narrator','speech':t['text'],'action':'Продолжение предыдущего действия; без разгадки.'})
                continue
            row=rows[t['fragment_id']]
            scene=row['scene']
            lines=row['dialogue']['lines']
            spoken.extend(x['text'] for x in lines)
            mapping.append({**t,'speech':lines,'action':scene['action'],'result':scene['result']})
        from copy import deepcopy
        effective_outline=deepcopy(outline)
        for f in effective_outline['fragments']:
            f['action_seconds']=rows[f['id']]['event']['action_seconds']
        state_changes={fid:transitions(r['scene']['before'],r['scene']['after']) for fid,r in rows.items()}
        passport={'schema':'servgo-sol07-scenario-v2','topic':brief.subject,'genre':brief.genre,
                  'main_idea':outline['main_idea'],'sources':sources,
                  'research':research or {'status':'skipped'},'fact_checks':fact_checks,'evidence_warnings':evidence_warnings,
                  'outline':effective_outline,'initial_outline':outline,'dramaturgy':dramaturgy,
                  'topic_review':topic_review,'boundary_reviews':boundaries,'state_changes':state_changes,
                  'cta_audit':cta_audit,
                  'fragments':rows,'objects':outline['entities'],'timeline':timeline,
                  'speech_action':mapping,'voiceover_text':'\n'.join(spoken),
                  'narrator_text':'\n'.join((t['text'] if t['kind']=='cta' else x['text'])
                     for t in timeline for x in ([{}] if t['kind']=='cta' else rows[t['fragment_id']]['dialogue']['lines'])
                     if t['kind']=='cta' or x['kind']=='narrator'),
                  'character_lines':[x for f in outline['fragments'] for x in rows[f['id']]['dialogue']['lines'] if x['kind']=='character'],
                  'duration_mode':brief.duration,'estimated_seconds':total,'timing_status':'preliminary_sol09_pending',
                  'duration_fit':'content_driven' if brief.duration=='auto' else (
                    'over_target' if total>brief.duration else 'shorter_than_target' if total<brief.duration*.9 else 'near_target'),
                  'issues':issues,'corrections':corrections,
                  'handoff_ready':not blocking,'target':'SOL-08 (semantic requirements only; SOL-02 geometry not compiled)'}
        return {'status':'complete' if not blocking else 'needs_review','stage':'scenario',
                'planning':planned,'fragments':run,'audit':audit,'cta_check':cta_run,'passport':passport}


async def run_claimed_task(task,*,product_id,runner,revision,brief):
    """The same authorized, already-claimed Task identity as SOL-06, no queue registration."""
    from app.models.domain import Task,TaskStatus
    from app.content.sol06.job import ASSIGNED_ROLE
    if not isinstance(task,Task) or not isinstance(product_id,UUID) or task.product_id!=product_id:
        raise PermissionError('Task not found in authorized product')
    if task.assigned_agent!=ASSIGNED_ROLE or task.status!=TaskStatus.RUNNING or not isinstance(task.id,UUID):
        raise ValueError('Expected existing SOL-06 claimed task')
    return await runner.run(tenant_id=str(product_id),project_id=str(task.id),revision=revision,brief=brief)
