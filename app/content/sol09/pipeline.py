"""Independent scoped SOL-06 checkpoints for sound decisions."""
from pathlib import Path
from dataclasses import replace

from app.content.sol06.contracts import ContractViolation
from app.content.sol06.engine import Orchestrator, Step
from app.content.sol06.store import encode
from app.content.sol08.pipeline import Projection
from .contracts import ROLES
from .prosody import approved_emotion


class Domain:
    version='sol09-v1'

    async def prepare(self,doc,steps,roles):
        if len(encode(doc))>195000:
            raise ValueError('Audio request exceeds bounded role snapshot')
        return doc['world'],Projection(doc),{}

    def accept(self,role,value,step,context,dependencies):
        if not isinstance(value,dict) or set(value)!={role.output_field}:
            raise ContractViolation('forbidden_output')
        field=role.output_field
        result=role.result_model.model_validate(value[field]).model_dump()
        if field=='voice' and result['voice'] not in context['available']:
            raise ContractViolation('scope_mismatch')
        if (field=='effect' and result['asset'] not in context['catalog'] or
                field=='music' and result['theme'] not in context['catalog']):
            raise ContractViolation('scope_mismatch')
        if field=='atmosphere' and result['profile']!=context['profile']:
            raise ContractViolation('scope_mismatch')
        if field=='performance':
            cue = context['cue']
            intent = approved_emotion(cue['emotion'])
            if (any(i > cue['word_count'] for i in result['emphasis']) or
                    result['emotion'] not in context['voice']['emotions'] or
                    intent is not None and result['emotion'] != intent):
                raise ContractViolation('scope_mismatch')
        if field=='edit' and result['policy']=='settled_tail' and not context['boundaries']['settled_terminal']:
            raise ContractViolation('scope_mismatch')
        return {field:result}


class Pipeline:
    def __init__(self,root,adapter,*,assignments=None):
        roles=ROLES
        if assignments is not None:
            if set(assignments)!=set(ROLES):
                raise ValueError('explicit audio model assignment required for all roles')
            roles={k:replace(v,provider=assignments[k][0],model=assignments[k][1]) for k,v in ROLES.items()}
        self.engine=Orchestrator(Path(root)/'sol09-decisions',adapter,roles,max_parallel=4,domain=Domain())

    async def run(self,*,tenant,project,revision,tasks):
        ids={scope:[] for scope in ('character','object','scene')}
        steps=[]
        context={}
        for name,role,item,row in tasks:
            scope=ROLES[role].item_scope
            if scope!='project':
                ids[scope].append(item)
            steps.append(Step(name,role,item))
            context[name]=row
        return await self.engine.run(tenant_id=tenant,project_id=project,revision=revision,
            passport={'world':{'ids':{scope:list(dict.fromkeys(rows)) for scope,rows in ids.items()}},
                      'contexts':context},steps=steps,inputs={})
