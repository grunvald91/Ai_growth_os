"""SOL-06 manifest using the existing content checkpoint I/O primitives."""
from __future__ import annotations
from hashlib import sha256
import json
from pathlib import Path
import re
from app.content.checkpoint_io import DirectoryLock, atomic_write

MAX_STATE=5_000_000


class StaleRevision(ValueError):
    """The submitted input version is stale, or changed in place."""


class StoreBusy(RuntimeError):
    pass


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def digest(value):
    return sha256(encode(value)).hexdigest()


def key(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}',value):
        raise ValueError('invalid identifier')
    return value


class ProjectStore:
    def __init__(self, root, tenant, project):
        key(tenant)
        key(project)
        self.directory=Path(root).absolute()/digest([tenant])/digest([tenant,project])
        for path in (self.directory,*self.directory.parents):
            if path.is_symlink():
                raise ValueError('symlink in checkpoint namespace')
        self.directory.mkdir(mode=0o700,parents=True,exist_ok=True)
        self.directory.chmod(0o700)
        self.identity=[tenant,project]

    def _path(self,name):
        p=self.directory/name
        if p.is_symlink():
            raise ValueError('symlink checkpoint rejected')
        return p

    def lock(self):
        return DirectoryLock(self._path('run.lock'),error=StoreBusy)

    def read(self):
        p=self._path('sol06-manifest.json')
        if not p.exists():
            return {'schema':2,'owner':self.identity,'revision':0,'cache':{},'operations':{},'journal':[],
                    'heads':{},'pins':[],'calls':0,'legacy_guards':{}}
        if p.stat().st_size>MAX_STATE:
            raise ValueError('checkpoint too large')
        data=json.loads(p.read_bytes())
        if data['schema'] not in (1,2) or data['owner']!=self.identity:
            raise ValueError('checkpoint ownership mismatch')
        if data['schema']==1:
            # The old request did not contain canonical context. Do not equate its
            # hashes to v2 operations or silently re-send an unresolved live call.
            attempts=data.pop('attempts',{})
            guards={}
            unmatched=[]
            for old, attempt in attempts.items():
                if not attempt.get('attempt') or attempt.get('state')=='complete':
                    continue
                row=next((x for x in reversed(data['journal']) if x.get('input_hash')==old),None)
                if row and row.get('provider')=='stub':
                    continue
                if row:
                    address=digest([row['step'],row['role'],row['item_id']])
                    guards[address]=old
                else:
                    unmatched.append(old)
            if unmatched:
                raise ValueError('legacy checkpoint has unidentifiable calls; reconcile before migrating')
            data.update(schema=2, heads={},
                        pins=list(data['cache']) if data.get('approvals') else [],
                        operations={},legacy_guards=guards)
        return data

    def save(self,state,*,trim_journal=False):
        data=encode(state)
        if trim_journal and len(data)>MAX_STATE:
            journal=state['journal']
            cut=0
            remaining=len(data)
            # Keep the new event; unlike the operation ledger older logs are disposable.
            while remaining>MAX_STATE and cut<len(journal)-1:
                remaining-=len(encode(journal[cut]))+1
                cut+=1
            if cut:
                state['journal']=journal[cut:]
                data=encode(state)
        if len(data)>MAX_STATE:
            raise ValueError('checkpoint too large')
        atomic_write(self.directory,self._path('sol06-manifest.json'),data)

    def cancel(self,revision):
        if type(revision) is not int or not 1<=revision<=2**31-1:
            raise ValueError('bad revision')
        atomic_write(self.directory,self._path(f'cancel-{revision}'),b'cancelled\n')

    def cancelled(self,revision):
        return self._path(f'cancel-{revision}').is_file()
