import json
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from app.content.sol10.engine import Review, Unit
from app.content.sol10.checks import issue, sweep


def evaluate(value):
    if value:
        yield issue('defect' if value>0 else 'regression',2,0,value)


class Quality(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = tmp.name
        self.film = self.open()
        self.good = self.film.assets
        self.bad = dict(self.good,a=self.film.put(1))

    def open(self,tenant='company'):
        f = Review(self.directory,tenant,'project')
        for k,r in zip('abc',('physics','speech','camera')):
            f.units[k] = Unit(r,k,(f.add(k,0),),evaluate,lambda x:dict(sample=x))
        return f

    async def test_local_repair_and_replay(self):
        state,result = await self.film.repair(self.bad,self.good,1)
        self.assertEqual(state['history'][0]['operations'],['a'])
        self.assertEqual(json.loads(self.film.read(state['initial'])),self.bad)
        self.assertFalse(result['issues'])
        self.assertFalse(result['publish_allowed'])
        resumed,check = await self.open().repair(self.bad,self.good,1)
        self.assertEqual(resumed,state)
        self.assertEqual(set(check['operations'].values()),{'cached'})

    async def test_rollback_limit_and_duplicates(self):
        def wrong(issue,local,attempt):
            return {'a':self.film.put(-1)}
        state,check = await self.film.repair(self.bad,self.good,1,workers={'motion_planner':wrong})
        self.assertEqual([x['result'] for x in state['history']],['rollback','duplicate','duplicate'])
        self.assertEqual(state['head'],state['initial'])
        self.assertEqual(check['status'],'review_required')

    async def test_attempts(self):
        state,_ = await self.film.repair(self.bad,self.good,1,workers={
            'motion_planner':lambda i,p,n:{'a':self.film.put(-n)}})
        self.assertEqual([x['result'] for x in state['history']],['rollback']*3)

    async def test_budget(self):
        bad = dict(self.bad,b=self.film.put(2))
        state,report = await self.film.repair(bad,self.good,1,budget=1)
        self.assertEqual(len(state['history']),1)
        self.assertEqual(len(report['issues']),1)

    async def test_interrupted_candidate(self):
        original = self.film.inspect
        async def stop(assets,rev,*args):
            result = await original(assets,rev,*args)
            if rev==2:
                raise InterruptedError()
            return result
        self.film.inspect = stop
        with self.assertRaises(InterruptedError):
            await self.film.repair(self.bad,self.good,1)
        state,report = await self.open().repair(self.bad,self.good,1)
        self.assertFalse(report['issues'])
        self.assertEqual(state['history'][0]['result'],'interrupted_rollback')

    async def test_scoped_cache_and_isolation(self):
        await self.film.inspect(self.good,1)
        result = await self.open().inspect(dict(self.good,b=self.film.put(2)),2)
        self.assertEqual(result['operations'],dict(a='cached',b='complete',c='cached'))
        other = self.open('other')
        self.assertEqual(set((await other.inspect(other.assets,1))['operations'].values()),{'complete'})

    async def test_outside_scope(self):
        with self.assertRaises(ValueError):
            await self.film.repair(self.bad,self.good,1,workers={'motion_planner':lambda *args:{'b':'x'}})

    async def test_untrusted_simulator(self):
        calls = []
        async def simulator(cfg,data):
            calls.append(data)
            return dict(provider=cfg.provider,model=cfg.model,output=json.dumps({'findings':['uncertain']}))
        self.film.semantic = ('stub','simulation',simulator)
        result = await self.film.inspect(self.good,1)
        self.assertEqual(calls,[{'sample':0}]*3)
        self.assertEqual(len(result['issues']),3)
        self.assertTrue(all(x['allowed_repair']=='none' for x in result['issues'].values()))
        self.assertFalse(result['publish_allowed'])
        await self.film.inspect(self.good,1)
        self.assertEqual(len(calls),3)

    def test_intermediate_collision(self):
        def box(x):
            return dict(center=[x,0,0],half=[.05]*3,axes=[[1,0,0],[0,1,0],[0,0,1]])
        self.assertGreater(sweep(box(1),box(0),box(-1),box(0)),.05)

    async def test_unavailable_never_passes(self):
        async def offline(cfg,data):
            raise RuntimeError('unavailable')
        self.film.semantic = ('stub','simulation',offline)
        result = await self.film.inspect(self.good,1)
        self.assertIn('opinion-a',result['missing'])
        self.assertEqual(result['status'],'review_required')
        self.assertFalse(result['publish_allowed'])

    async def test_approval_is_immutable(self):
        current = dict(self.bad,**{'approved/script':self.film.put('approved')})
        previous = dict(self.good,**{'approved/script':self.film.put('different')})
        with self.assertRaises(ValueError):
            await self.film.repair(current,previous,1)

    async def test_recheck_does_not_depend_on_cache_miss(self):
        await self.film.inspect(self.good,1)
        state,report = await self.film.repair(self.bad,self.good,2)
        self.assertEqual(state['history'][0]['operations'],['a'])
        self.assertFalse(report['issues'])

    async def test_no_reference_rebuild_is_scoped_and_resumable(self):
        calls = []
        film = self.film
        class Builder:
            def recipe(self,issue):
                return 'solve_motion'
            def outputs(self,issue,current):
                return set()
            async def build(self,issue,scope):
                calls.append(sorted(scope))
                return {'a':film.put(0)}
        film.builder = Builder()
        film.can_rebuild = lambda issue: True
        state,result = await film.repair(self.bad,{},1)
        self.assertFalse(result['issues'])
        self.assertEqual(state['history'][0]['method'],'solve_motion')
        self.assertEqual(state['history'][0]['operations'],['a'])
        self.assertEqual((await film.repair(self.bad,{},1))[0],state)
        self.assertEqual(calls,[['a']])

    async def test_asr_uncertainty_never_edits_audio(self):
        def disagree(x):
            yield issue('asr_disagreement',7,'word','words','speech_director','P2')
        self.film.units['b'] = Unit('speech','b',('b',),disagree)
        state,result = await self.film.repair(dict(self.good,b=self.film.put(2)),self.good,1)
        self.assertFalse(state['history'])
        self.assertEqual(result['status'],'review_required')
        self.assertEqual(next(iter(result['issues'].values()))['allowed_repair'],'none')

    def test_numeric_rounding_requires_independent_verified_window(self):
        from app.content.sol10.pcm_compare import compare_pcm, line_window
        from hashlib import sha256
        from pathlib import Path
        import struct
        import wave
        source = Path(self.directory)/'source.wav'
        with wave.open(str(source),'wb') as w:
            w.setparams((1,2,48000,0,'NONE','not compressed'))
            w.writeframes(struct.pack('<1002h',0,*([3000]*1000),0))
        original = line_window(source,1,1001)
        approved = sha256(original).hexdigest()
        def verify(blob):
            return compare_pcm(blob,original,approved)
        rounded = original[:-2]+struct.pack('<h',3003)
        self.assertTrue(verify(rounded)['equivalent'])
        self.assertFalse(verify(original[:-2]+struct.pack('<h',3050))['equivalent'])
        self.assertFalse(verify(original[:44]+struct.pack('<1000h',*([3005]*1000)))['equivalent'])
        self.assertIsNone(verify(original[:-2]))
        self.assertIsNone(compare_pcm(rounded,rounded,approved))


    def test_speaker_visibility_during_action(self):
        from app.content.sol10.checks import camera
        rows=[dict(f=i,collision=False,position=[0,0,0],fov=50,review=dict(shot='s',kind='parcel-transfer',
            visible=True,speaker=dict(actor='actor',line='line',visible=i==3,mouth_visible=i==3))) for i in range(16)]
        auth=dict(lines=[dict(actor='actor',line='line',start=0,end=16)],offscreen=[])
        self.assertIn('hidden',[x[0] for x in camera(rows,[],auth)])
        self.assertNotIn('hidden',[x[0] for x in camera(rows,[],dict(auth,offscreen=list(range(16))))])

    def test_delivery_audio_gated_by_signal_not_background(self):
        try:
            from app.content.sol10.delivery import speech_delivery
            from app.content.sol10.media import wav
            import numpy as np
        except ImportError:
            self.skipTest('media dependencies used by SOL-10 workflow')
        rng=np.random.default_rng(42)
        for seconds in (.4,2):
            speech=rng.normal(0,.1,int(seconds*48000))
            bed=rng.normal(0,.03,len(speech))
            mix=speech+bed
            l=dict(lineId='l',audibleStartSample=0,audibleEndSample=len(mix))
            def check(x):return list(speech_delivery([l],0,wav(speech),wav(mix),wav(x)))
            self.assertFalse(check(mix+rng.normal(0,.002,len(mix))))
            self.assertIn('speech_delivery',[i[0] for i in speech_delivery([l],0,wav(speech),wav(bed),wav(bed))])
            for bad in (bed,bed+.1*speech,np.roll(mix,6000),np.r_[mix[:len(mix)//2],bed[len(mix)//2:]],
                        np.r_[bed[:len(mix)//2],mix[len(mix)//2:]]):
                self.assertIn('speech_delivery',[x[0] for x in check(bad)])

    def test_articulation_short_and_long(self):
        try:
            from app.content.sol10.checks import av
            from app.content.sol10.media import wav
            import numpy as np
        except ImportError:
            self.skipTest('media dependencies used by SOL-10 workflow')
        for n in (10,48):
            line=dict(lineId='l',actor='a',startSample=0,endSample=n*2000,audibleStartSample=0,audibleEndSample=n*2000,text='word')
            audio=wav(.1*np.sin(np.arange(n*2000)*.05))
            def check(shapes):
                mouths=[(i,{'a':dict(mouth=m,lineId='l')}) for i,m in enumerate(shapes)]
                return [x[0] for x in av(mouths,[line],{'l':'word'},{},[],[],audio,audio)]
            self.assertIn('silent_mouth',check(['closed']*3+['open']+['closed']*(n-4)))
            self.assertIn('static_mouth',check(['open']*n))
            self.assertNotIn('silent_mouth',check(['closed' if i%5==0 else 'open' if i%2 else 'round' for i in range(n)]))

    def test_articulation_before_audible_interval(self):
        try:
            from app.content.sol10.checks import av
            from app.content.sol10.media import wav
            import numpy as np
        except ImportError:
            self.skipTest('media dependencies used by SOL-10 workflow')
        n=48
        line=dict(lineId='l',actor='a',startSample=0,endSample=n*2000,
                  audibleStartSample=10*2000,audibleEndSample=40*2000,text='word')
        a=np.zeros(n*2000);a[10*2000:40*2000]=.1*np.sin(np.arange(30*2000)*.05)
        audio=wav(a)
        mouths=[(i,{'a':dict(mouth='closed' if i>=40 else 'open' if i%2 else 'round',lineId='l')})
                for i in range(n)]
        self.assertIn('articulation_offset',[x[0] for x in av(mouths,[line],{'l':'word'},{},[],[],audio,audio)])

    def test_picture_delivery_detects_local_change(self):
        try:
            from app.content.sol10.delivery import pack,picture_check,SHAPE
            import numpy as np
        except ImportError:
            self.skipTest('media dependencies used by SOL-10 workflow')
        reference=np.zeros((3,*SHAPE),np.uint8)+100
        actual=reference.copy()
        actual[1,100:104,120:124]=35
        self.assertEqual(list(picture_check({'start':0},pack(reference),pack(reference))),[])
        self.assertEqual([(x[0],x[1]) for x in picture_check({'start':10},pack(reference),pack(actual))],
                         [('picture_delivery',11)])

    async def test_worker_cannot_replace_independent_picture_reference(self):
        f=self.film
        key='media/staged_visual/s'
        f.add(key,b'expected')
        f.units['a']=Unit('physics','a',('a',key),lambda v,p:evaluate(v))
        bad=dict(f.assets,a=f.put(1))
        with self.assertRaises(ValueError):
            await f.repair(bad,{},1,workers={'motion_planner':lambda *_:{key:f.put(b'forged')}})
