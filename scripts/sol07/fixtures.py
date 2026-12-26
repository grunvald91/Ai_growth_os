"""HAND-AUTHORED synthetic adapter replies. Not neural model generation.

Four acceptance cases plus deliberately corrupted replies; the actual executor,
validation, caching, critic feedback path and output assembly run in Actions.
"""
from __future__ import annotations

from copy import deepcopy
import json

from app.content.sol07.contracts import Brief
from app.content.sol07.verify import UNCERTAIN_TEXT


def entity(oid,kind,name):
    return {'id':oid,'kind':kind,'name':name,'identity':name}


def source(sid,url,quote):
    return {'id':sid,'url':url,'claim':quote}


def fact(fid,claim,src):
    return {'id':fid,'claim':claim,'verdict':'supported','reference_id':src['id'],'evidence_quote':src['claim']}


def line(fid,index,text,*,speaker='narrator',lid=None,facts=(),answer=False,emotion='спокойствие',gesture='',react=''):
    return {'id':lid or fid+'-line-'+str(index),'speaker':speaker,'addressee':None,
            'kind':'narrator' if speaker=='narrator' else 'character','text':text,
            'emotion':emotion,'intensity':45,'pace':'normal','stress':[],'pauses':[],
            'gesture':gesture,'listener_reaction':react,'facts':list(facts),'reveals_answer':answer}


def states(vals):
    return [{'object_id':oid,'value':value} for oid,value in vals.items()]


PHASES=['opening','cause','development','key','resolution']
ROLES=['HOOK','CLUE','TENSION','REVEAL','PAYOFF']


def case(name,brief,entities,start,events,*,sources=(),facts=(),answers=()):
    """events: (location, cause, action, result, state changes, seconds, spoken rows, sounds, reaction)."""
    fragments=[]
    beats=[]
    local={}
    current=dict(start)
    for i,(location,cause,action,result,changes,seconds,lines,sounds,reaction) in enumerate(events):
        fid='s'+str(i+1)
        before=states(current)
        current.update(changes)
        after=states(current)
        objects=list(current)
        approved={r.id for r in brief.approved_lines}
        fact_ids=list(dict.fromkeys(x for l in lines for x in l['facts']))
        f={'id':fid,'phase':PHASES[i],'location':location,'objects':objects,'event':action,
           'before':before,'after':after,'facts':fact_ids,'approved_line_ids':[x['id'] for x in lines if x['id'] in approved],
           'action_seconds':float(seconds)}
        fragments.append(f)
        beat={'fragment_id':fid,'role':ROLES[i],'first_second':action[:160] if i==0 else '',
              'open_question':brief.subject if i<3 else '',
              'tension':cause,'payoff':result,'reveals_answer':i==3}
        beats.append(beat)
        event={'fragment_id':fid,'cause':cause,'action':action,'result':result,'before':before,'after':after,
               'objects':objects,'facts':fact_ids,'action_seconds':float(seconds)}
        dialogue={'fragment_id':fid,'lines':lines}
        actors=[x['id'] for x in entities if x['kind']=='actor' and x['id'] in objects]
        scene={'fragment_id':fid,'scene_id':fid,'speech_ids':[x['id'] for x in lines],'location':location,
               'participants':actors,'objects':objects,'before':before,'action':action,'result':result,
               'after':after,'reaction':reaction,'seconds':float(seconds),'sound_events':sounds}
        local[fid]={'event':event,'beat':beat,'dialogue':dialogue,'scene':scene,'review':{'fragment_id':fid,'issues':[],'speech_checks':[]}}
    outline={'main_idea':brief.subject,'entities':entities,'fragments':fragments}
    research={'question':brief.subject,'status':'supported' if answers else 'unverified',
              'facts':list(facts),'answer_fact_ids':list(answers),'limitation':'' if answers else UNCERTAIN_TEXT}
    return {'name':name,'brief':brief.model_dump(),'sources':list(sources),'research':research,
            'outline':outline,'dramaturgy':{'beats':beats},'local':local}


def not_today():
    brief=Brief(topic='Ну только не сегодня…',source_script='Герой выходит из дома, замечает время, бежит к машине. Она не заводится.',
        approved_lines=[{'id':'opening-line','speaker':'narrator','text':'В тот день он ещё не знал, что опоздает…'},
                        {'id':'clock-line','speaker':'hero-voice','text':'Чёрт, уже девять!'},
                        {'id':'closing-line','speaker':'hero-voice','text':'Ну только не сегодня…'}])
    es=[entity('yard','location','Двор и автомобиль'),entity('hero-voice','actor','Герой'),
        entity('door','prop','Дверь дома'),entity('watch','prop','Часы'),entity('car','prop','Автомобиль')]
    return case('not-today',brief,es,{'hero-voice':'в доме','door':'закрыта','watch':'09:00','car':'припаркован, двигатель выключен'},[
      ('yard','Герой выходит из дома','Герой открывает дверь и выходит','Герой во дворе',{'hero-voice':'во дворе','door':'открыта'},3.8,[line('s1',1,brief.approved_lines[0].text,lid='opening-line')],['скрип двери'],'Спокоен'),
      ('yard','Время подходит к девяти','Герой закрывает дверь и смотрит на часы','Замечает опоздание',{'door':'закрыта','hero-voice':'увидел время'},3,[line('s2',1,brief.approved_lines[1].text,speaker='hero-voice',lid='clock-line',emotion='тревога',gesture='поднять запястье')],['щелчок двери'],'Встревожен'),
      ('yard','Нужно успеть','Герой бежит к машине, открывает дверцу и садится','Герой за рулём',{'hero-voice':'за рулём','car':'дверца закрыта, двигатель выключен'},4,[],['шаги','дверца'],'Спешит'),
      ('yard','Герой пытается уехать','Герой поворачивает ключ; стартер крутится, но двигатель не запускается','Машина остаётся неподвижной',{'car':'двигатель не запустился','hero-voice':'понимает неудачу'},3,[],['стартер глохнет'],'Потрясён'),
      ('yard','Запуск не удался','Герой опускает плечи и кладёт ладонь на лицо','Герой смиряется с задержкой',{'hero-voice':'расстроен'},3,[line('s5',1,brief.approved_lines[2].text,speaker='hero-voice',lid='closing-line',emotion='досада')],['вздох'],'Досада'),
    ])


def courier(duration='auto'):
    brief=Brief(topic='Курьер торопится доставить посылку, спотыкается, но успевает её поймать',duration=duration)
    es=[entity('street','location','Тротуар'),entity('courier','actor','Курьер в синей куртке'),
        entity('parcel','prop','Коробка'),entity('curb','prop','Бордюр'),entity('customer','actor','Получатель')]
    return case('courier',brief,es,{'courier':'стоит','parcel':'в руках курьера','curb':'неподвижен','customer':'у двери'},[
      ('street','Пора доставлять','Курьер прижимает посылку и стартует','Начинает бег',{'courier':'бежит'},2,[line('s1',1,'Успею!',speaker='courier',emotion='решимость')],['шаги'],'Решимость'),
      ('street','Впереди бордюр','Курьер ускоряется и задевает носком бордюр','Теряет равновесие',{'courier':'спотыкается'},2,[],['удар носка'],'Испуг'),
      ('street','Руки разжимаются','Посылка вылетает из рук, курьер тянется вперёд','Коробка в воздухе',{'courier':'тянется','parcel':'в воздухе'},2,[],['шорох картона'],'Испуг'),
      ('street','Коробка падает','Курьер ловит коробку обеими руками до касания земли','Посылка спасена',{'courier':'удерживает равновесие','parcel':'в руках курьера'},2,[],['хлопок ладоней'],'Облегчение'),
      ('street','Посылка цела','Курьер подходит к получателю и передаёт коробку','Доставка завершена',{'courier':'у двери','parcel':'в руках получателя','customer':'держит посылку'},3,[line('s5',1,'Всё целое!',speaker='courier',emotion='радость')],['шаги'],'Улыбка'),
    ])


def bottle():
    # Short verified excerpts, copied from identified public sources; not model-created.
    src1=source('delft','https://repository.tudelft.nl/file/File_cb3fae26-f133-410e-a172-a913ce2986bf#page=14',
                'The base is formed in a petaloid structure of 5 feet that prevents deformation and allows the bottle to stand upright')
    src2=source('patent','https://patentimages.storage.googleapis.com/98/21/2c/030710c23eb8c9/AU684126B2.pdf#page=10',
                'a plurality of at least three (preferably five) feet evenly disposed around the longitudinal axis of the bottle')
    fs=[fact('f1','Пять выступов помогают донышку сохранять форму и бутылке стоять на опоре.',src1),
        fact('f2','В этом патенте предусмотрено не менее трёх опор, предпочтительно пять.',src2)]
    brief=Brief(topic='Почему у пластиковой бутылки газировки пять выступов на дне?',genre='information',duration=30,cta_position='middle',cta='Подпишись, чтобы узнать больше.')
    es=[entity('table','location','Демонстрационный стол'),entity('bottle','prop','Прозрачная бутылка газировки'),
        entity('model','prop','Условная модель дна'),entity('surface','prop','Ровная опорная поверхность')]
    return case('bottle',brief,es,{'bottle':'на боку','model':'не показана','surface':'неподвижна'},[
      ('table','Зритель видит необычную форму','Бутылка поворачивается дном к зрителю; видны пять выступов','Деталь замечена',{'bottle':'дном к зрителю'},3,[line('s1',1,'Зачем бутылке эти пять ножек?')],['лёгкое вращение'],'Интерес'),
      ('table','Нужно проверить назначение','Бутылка устанавливается на стол; выделяются точки контакта','Пять точек замечены',{'bottle':'на столе'},3,[],[],'Ожидание'),
      ('table','Демонстрация требует сравнения','Рядом появляется условная модель гладкого дна, над ней знак вопроса','Готово сравнение',{'model':'гладкая модель рядом'},3,[],[],'Интрига'),
      ('table','Внутри бутылки действует давление','Условная модель показывает нагрузку изнутри; пять выступов бутылки остаются на опорной поверхности','Виден принцип устойчивой опоры, а не точное моделирование прочности',{'model':'показана схема нагрузки'},10,[line('s4',1,fs[0]['claim'],facts=['f1'],answer=True),line('s4',2,fs[1]['claim'],facts=['f2'],answer=True)],[],'Разгадка'),
      ('table','Ответ уже показан','Возврат к нижней части бутылки: выделяются все пять точек контакта','Наглядное завершение',{'bottle':'на столе, пять контактов выделены'},2,[],[],'Удовлетворение'),
    ],sources=[src1,src2],facts=fs,answers=['f1','f2'])


def traffic():
    src1=source('nmm','https://nationalmotormuseum.org.uk/help-centre/motoring-firsts/when-were-the-first-driving-tests-introduced/',
                'The keep left rule did not become law in Britain until the increase in horse traffic made some sort of enforcement essential.')
    src2=source('sweden','https://onlinepubs.trb.org/Onlinepubs/hrr/1968/234/234.pdf#page=34',
                'Sweden on September 3, 1967, when that country, a nation of 8 million people and 2 million motor vehicles, changed from left-hand to right-hand traffic.')
    src3=source('coordination','https://onlinepubs.trb.org/Onlinepubs/hrr/1968/234/234.pdf#page=34',
                'International traffic developments were cited as rendering closer coordination of traffic regulations a necessity.')
    fs=[fact('f1','В Британии правило держаться левой стороны стало законом с ростом конного движения.',src1),
        fact('f2','В 1967 году Швеция перешла с левостороннего движения на правостороннее.',src2),
        fact('f3','При переходе Швеции ссылались на необходимость согласования правил международного движения.',src3)]
    brief=Brief(topic='Почему в одних странах правостороннее движение, а в других левостороннее?',genre='information',duration=60,cta_position='middle')
    es=[entity('board','location','Условная карта дорог'),entity('roads','prop','Два одинаковых дорожных макета'),
        entity('cars','prop','Две пары машин'),entity('history','prop','Исторические надписи')]
    return case('traffic',brief,es,{'roads':'два пустых макета','cars':'у начала дорог','history':'скрыты'},[
      ('board','Есть два противоположных правила','Две пары машин едут по зеркальным полосам двух макетов','Различие заметно',{'cars':'едут по зеркальным полосам'},4,[line('s1',1,'Почему машины едут по разным сторонам?')],[],'Интерес'),
      ('board','Зритель ещё не знает историю','Машины останавливаются на двух макетах; стрелки показывают зеркальные направления полос','Сравнение готово',{'cars':'остановлены'},4,[],[],'Интрига'),
      ('board','Предстоит сравнить происхождение и сохранение','На макетах рядом с автомобилями появляются силуэты старых конных повозок и исторические шкалы','Вопрос о прошлом открыт',{'history':'пустые шкалы'},3,[],[],'Ожидание'),
      ('board','У каждой системы есть история','На шкалах показаны конное движение в Британии и переход Швеции в 1967 году; машины на соседних макетах согласуют полосы у условной границы','Различаются историческое закрепление правила и необходимость согласования при переходе',{'history':'исторические примеры и согласование правил показаны','cars':'на своих полосах'},15,[line('s4',1,fs[0]['claim'],facts=['f1'],answer=True),line('s4',2,fs[1]['claim'],facts=['f2'],answer=True),line('s4',3,fs[2]['claim'],facts=['f3'],answer=True)],[],'Разгадка'),
      ('board','Ответ уже раскрыт','Две пары машин разъезжаются по своим правилам без столкновения','Две согласованные системы в сравнении',{'cars':'разъехались'},4,[],[],'Ясность'),
    ],sources=[src1,src2,src3],facts=fs,answers=['f1','f2','f3'])


def no_sources():
    c=bottle()
    c['name']='missing-sources'
    c['sources']=[]
    c['research']={'question':c['brief']['topic'],'status':'unverified','facts':[], 'answer_fact_ids':[], 'limitation':UNCERTAIN_TEXT}
    c['outline']['fragments'][3]['facts']=[]
    c['local']['s4']['event']['facts']=[]
    c['local']['s4']['dialogue']['lines']=[line('s4',1,UNCERTAIN_TEXT)]
    c['local']['s4']['scene']['speech_ids']=['s4-line-1']
    action='Модель дна остаётся условной; рядом появляется знак вопроса.'
    result='Причина не подтверждена.'
    c['outline']['fragments'][3]['event']=action
    c['local']['s4']['event'].update(action=action,result=result)
    c['local']['s4']['scene'].update(action=action,result=result)
    c['dramaturgy']['beats'][3]['payoff']=result
    c['local']['s4']['beat']['payoff']=result
    for side in ('after',):
        for row in c['local']['s4']['event'][side]:
            if row['object_id']=='model': row['value']='модель и знак вопроса'
        c['local']['s4']['scene'][side]=deepcopy(c['local']['s4']['event'][side])
        c['outline']['fragments'][3][side]=deepcopy(c['local']['s4']['event'][side])
    for name in ('event','scene'):
        for side in ('before','after'):
            for row in c['local']['s5'][name][side]:
                if row['object_id']=='model': row['value']='модель и знак вопроса'
    for side in ('before','after'):
        c['outline']['fragments'][4][side]=deepcopy(c['local']['s5']['event'][side])
    return c


class FixtureAdapter:
    """Synthetic boundary: records exact roles, scope, repair, and model metadata."""
    def __init__(self,case,defects=(),*,persistent=False):
        self.case=deepcopy(case)
        self.defects=set(defects)
        self.persistent=persistent
        self.calls=[]

    async def __call__(self,role,payload):
        ctx=payload['context']
        field=role.output_field
        fid=payload['scope_id']
        self.calls.append((role.role,field,fid,bool(ctx.get('feedback'))))
        # Synthetic independent task responses consume the real request; no model claim.
        if field=='fact_check':
            claim=ctx['candidate']['claim']
            bad='солнечн' in claim.casefold()
            value={'fact_id':fid,'verdict':'insufficient' if bad else 'supported',
                   'conclusion':'Цитата о форме и опоре.' if bad else claim,
                   'explanation':'Цитата не подтверждает защиту от света.' if bad else 'Подготовленный контрольный ответ имитатора.'}
        elif field=='cta_review':
            # Prepared stub, not a semantic classifier. Tests provide explicit
            # independent adverse verdicts and assert the actual request contents.
            value={k:{'verdict':'clear','explanation':'Подготовленный контрольный ответ имитатора.'}
                   for k in ('facts','premises','early_reveal','repeats_answer','consistency')}
        elif field=='topic_review':
            matched=ctx['topic']==self.case['brief']['topic']
            functions=[]
            for i,f in enumerate(ctx['sequence_actual']):
                stalled='Повтор вопроса без нового наблюдения' in f['beat']['tension']
                functions.append({'fragment_id':f['id'],'function':['intrigue','observation','development','climax','resolution'][i],
                                  'advances':not stalled,'gain':f['beat']['tension']})
            value={'verdict':'matching' if matched else 'mismatch','explanation':'Синтетическое сравнение темы.',
                   'functions':functions,'causal_demonstration':True,'issues':[]}
        elif field=='boundary_review':
            left,right=ctx['left'],ctx['right']
            contradiction='коробка разбилась' in left['scene']['result'].casefold()
            value={'left_id':left['id'],'right_id':right['id'],'verdict':'contradicted' if contradiction else 'consistent',
                   'explanation':'Контрольное сравнение соседних сцен.','issues':[]}
            if contradiction:
                value['issues'].append({'fragment_id':left['id'],'agent':'director','code':'contradiction',
                    'severity':'blocking','message':'Коробка поймана и цела в событии, но режиссёр утверждает, что разбилась; далее успешная доставка.'})
        elif field in ('research','outline','dramaturgy'):
            value=deepcopy(self.case[field])
        else:
            value=deepcopy(self.case['local'][fid][field])
        if field=='outline':
            accepted={x['id'] for x in (ctx.get('research') or {}).get('facts',[])}
            for fragment in value['fragments']:
                fragment['facts']=[x for x in fragment['facts'] if x in accepted]
        if field=='event':
            value['facts']=ctx['fragment']['facts']
            value['action_seconds']=ctx['fragment']['action_seconds']
        if field=='dialogue':
            accepted={x['id'] for x in ctx.get('facts',[])}
            value['lines']=[x for x in value['lines'] if set(x['facts'])<=accepted]
        repair=bool(ctx.get('feedback')) and not self.persistent
        if not repair:
            if 'fabricated_source' in self.defects and field=='research':
                value['facts'][0]['evidence_quote']='invented quotation'
            if 'semantic_mismatch' in self.defects and field=='research':
                false=deepcopy(value['facts'][0])
                false.update(id='f-sun',claim='Пять выступов защищают бутылку от солнечного света.')
                value['facts'].append(false)
                value['answer_fact_ids'].append('f-sun')
            if fid=='s4' and field=='scene' and 'broken_parcel' in self.defects:
                value['result']+=' Но коробка разбилась.'
            if fid=='s2' and field=='dialogue' and 'false_question' in self.defects:
                value['lines']=[line(fid,1,'Почему выступы защищают бутылку от солнечного света?')]
            if fid=='s2' and field=='beat' and 'empty_fragment' in self.defects:
                value['tension']='Повтор вопроса без нового наблюдения'
            if fid=='s2' and field=='scene' and 'scene_duration' in self.defects:
                value['seconds']=30.0
            if fid=='s2' and field=='dialogue' and 'pause_duration' in self.defects:
                speech=line(fid,1,' '.join(['Слово']*22))
                speech['pace']='slow'
                speech['pauses']=[{'after_word':i,'ms':2000} for i in range(1,7)]
                value['lines']=[speech]
            if fid=='s2' and field=='scene' and 'missing_action' in self.defects:
                value['action']='Статичное окружение.'
            if fid=='s2' and field=='event' and 'contradiction' in self.defects:
                value['before'][0]['value']='невозможное состояние'
            if fid=='s2' and field=='dialogue' and 'long_line' in self.defects:
                value['lines']=[line(fid,1,'Слово '*30)]
            if fid=='s2' and field=='dialogue' and 'unverified_fact' in self.defects:
                value['lines']=[line(fid,1,'Это выдуманный факт.')]
            if fid=='s2' and field=='dialogue' and 'early_reveal' in self.defects:
                value['lines']=[line(fid,1,self.case['research']['facts'][0]['claim'],facts=['f1'],answer=True)]
            if fid=='s2' and field=='dialogue' and 'approved_line' in self.defects:
                value['lines'][0]['text']='Изменённая реплика.'
            if fid=='s2' and field=='scene' and 'unknown_object' in self.defects:
                value['objects'].append('invented')
        if field=='event' and repair and any(x['code']=='duration' for x in ctx.get('feedback',[])):
            value['action_seconds']=2.0
        if field=='review':
            dialogue=next(iter(payload['dependencies'][fid+'.dialogue_writer'].values()))
            checks=[]
            if self.case['brief']['genre']=='information':
                for l in dialogue['lines']:
                    bad='солнечн' in l['text'].casefold()
                    question=l['text'].endswith('?')
                    kind='unsupported_premise' if bad else 'question_with_claim' if question and l['facts'] else 'open_question' if question else 'non_factual' if l['text']==UNCERTAIN_TEXT else 'statement'
                    verdict='insufficient' if bad or (not question and not l['facts'] and l['text']!=UNCERTAIN_TEXT) else 'not_factual' if (question and not l['facts']) or l['text']==UNCERTAIN_TEXT else 'supported'
                    checks.append({'line_id':l['id'],'kind':kind,'verdict':verdict,'fact_ids':l['facts'],'explanation':'Синтетическая проверка реплики.'})
            value['speech_checks']=checks
        if field=='review' and fid=='s2':
            scene=next(iter(payload['dependencies'][fid+'.director'].values()))
            if scene['action']=='Статичное окружение.':
                value['issues'].append({'fragment_id':fid,'agent':'director','code':'missing_action',
                                         'severity':'blocking','message':'Нет наблюдаемого действия, вместо него окружение.'})
            if 'style' in self.defects:
                value['issues'].append({'fragment_id':fid,'agent':'director','code':'style',
                                         'severity':'advisory','message':'Можно сделать описание лаконичнее.'})
        # The imitated director follows the actual incoming dialogue (not its fixture),
        # except intentional scene faults. This exercises dependency invalidation.
        if field=='scene':
            dialogue=next(iter(payload['dependencies'][fid+'.dialogue_writer'].values()))
            value['speech_ids']=[l['id'] for l in dialogue['lines']]
        return {'model':role.model,'provider':role.provider,'output':json.dumps({field:value},ensure_ascii=False)}
