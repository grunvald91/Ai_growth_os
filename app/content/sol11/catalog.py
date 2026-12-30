"""Machine-readable calibrated engine inventory; used by audit and role projections."""
from pathlib import Path
import ast
from app.content.sol08.contracts import Motion, Capability, Color
from app.content.sol09.prosody import EMOTIONS

ROOT=Path(__file__).resolve().parents[3]
ACTIONS={
 'open_gate':('door/car','closed; reachable handle','open','handle, latch'),
 'close_gate':('door/car','open; calibrated stance','closed','handle, latch'),
 'cross_out':('door','inside; open passage','outside','steps'),
 'cross_in':('door','near gate; open','inside','steps'),
 'observe_time':('watch','watch worn by actor','time seen; approved clock update persists from event','none'),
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
 'knock_gate':('door','near closed gate','knock','one to five approved, measured knuckle impacts; default three'),
 'run_toward_vehicle':('car','standing','running toward vehicle','steps, cloth'),
 'observe_prop':('parcel','held by actor','attention to parcel','none'),
 'withdraw_gate':('door','near gate; standing','outside sweep zone','steps'),
 'clear_threshold':('door','outside open doorway','clear departure path','steps'),
 'approach_holder':('actor, parcel','recipient standing; holder has parcel','near holder','steps'),
}

def catalog():
    # The existing SOL-05 source is authoritative. Read its literal resource table
    # without initializing a sound generator, network, or external media.
    module=ast.parse((ROOT/'scripts/sol05/synth.py').read_text(encoding='utf-8'))
    groups=ast.literal_eval(next(node.value for node in module.body if isinstance(node,ast.Assign)
                         and any(isinstance(t,ast.Name) and t.id=='GROUPS' for t in node.targets)))
    return dict(actors=['sol03_voxel'],wardrobe=list(Color.__args__),locations=['yard','street'],
                props=list(Capability.__args__),motions=list(Motion.__args__),
                speech_emotions=list(EMOTIONS),facial_emotions=['neutral','surprised','afraid','disappointed','joyful','embarrassed'],
                camera=dict(scale=['wide','medium','close'],angles=['front','side','three_quarter'],movement=['fixed','follow']),
                sounds={name:{'role':role,'seconds':data[0],'title':data[1]} for role,values in groups.items() for name,data in values.items()},
                actions={name:dict(objects=row[0],preconditions=row[1],result=row[2],sounds=row[3],
                    spatial_scope='calibrated SOL-08 constructor/path; exact bounds and collisions via compiler and renderer',
                    limits='single set, typed states, fixed motion minima; no arbitrary trajectory inference') for name,row in ACTIONS.items()})

def planning_catalog():
    full=catalog()
    return {**{k:full[k] for k in ('actors','locations','props','facial_emotions','camera')},
            'actions':{name:{k:row[k] for k in ('objects','preconditions','result')} for name,row in full['actions'].items()},
            'limits':['one or two actors; single calibrated set; no free prop pickup or simultaneous reciprocal approach',
                      'unsupported: flight, underwater, destruction, crowd; never substitute unrelated action']}

