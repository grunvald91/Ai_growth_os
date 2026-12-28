"""Read exact completed video into a small private frame contact sheet."""
from uuid import UUID
import io, json, subprocess, sys
from PIL import Image,ImageDraw
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.domain import Task,TaskStatus,Product
from app.content.whiteboard.jobs import AGENT,job_directory,records
with SessionLocal() as db:
    task=db.get(Task,UUID('1ab455e9-9a1a-4890-8c24-e1c50086ed39'))
    if not task or task.assigned_agent!=AGENT or task.status!=TaskStatus.COMPLETED or db.get(Product,task.product_id).slug!='servgo':raise SystemExit('NOT_COMPLETE')
    _,state,_,_=records(db,task); val=json.loads(state.content)
    if (val.get('content_guard_result') or {}).get('status')!='passed':raise SystemExit('MEDIA_NOT_VALIDATED')
    video=job_directory(get_settings().products_root,task.product_id,task.id)/'output'/'video.mp4'
    if video.is_symlink() or not video.is_file():raise SystemExit('MISSING_VIDEO')
    meta=json.loads(video.with_suffix('.json').read_text(encoding='utf-8'));duration=float(meta['duration_seconds'])
    if not 0<duration<=180:raise SystemExit('DURATION_INVALID')
    points=[duration*i/12 for i in range(12)]
    out=Image.new('RGB',(4*170,3*322),'white');draw=ImageDraw.Draw(out)
    for i,pt in enumerate(points):
        data=subprocess.run(['ffmpeg','-v','error','-ss',str(pt),'-i',str(video),'-frames:v','1','-vf','scale=162:288','-f','image2pipe','-vcodec','png','pipe:1'],capture_output=True,check=True,timeout=12).stdout
        frame=Image.open(io.BytesIO(data)).convert('RGB');x=i%4*170+4;y=i//4*322+4;out.paste(frame,(x,y));draw.text((x+4,y+291),f'{pt:.1f} s',fill='black')
    result=io.BytesIO();out.save(result,format='JPEG',quality=78);sys.stdout.buffer.write(result.getvalue())
