"""GET only: list public model IDs and safe capability fields, no generation."""
from app.core.config import get_settings
from urllib.parse import urlsplit
import httpx,json,re
s=get_settings();u=urlsplit(s.xai_base_url)
if u.scheme!='https' or u.hostname!='api.claudehub.fun' or u.path.rstrip('/')!='/v1' or not s.xai_api_key:raise SystemExit('CATALOG_CONFIG_INVALID')
with httpx.Client(base_url=s.xai_base_url.rstrip('/')+'/',timeout=20,trust_env=False,follow_redirects=False) as c:
    r=c.get('models',headers={'Authorization':'Bearer '+s.xai_api_key})
    print('CLAUDEHUB_CATALOG_HTTP='+str(r.status_code))
    if r.status_code!=200:raise SystemExit(1)
    models=r.json().get('data',[])
    print('CLAUDEHUB_MODEL_COUNT='+str(len(models)))
    for m in models:
        if not isinstance(m,dict):continue
        id=m.get('id')
        if not isinstance(id,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}',id):continue
        if not any(a in id.casefold() for a in ('gemini','grok','claude','gpt','qwen','kimi','mistral','llama','vision','glm','minimax')):continue
        arch=m.get('architecture') if isinstance(m.get('architecture'),dict) else {}
        values={}
        for k in ('input_modalities','output_modalities','modalities'):
            v=m.get(k,arch.get(k))
            if isinstance(v,list):values[k]=[x for x in v if x in ('text','image','audio','video','file')]
        for k in ('vision','supports_vision','supports_images','available','enabled'):
            if type(m.get(k)) is bool:values[k]=m[k]
        print('CLAUDEHUB_MODEL='+json.dumps({'id':id,**values},ensure_ascii=False))
