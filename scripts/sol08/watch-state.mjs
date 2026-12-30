/** Add event-driven dial materialization to the unchanged accepted SOL-03 rig.
 * Existing segment geometry and markers remain authoritative. Hidden segments
 * are allocated once, allowing deterministic frame seeking in either direction.
 */
const MASKS=['abcdef','bc','abdeg','abcdg','bcfg','acdfg','acdefg','abc','abcdefg','abcdfg'];
const valid=value=>typeof value==='string'&&/^([01][0-9]|2[0-3]):[0-5][0-9]$/.test(value);

export function installWatchClock(rig,dynamic,addSegment){
  if(!rig.displayTime)return rig;
  if(!valid(rig.displayTime))throw Error('Invalid initial watch state');
  const samePoint=(mesh,mark)=>mesh.isMesh&&Math.abs(mesh.position.x-mark.point[0])<1e-8&&
    Math.abs(mesh.position.y-.040)<1e-8&&Math.abs(mesh.position.z-mark.point[2])<1e-8;
  const firstOn=rig.watchMarks.find(mark=>mark.on);
  const existing=rig.watchCase.children.find(mesh=>samePoint(mesh,firstOn));
  if(!existing)throw Error('Accepted watch geometry missing');
  const segments=dynamic?rig.watchMarks.map(mark=>{
    let mesh=rig.watchCase.children.find(m=>samePoint(m,mark));
    if(!mesh){
      if(mark.on)throw Error('Accepted lit segment missing');
      mesh=addSegment(rig.watchCase,existing.material,mark);
    }
    mesh.visible=mark.on;
    return mesh;
  }):null;
  rig.setDisplayTime=value=>{
    if(value===rig.displayTime)return;
    if(!segments||!valid(value))throw Error('Unapproved watch state');
    const digits=value.replace(':','');
    for(const [index,mark] of rig.watchMarks.entries()){
      mark.on=MASKS[Number(digits[mark.index])].includes(mark.segment);
      segments[index].visible=mark.on;
    }
    rig.displayTime=value;
  };
  return rig;
}
