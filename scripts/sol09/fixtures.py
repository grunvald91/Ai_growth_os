"""Approved synthetic scenario inputs. The general SOL-07 and SOL-08 engines assemble them."""
from app.content.sol07.contracts import Brief
from app.content.sol08.pipeline import Pipeline
from scripts.sol07.fixtures import case, entity, line
from scripts.sol08.demo import SyntheticRoles, source, write


def doorstep():
    brief=Brief(topic='Курьер доставляет коробку, стучит в дверь и успевает передать посылку', genre='fiction')
    es=[entity('yard','location','Двор у дома'), entity('courier','actor','Курьер'),
        entity('customer','actor','Получатель'), entity('entry-door','prop','Входная дверь'),
        entity('parcel','prop','Коробка')]
    return case('doorstep',brief,es,
        {'courier':'на улице','customer':'в доме','entry-door':'закрыта','parcel':'в руках курьера'},[
        ('yard','Доставка по адресу','Курьер с коробкой подходит к входной двери','Курьер у порога',
         {'courier':'перед дверью'},2,[],['шаги'],'Сосредоточенность'),
        ('yard','Дверь закрыта','Курьер стучит в закрытую дверь','Получатель слышит стук',
         {},1.6,[],['стук'],'Ожидание'),
        ('yard','Получатель услышал стук','Получатель открывает входную дверь','Дверь открыта',
         {'entry-door':'открыта'},2,[],['щелчок ручки'],'Внимание'),
        ('yard','Проём свободен','Получатель выходит, курьер подходит к нему','Оба готовы к передаче',
         {'customer':'во дворе','courier':'у двери'},3.2,[],['шаги'],'Ожидание'),
        ('yard','Посылку ждут','Курьер передаёт коробку и выдыхает с облегчением','Коробка у получателя',
         {'customer':'держит коробку во дворе','parcel':'в руках получателя'},2.5,
         [line('s5',1,'Успел!',speaker='courier',emotion='облегчение'),
          line('s5',2,'Спасибо!',speaker='customer',emotion='радость')],['шорох картона'],'Облегчение'),
    ])


async def stage_inputs(state,out):
    for name in ('doorstep',):
        _,passport=await source(state/'story',doorstep)
        plan=await Pipeline(state/'staging',SyntheticRoles()).run(tenant_id='public-fixture',project_id=name,
            revision=1,passport=passport)
        if plan['status']!='planned':
            raise ValueError(f'{name}: staging returned {plan["status"]}')
        write(out/(name+'-plan.json'),{k:v for k,v in plan.items() if k!='run'})
