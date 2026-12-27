"""Human-labeled synthetic role answers. No production text parser or prepared SOL-02 project."""
from copy import deepcopy
from app.content.sol07.contracts import Brief
from scripts.sol07.fixtures import case, entity, line, courier

PARAPHRASES=('Курьер задевает носком бордюр.',
             'Курьер цепляется носком за бордюр.',
             'Носок ботинка курьера упирается в бордюр.')
COMPOUND='Курьер задевает носком бордюр и делает сальто.'
def phrased(text,name):
    def make():
        c=courier();c['name']=name
        c['outline']['fragments'][1]['event']=text
        c['local']['s2']['event']['action']=text
        c['local']['s2']['scene']['action']=text
        return c
    return make

def courier_cta():
    c=courier()
    c['name']='courier-cta'
    c['brief'].update(cta_position='middle',cta='Подпишись, чтобы узнать больше.')
    return c


def homecoming():
    brief=Brief(topic='Мужчина возвращается домой и сверяется с часами')
    es=[entity('porch','location','Двор у входа'),entity('visitor','actor','Мужчина'),
        entity('oak-entry','prop','Дверь входная'),entity('timepiece','prop','Наручные часы')]
    return case('homecoming',brief,es,{'visitor':'на улице','oak-entry':'закрыта','timepiece':'09:00'},[
        ('porch','Мужчина вернулся домой','Мужчина поднимает запястье и проверяет время','Видит девять часов',{'visitor':'сверился с часами'},2.5,[line('s1',1,'Уже девять.',speaker='visitor')],[],'Спокойно'),
        ('porch','Пора возвращаться домой','Мужчина направляется к входной двери','Подошёл к порогу',{'visitor':'перед дверью'},2,[],[],'Спокойно'),
        ('porch','Вход закрыт','Мужчина открывает входную дверь за ручку','Проём свободен',{'oak-entry':'открыта'},2,[],[],'Спокойно'),
        ('porch','Проём открыт','Мужчина переступает порог внутрь дома','Мужчина внутри',{'visitor':'в помещении'},2,[],[],'Спокойно'),
        ('porch','Мужчина оказался в помещении','Мужчина останавливается в прихожей','Спокойно стоит внутри',{'visitor':'стоит в помещении'},1.5,[],[],'Спокойно'),
    ])

def homecoming_inside_close():
    c=homecoming()
    c['name']='homecoming-inside-close'
    action='Мужчина закрывает за собой входную дверь'
    f=c['outline']['fragments'][-1]
    row=c['local'][f['id']]
    f['event']=action
    for part in ('event','scene'):
        row[part]['action']=action
        row[part]['result']='Дверь закрыта, мужчина остался внутри'
    for states in (f['after'],row['event']['after'],row['scene']['after']):
        next(state for state in states if state['object_id']=='oak-entry')['value']='закрыта'
    return c


# Explicit fixture labels. Exact phrases only here, never in the compiler. An
# unrecognized fixture is reported as an unsupported atom, not a guessed action.
CLAUSES={
 'Герой открывает дверь и выходит':('open_gate','cross_out'),
 'Герой закрывает дверь и смотрит на часы':('close_gate','observe_time'),
 'Герой бежит к машине, открывает дверцу и садится':('approach_vehicle','open_gate','board_vehicle','close_gate'),
 'Герой поворачивает ключ; стартер крутится, но двигатель не запускается':('failed_ignition',),
 'Герой опускает плечи и кладёт ладонь на лицо':('react_failure',),
 'Курьер прижимает посылку и стартует':('run_carrying',),
 'Курьер ускоряется и задевает носком бордюр':('trip_on',),
 **{t:('trip_on',) for t in PARAPHRASES},
 COMPOUND:('trip_on','unsupported'),
 'Посылка вылетает из рук, курьер тянется вперёд':('release_prop',),
 'Курьер ловит коробку обеими руками до касания земли':('catch_prop','regain_balance'),
 'Курьер подходит к получателю и передаёт коробку':('approach_person','handover_prop'),
 'Мужчина поднимает запястье и проверяет время':('observe_time',),
 'Мужчина направляется к входной двери':('approach_gate',),
 'Мужчина открывает входную дверь за ручку':('open_gate',),
 'Мужчина переступает порог внутрь дома':('cross_in',),
 'Мужчина останавливается в прихожей':('stand',),
 'Мужчина закрывает за собой входную дверь':('close_gate',),
 'Курьер с коробкой подходит к входной двери':('approach_gate',),
 'Курьер стучит в закрытую дверь':('knock_gate',),
 'Получатель открывает входную дверь':('open_gate',),
 'Получатель выходит, курьер подходит к нему':('cross_out','approach_person'),
 'Курьер передаёт коробку и выдыхает с облегчением':('handover_prop',),
}
MOTIONS={'open_gate':'open','close_gate':'close','cross_out':'exit','cross_in':'enter','observe_time':'watch',
 'approach_vehicle':'approach_car','board_vehicle':'board','failed_ignition':'start_fail','react_failure':'react',
 'run_carrying':'carry_run','trip_on':'trip','release_prop':'release','catch_prop':'catch','regain_balance':'recover',
 'approach_person':'approach_recipient','handover_prop':'transfer','approach_gate':'approach_gate','stand':'stand','knock_gate':'knock'}
def atom(id,ch,v):return {'entity_id':id,'channel':ch,'value':v}
def contact(kind,a,t):return {'kind':kind,'actor_id':a,'target_id':t}
def read_states(rows,ctx):
    a=ctx['entity_ids']['actors'][0];actors=ctx['entity_ids']['actors'];caps=ctx['capabilities']
    out=[]
    for row in rows:
        oid,val=row['object_id'],row['value']
        kind=caps.get(oid,'actor')
        if kind=='actor':
            values={
                'в доме':{'zone':'inside'},'во дворе':{'zone':'outside'},'увидел время':{'attention':'time_seen'},
                'за рулём':{'zone':'in_vehicle','posture':'seated'},'понимает неудачу':{'posture':'seated'},
                'расстроен':{'reaction':'disappointed'},'стоит':{'zone':'outside','posture':'standing','activity':'idle'},
                'бежит':{'activity':'running'},'спотыкается':{'activity':'tripping','balance':'unstable'},
                'тянется':{'activity':'reaching'},'удерживает равновесие':{'activity':'recovered','balance':'stable'},
                'у двери':{'zone':'near_recipient'},'держит посылку':{'activity':'holding','zone':'near_recipient'},
                'держит коробку во дворе':{'activity':'holding','zone':'outside'},
                'на улице':{'zone':'outside'},'сверился с часами':{'attention':'time_seen'},
                'перед дверью':{'zone':'near_gate'},'в помещении':{'zone':'inside'},'стоит в помещении':{'zone':'inside','activity':'idle'},
            }[val]
        elif kind=='door':values={'openness':{'закрыта':'closed','открыта':'open'}[val]}
        elif kind=='car':values={'openness':'closed','power':'off','ignition':'failed' if val=='двигатель не запустился' else 'idle'}
        elif kind=='watch':values={'clock':val,'wearer':a}
        elif kind=='parcel':
            values={'в руках курьера':{'holder':a,'grip':'held'},'в воздухе':{'holder':'none','grip':'in_flight'},
                    'в руках получателя':{'holder':actors[1],'grip':'transferred'}}[val]
        else:values={'fixed':'true'}
        out.extend(atom(oid,k,v) for k,v in values.items())
    return out

def semantic_reply(ctx):
    f=ctx['fragment'];fid=f['id'];event=f['event']['action']
    lead=ctx['entity_ids']['actors'][0];r=next(iter(ctx['entity_ids']['actors'][1:]),None)
    cap={v:k for k,v in ctx['capabilities'].items()}
    clauses=CLAUSES.get(event,('unsupported',))
    result=[]
    for i,typ in enumerate(clauses):
        a=r if (event=='Получатель открывает входную дверь' or
                event=='Получатель выходит, курьер подходит к нему' and typ=='cross_out') else lead
        kind={'open_gate':'car' if 'approach_vehicle' in clauses else 'door',
            'close_gate':'car' if 'board_vehicle' in clauses else 'door','cross_out':'door','cross_in':'door',
            'observe_time':'watch','knock_gate':'door','approach_gate':'door','approach_vehicle':'car','board_vehicle':'car',
            'failed_ignition':'car','react_failure':'car','run_carrying':'parcel','trip_on':'curb',
            'release_prop':'parcel','catch_prop':'parcel','handover_prop':'parcel'}.get(typ)
        t=r if typ=='approach_person' else cap.get(kind)
        receiver=r if typ in ('approach_person','handover_prop') else None
        P=lambda ch,v:atom(a,ch,v)
        O=lambda ch,v:atom(t,ch,v)
        C=lambda k,actor=a:contact(k,actor,t)
        stand=P('posture','standing')
        # Manually labeled semantic effects and contacts (checked by independent JS rules).
        pre,eff,contacts={
          'open_gate':lambda:([O('openness','closed')],[O('openness','open')],[C('handle')]),
          'close_gate':lambda:([O('openness','open')],[O('openness','closed')],[C('handle')]),
          'cross_out':lambda:([stand,O('openness','open'),P('zone','inside')],[P('zone','outside'),P('activity','idle')],[]),
          'cross_in':lambda:([stand,O('openness','open'),P('zone','near_gate')],[P('zone','inside'),P('activity','idle')],[]),
          'observe_time':lambda:([O('wearer',a)],[P('attention','time_seen')],[]),
          'knock_gate':lambda:([stand,P('zone','near_gate'),O('openness','closed')],[],[C('knuckle')]),
          'approach_gate':lambda:([stand,P('zone','outside')],[P('zone','near_gate'),P('activity','idle')],[]),
          'approach_vehicle':lambda:([stand],[P('zone','near_vehicle'),P('activity','idle')],[]),
          'board_vehicle':lambda:([stand,P('zone','near_vehicle'),O('openness','open')],[P('zone','in_vehicle'),P('posture','seated')],[C('seat')]),
          'failed_ignition':lambda:([P('posture','seated'),P('zone','in_vehicle'),O('power','off')],[O('ignition','failed'),O('power','off')],[C('ignition'),C('steering')]),
          'react_failure':lambda:([P('posture','seated'),O('ignition','failed')],[P('reaction','disappointed')],[contact('face',a,a)]),
          'run_carrying':lambda:([stand,O('holder',a),O('grip','held')],[P('activity','running')],[C('grasp_both')]),
          'trip_on':lambda:([stand,P('activity','running'),O('fixed','true')],[P('activity','tripping'),P('balance','unstable')],[C('foot_obstacle')]),
          'release_prop':lambda:([P('balance','unstable'),O('holder',a),O('grip','held')],[O('holder','none'),O('grip','in_flight'),P('activity','reaching')],[]),
          'catch_prop':lambda:([O('holder','none'),O('grip','in_flight')],[O('holder',a),O('grip','held')],[C('catch_both')]),
          'stand':lambda:([stand],[P('activity','idle')],[]),
          'regain_balance':lambda:([P('balance','unstable')],[P('balance','stable'),P('activity','recovered')],[]),
          'approach_person':lambda:([stand],[P('zone','near_recipient'),P('activity','idle')],[]),
          'handover_prop':lambda:([P('zone','near_recipient'),O('holder',a),O('grip','held')],[O('holder',r),O('grip','transferred'),atom(r,'activity','holding')],[C('shared_grip'),C('shared_grip',r)]),
          'unsupported':lambda:([],[],[]),
        }[typ]()
        result.append({'action_id':f'{fid}-atom-{i+1}','source_fragment_id':fid,'actor_id':a,'action_type':typ,
            'target_id':t,'receiver_id':receiver,'preconditions':pre,'expected_effects':eff,'contacts':contacts,
            'dependencies':[result[-1]['action_id']] if result else [],'required':True,
            'description':'сальто' if typ=='unsupported' and event==COMPOUND else event if typ=='unsupported' else typ})
    return {'before':read_states(f['event']['before'],ctx),'after':read_states(f['event']['after'],ctx),'actions':result}

def audit_reply(ctx,sem):
    # The critic sees the text separately and checks coverage, including unsupported
    # clauses. This is a deterministic fixture oracle, NOT independent model quality.
    expected=CLAUSES.get(ctx['fragment']['event']['action'],('unsupported',))
    actual=[a['action_type'] for a in sem['actions']]
    complete=tuple(actual)==expected and all(a['required'] for a in sem['actions'])
    return {'complete':complete,'covered_action_ids':[a['action_id'] for a in sem['actions']] if complete else [],
            'omissions':[] if complete else ['Missing or altered source clause in fixture coverage']}
