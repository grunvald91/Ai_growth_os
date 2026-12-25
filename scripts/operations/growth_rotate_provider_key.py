"""Owner-authorized production API key rotation. Secret arrives only over stdin.
No provider generation; all output is sanitized booleans/status.
"""
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request

ENV = Path('/opt/ai_growth_os/.env')
PROJECT = 'ai-growth-os'
KEY = 'XAI_API_KEY'
DEPLOY_CONFIG = Path('/opt/ai_growth_os/deploy/deploy.json')
REFERENCE = '${XAI_API_KEY:?XAI_API_KEY is required}'

def cmd(args, *, cwd=None, input=None):
    # Compose gives ambient variables priority over --env-file. Prevent a stale
    # inherited provider key from overriding the new durable setting.
    environment = dict(os.environ)
    environment.pop(KEY, None)
    result = subprocess.run(args, cwd=cwd, input=input, text=True, env=environment,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
    if result.returncode:
        raise RuntimeError('command_failed_'+args[0]+'_'+(args[1] if len(args)>1 and args[0]=='docker' else 'unknown'))
    return result.stdout

def inspect(name):
    return json.loads(cmd(['docker','inspect',name]))[0]

def cname(service):
    return f'{PROJECT}-{service}-1'

def live_key_matches(service, digest):
    code = ('import hashlib,hmac,sys; from app.core.config import get_settings; '
            'k=get_settings().xai_api_key; expected=sys.stdin.read().strip(); '
            'print("true" if k and hmac.compare_digest(hashlib.sha256(k.encode()).hexdigest(),expected) else "false")')
    return cmd(['docker','exec','-i',cname(service),'python','-c',code], input=digest).strip() == 'true'

def flags(service):
    code = ('from app.core.config import get_settings; s=get_settings(); '
            'print(str(s.seo_autorun_enabled)+","+str(s.seo_servgo_autorun_enabled))')
    return cmd(['docker','exec',cname(service),'python','-c',code]).strip()

def wait_idle():
    code = '''from sqlalchemy import select, func
from app.db.session import SessionLocal
from app.models.domain import Task, TaskStatus
with SessionLocal() as db:
    print(db.scalar(select(func.count()).select_from(Task).where(Task.status == TaskStatus.RUNNING)))
'''
    for _ in range(60):
        if cmd(['docker','exec',cname('api'),'python','-c',code]).strip() == '0':
            return
        time.sleep(5)
    raise RuntimeError('active_jobs_no_restart')

def replace_key(original, new):
    # Reject duplicate or multiline/unexpected active values; preserve all other bytes.
    marker = re.compile(rb'^[ \t]*(?:export[ \t]+)?XAI_API_KEY[ \t]*=')
    lines = original.splitlines(keepends=True)
    matches = [i for i,line in enumerate(lines) if marker.match(line)]
    if len(matches) != 1:
        raise RuntimeError('expected_single_key_assignment')
    i = matches[0]
    line = lines[i]
    if not re.fullmatch(rb'[ \t]*(?:export[ \t]+)?XAI_API_KEY[ \t]*=[ \t]*(?:[A-Za-z0-9._-]+|\'[A-Za-z0-9._-]+\'|"[A-Za-z0-9._-]+")[ \t]*(?:#[^\r\n]*)?(?:\r?\n)?', line):
        raise RuntimeError('unsupported_existing_key_format')
    end = b'\r\n' if line.endswith(b'\r\n') else b'\n' if line.endswith(b'\n') else b''
    lines[i] = KEY.encode() + b'=' + new.encode() + end
    return b''.join(lines)

def replace_file(expected, replacement, meta, path=None):
    path = ENV if path is None else path
    if path.read_bytes() != expected or path.is_symlink():
        raise RuntimeError('concurrent_env_change')
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.provider-key-',delete=False) as fp:
        temp = Path(fp.name)
        try:
            os.fchmod(fp.fileno(),stat.S_IMODE(meta.st_mode))
            os.fchown(fp.fileno(),meta.st_uid,meta.st_gid)
            fp.write(replacement); fp.flush(); os.fsync(fp.fileno())
            if path.read_bytes() != expected:
                raise RuntimeError('concurrent_env_change')
            os.replace(temp,path)
        finally:
            temp.unlink(missing_ok=True)

def get_plans(services):
    plans = {}
    for service in services:
        print('GROWTH_ROTATE_PLAN_SERVICE='+service,flush=True)
        labels = inspect(cname(service))['Config']['Labels']
        files = labels.get('com.docker.compose.project.config_files','').split(',')
        cwd = labels.get('com.docker.compose.project.working_dir','')
        if labels.get('com.docker.compose.project') != PROJECT or not cwd or not all(Path(f).is_file() for f in files):
            raise RuntimeError('unexpected_compose_project')
        compose=['docker','compose','--project-name',PROJECT,'--env-file',str(ENV)]
        for f in files:
            compose += ['-f', f]
        if service not in cmd(compose+['config','--services'],cwd=cwd).splitlines():
            raise RuntimeError('service_absent')
        plans[service]=(compose,cwd)
    return plans

def verify_compose(plans, new):
    for service,(compose,cwd) in plans.items():
        rendered = json.loads(cmd(compose+['config','--format','json'],cwd=cwd))
        env = rendered['services'][service].get('environment',{})
        matching=hmac.compare_digest(str(env.get(KEY,'')),new)
        print('GROWTH_ROTATE_RENDERED '+json.dumps({'service':service,'key_present':bool(env.get(KEY)),'key_matches':matching}),flush=True)
        if not matching:
            raise RuntimeError('compose_key_not_resolved')
        if service in ('api','worker') and (str(env.get('SEO_AUTORUN_ENABLED')).lower(),str(env.get('SEO_SERVGO_AUTORUN_ENABLED')).lower()) != ('false','false'):
            raise RuntimeError('seo_pause_not_preserved')

def recreate(plans, services):
    groups={}
    for service in services:
        compose,cwd=plans[service]
        groups.setdefault((tuple(compose),cwd),[]).append(service)
    for (compose,cwd), names in groups.items():
        cmd(list(compose)+['up','-d','--no-deps','--no-build']+names,cwd=cwd)

def verify_health(services, digest):
    for _ in range(45):
        try:
            if not all(inspect(cname(s))['State']['Running'] and live_key_matches(s,digest) for s in services):
                raise RuntimeError('runtime_key_mismatch')
            if any(flags(s) != 'False,False' for s in ('api','worker')):
                raise RuntimeError('runtime_seo_pause_mismatch')
            with urllib.request.urlopen('http://127.0.0.1:8091/health',timeout=5) as r:
                if r.status != 200: raise RuntimeError('health')
            return
        except Exception:
            time.sleep(2)
    raise RuntimeError('health_or_key_verification_timeout')

def deploy_reference_config(original):
    data=json.loads(original)
    if not isinstance(data.get('overlay_env'),dict):
        raise RuntimeError('unexpected_deploy_configuration')
    prior=data['overlay_env'].get(KEY)
    if prior==REFERENCE:
        return original
    data['overlay_env'][KEY]=REFERENCE
    updated=(json.dumps(data,ensure_ascii=False,indent=2)+'\n').encode()
    # Other configuration must be semantically identical; no secret output.
    before=json.loads(original); after=json.loads(updated)
    before['overlay_env'].pop(KEY,None); after['overlay_env'].pop(KEY,None)
    if before!=after:
        raise RuntimeError('deploy_config_unrelated_change')
    return updated

def explicit_reference_plans(plans, created):
    # The existing deploy manager retains base files outside /opt/servgo-releases.
    # This persistent layer contains only an interpolation reference, never a key.
    groups={}
    for service,(compose,cwd) in plans.items():
        groups.setdefault((tuple(compose),cwd),[]).append(service)
    updated={}
    for (compose,cwd), names in groups.items():
        names=sorted(names)
        path=DEPLOY_CONFIG.parent / ('provider-key-reference-'+'-'.join(names)+'.json')
        content=(json.dumps({'services':{name:{'environment':{KEY:REFERENCE}} for name in names}},indent=2)+'\n').encode()
        if path.exists() or path.is_symlink():
            if path.is_symlink() or not path.is_file() or path.read_bytes()!=content:
                raise RuntimeError('conflicting_existing_reference_overlay')
        else:
            fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            with os.fdopen(fd,'wb') as f:
                f.write(content); f.flush(); os.fsync(f.fileno())
            created.append(path)
        # Avoid duplicate file arguments on a repeated operation.
        extended=list(compose)
        if str(path) not in extended:
            extended+=['-f',str(path)]
        for name in names:
            updated[name]=(extended,cwd)
    return updated

def main():
    phase='preflight'; persisted=False; attempted_recreate=False
    services=[]; plans={}; base_plans={}; original=None; replacement=None; meta=None
    deploy_old=None; deploy_new=None; deploy_meta=None; deploy_changed=False; created_overlays=[]
    try:
        new=sys.stdin.read()
        if not re.fullmatch(r'[A-Za-z0-9._-]{16,512}',new):
            raise RuntimeError('invalid_secret_format')
        digest=hashlib.sha256(new.encode()).hexdigest()
        # A catalogue GET is non-generating. Never print the response or key.
        req=urllib.request.Request('https://api.claudehub.fun/v1/models',headers={'Authorization':'Bearer '+new})
        with urllib.request.urlopen(req,timeout=20) as result:
            if result.status != 200: raise RuntimeError('provider_catalogue_unavailable')
        print('GROWTH_ROTATE_PROVIDER_CATALOGUE=200',flush=True)
        phase='env-file-format'
        meta=ENV.stat()
        if not stat.S_ISREG(meta.st_mode) or ENV.is_symlink():
            raise RuntimeError('unexpected_env_file')
        original=ENV.read_bytes()
        replacement=replace_key(original,new)
        phase='active-services'
        active=cmd(['docker','ps','--filter',f'label=com.docker.compose.project={PROJECT}',
                    '--format','{{.Label "com.docker.compose.service"}}']).splitlines()
        services=[s for s in ('api','worker','telegram') if s in active]
        if not {'api','worker'} <= set(services):
            raise RuntimeError('missing_required_services')
        print('GROWTH_ROTATE_ACTIVE_SERVICES '+json.dumps(services),flush=True)
        phase='check-seo-pause'
        if any(flags(s)!='False,False' for s in ('api','worker')):
            raise RuntimeError('expected_seo_pause_missing')
        phase='compose-plans'
        # Production release manager obtains its authoritative Compose set
        # from API labels; a historical Telegram container can have stale labels.
        # Only reuse that known set when it defines the exact live Telegram image
        # and command. Do not invent a service or update an orphan's code.
        plans=get_plans(['api','worker'])
        orphan_telegram=False
        if 'telegram' in services:
            try:
                plans.update(get_plans(['telegram']))
            except RuntimeError as err:
                if str(err) != 'service_absent':
                    raise
                compose,cwd=plans['api']
                rendered=json.loads(cmd(compose+['config','--format','json'],cwd=cwd))
                candidate=rendered.get('services',{}).get('telegram',{})
                live=inspect(cname('telegram'))['Config']
                if candidate.get('image')==live.get('Image') and candidate.get('command')==live.get('Cmd'):
                    plans['telegram']=(compose,cwd)
                    print('GROWTH_ROTATE_TELEGRAM_PLAN=authoritative_api_compose_same_image_command',flush=True)
                else:
                    orphan_telegram=True
                    services.remove('telegram')
                    print('GROWTH_ROTATE_TELEGRAM_PLAN=orphan_unchanged',flush=True)
        base_plans=dict(plans)
        phase='runtime-key-comparison'
        mismatch=[s for s in services if not live_key_matches(s,digest)]
        print('GROWTH_ROTATE_INITIAL '+json.dumps({s:s not in mismatch for s in services}),flush=True)
        if mismatch:
            phase='wait-idle'
            wait_idle()
        phase='durable-key'
        if replacement!=original:
            replace_file(original,replacement,meta); persisted=True
        phase='durable-deploy-reference'
        deploy_meta=DEPLOY_CONFIG.stat()
        if DEPLOY_CONFIG.is_symlink() or not stat.S_ISREG(deploy_meta.st_mode):
            raise RuntimeError('unexpected_deploy_config_file')
        deploy_old=DEPLOY_CONFIG.read_bytes(); deploy_new=deploy_reference_config(deploy_old)
        if deploy_old!=deploy_new:
            replace_file(deploy_old,deploy_new,deploy_meta,DEPLOY_CONFIG); deploy_changed=True
        print('GROWTH_ROTATE_DEPLOY_REFERENCE='+('updated' if deploy_changed else 'already_correct'),flush=True)
        phase='compose-validation'
        try:
            verify_compose(plans,new)
        except RuntimeError as err:
            if str(err)!='compose_key_not_resolved': raise
            phase='explicit-compose-reference'
            plans=explicit_reference_plans(plans,created_overlays)
            verify_compose(plans,new)
            print('GROWTH_ROTATE_EXPLICIT_REFERENCE=verified',flush=True)
            # A new reference layer must be recorded in the live Compose labels.
            mismatch=list(services)
        if mismatch:
            phase='recreate'
            # Only affected containers; do not reconcile database or other services.
            attempted_recreate=True
            recreate(plans,mismatch)
        phase='verification'
        verify_health(services,digest)
        print('GROWTH_ROTATE_VERIFIED '+json.dumps({'services':services,'key_match':True,'seo_pause':True,'health':200,'changed':bool(persisted or mismatch),'telegram_orphan_unchanged':orphan_telegram}),flush=True)
    except Exception as exc:
        safe_reason = str(exc) if isinstance(exc, RuntimeError) and re.fullmatch(r'[a-z_]{1,80}',str(exc)) else type(exc).__name__
        print('GROWTH_ROTATE_BLOCKED phase='+phase+' reason='+safe_reason,flush=True)
        if persisted or deploy_changed or created_overlays:
            try:
                if deploy_changed: replace_file(deploy_new,deploy_old,deploy_meta,DEPLOY_CONFIG)
                if persisted: replace_file(replacement,original,meta)
                if attempted_recreate:
                    recreate(base_plans,services)
                for path in created_overlays: path.unlink(missing_ok=True)
                print('GROWTH_ROTATE_ROLLBACK=restored_previous_configuration',flush=True)
            except Exception:
                print('GROWTH_ROTATE_ROLLBACK=needs_operator',flush=True)
        sys.exit(1)

if __name__ == '__main__':
    main()
