"""Read only account-specific model list and numeric effective rates. No generation."""
from app.core.config import get_settings
from urllib.parse import urlsplit
import httpx,json,re,math
s=get_settings();u=urlsplit(s.xai_base_url)
if u.scheme!='https' or u.hostname!='api.claudehub.fun' or u.path.rstrip('/')!='/v1' or not s.xai_api_key:raise SystemExit('CATALOG_CONFIG_INVALID')
def numeric(v):
    if type(v) in (int,float) and math.isfinite(v) and v>=0:return v
    if isinstance(v,str) and re.fullmatch(r'[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?',v) and len(v)<40:return v
    if isinstance(v,dict):
        return {k:x for k,a in v.items() if isinstance(k,str) and re.fullmatch(r'[A-Za-z0-9_/-]{1,60}',k) and (x:=numeric(a)) is not None}
    return None
with httpx.Client(base_url=s.xai_base_url.rstrip('/')+'/',timeout=20,trust_env=False,follow_redirects=False) as c:
    r=c.get('models',headers={'Authorization':'Bearer '+s.xai_api_key})
    print('CLAUDEHUB_PRICE_HTTP='+str(r.status_code))
    if r.status_code!=200:raise SystemExit(1)
    models=r.json().get('data',[])
    print('CLAUDEHUB_PRICE_COUNT='+str(len(models)))
    for m in models:
        if not isinstance(m,dict):continue
        id=m.get('id')
        if not isinstance(id,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}',id):continue
        arch=m.get('architecture') if isinstance(m.get('architecture'),dict) else {}
        values={}
        for k in ('input_modalities','output_modalities','modalities'):
            v=m.get(k,arch.get(k))
            if isinstance(v,list):values[k]=[x for x in v if x in ('text','image','audio','video','file')]
        for k in ('vision','supports_vision','supports_images','available','enabled'):
            if type(m.get(k)) is bool:values[k]=m[k]
        for k in ('pricing','price','rates','input_price','output_price','input_price_per_million','output_price_per_million','input_cost','output_cost'):
            if (v:=numeric(m.get(k))) is not None:values[k]=v
        print('CLAUDEHUB_PRICE='+json.dumps({'id':id,**values},ensure_ascii=False))
