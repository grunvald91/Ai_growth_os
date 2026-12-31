"""One executor selection boundary for the existing scoped role contracts.

No backend is constructed by this selector and no live mode is enabled by
default. The owner-gated entry point must supply bounded, authorized adapters.
"""
from typing import Literal

Mode=Literal['offline','simulated','live']


class Execution:
    def __init__(self,mode: Mode='offline',*,adapters=None,assignments=None,owner_approved=False):
        if mode not in ('offline','simulated','live'):
            raise ValueError('unknown execution mode')
        self.mode=mode
        self.adapters=dict(adapters or {})
        self.assignments=dict(assignments or {})
        if mode=='live' and not owner_approved:
            raise ValueError('separate live authorization required')
        if mode=='offline' and (self.adapters or self.assignments):
            raise ValueError('offline mode cannot inject a provider')

    def select(self,phase,offline):
        if self.mode=='offline':return offline,None
        if phase not in self.adapters:
            if self.mode=='live':raise ValueError('live phase adapter not explicitly configured: '+phase)
            return offline,None
        assignment=self.assignments.get(phase)
        if self.mode=='live' and not assignment:
            raise ValueError('live phase assignments missing')
        return self.adapters[phase],assignment
