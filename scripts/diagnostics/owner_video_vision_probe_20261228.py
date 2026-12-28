"""One request per four selected models with small synthetic image, no customer content."""
from app.core.config import get_settings
from urllib.parse import urlsplit
from PIL import Image,ImageDraw,ImageFont
import io,base64,httpx,json,secrets
s=get_settings();u=urlsplit(s.xai_base_url)
if u.scheme!='https' or u.hostname!='api.claudehub.fun' or u.path.rstrip('/')!='/v1' or not s.xai_api_key:raise SystemExit('PROBE_CONFIG_INVALID')
code=''.join(secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(5))
im=Image.new('RGB',(384,256),'white')
d=ImageDraw.Draw(im)
d.rectangle((20,20,110,110),fill='#2b60c9')
d.ellipse((250,120,350,220),fill='#d42535')
try: font=ImageFont.truetype('DejaVuSans-Bold.ttf',46)
except OSError:font=ImageFont.load_default(size=38)
d.text((128,28),code,fill='black',font=font)
buf=io.BytesIO();im.save(buf,format='PNG');img='data:image/png;base64,'+base64.b64encode(buf.getvalue()).decode()
models=('gpt-6.2-sol','gemini-4-neon','gpt-6.2-astra','gemini-4-argon')
rates={'gpt-6.2-sol':(.30,.60),'gemini-4-neon':(.44,2.12),'gpt-6.2-astra':(.80,1.00),'gemini-4-argon':(.47,.92)}
cost=0
with httpx.Client(base_url=s.xai_base_url.rstrip('/')+'/',timeout=httpx.Timeout(125,connect=15),trust_env=False,follow_redirects=False) as c:
 for model in models:
    if cost>=.025:break
    payload={'model':model,'max_tokens':160,'messages':[{'role':'user','content':[{'type':'text','text':'Read the five-character code and identify the shape in each corner. Return only JSON with keys code, top_left_shape, bottom_right_shape. Use English shape names.'},{'type':'image_url','image_url':{'url':img}}]}],'response_format':{'type':'json_object'}}
    record={'model':model,'http':None,'image_correct':False}
    try:
        r=c.post('chat/completions',json=payload,headers={'Authorization':'Bearer '+s.xai_api_key})
        record['http']=r.status_code
        if r.status_code==200:
            v=r.json();usage=v.get('usage') or {}
            inp=usage.get('prompt_tokens');out=usage.get('completion_tokens')
            if type(inp) is int and type(out) is int and inp>=0 and out>=0:
                spent=(inp*rates[model][0]+out*rates[model][1])/1_000_000;cost+=spent
                record.update(prompt_tokens=inp,completion_tokens=out,estimated_usd=round(spent,6))
            else:
                cost=.025;record['usage_missing']=True
            try:
                ans=json.loads(v['choices'][0]['message']['content'])
                record['image_correct']=str(ans.get('code','')).strip().upper()==code and str(ans.get('top_left_shape','')).strip().lower() in ('square','rectangle') and str(ans.get('bottom_right_shape','')).strip().lower() in ('circle','ellipse','oval')
            except (TypeError,KeyError,ValueError,IndexError):record['structured_answer_invalid']=True
        if r.status_code in (401,402,403):
            print('CLAUDEHUB_PROBE='+json.dumps(record));break
    except (httpx.HTTPError,ValueError,TypeError):
        record['transport_error']=True
    print('CLAUDEHUB_PROBE='+json.dumps(record))
print('CLAUDEHUB_PROBE_TOTAL_EST_USD='+str(round(cost,6)))
