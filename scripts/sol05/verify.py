"""Film-specific acceptance. Fixture frame numbers are test expectations, never timing inputs."""
import hashlib
from pathlib import Path
import sys
import unittest
import numpy as np
from mix import read, decode, RATE, rms

class Pilot(unittest.TestCase):
    def setUp(self):
        self.p=Path(sys.argv[1])
        self.plan=read(self.p/'engine-audio-plan.json')
        self.sync=read(self.p/'synchronization.json')
        self.report=read(self.p/'loudness-and-verification.json')

    def test_pilot_contacts_and_terminal_false_impacts(self):
        events=read(self.p/'corrected-engine-events.json')['events']
        contacts={(x['frame'],x['foot']) for x in events if x['kind']=='foot-plant'}
        steps={(x['frame'],x['foot']) for x in self.sync['cues'] if x['kind']=='footstep'}
        self.assertEqual(len(steps),14)
        self.assertEqual(steps,contacts)
        self.assertTrue(all(f not in (72,192) for f,_ in steps))
        self.assertEqual(set(x['surface'] for x in self.sync['cues'] if x['kind']=='footstep'),
                         {'walkway','asphalt','car-floor'})
        picks={s['seed'] for s in self.sync['cues'] if s['kind']=='footstep'}
        self.assertEqual(len(picks),len(contacts))
        for x in self.sync['cues']:
            if x['kind'] not in {'run-breath','run-cloth','board-cloth'}:
                self.assertIsNotNone(x['onsetOffsetMs'],x['id'])
                self.assertLessEqual(x['onsetOffsetMs'],1000/24,x['id'])

    def test_narrative_audio_and_final_pause(self):
        d={x['kind']:x for x in self.plan['cues']}
        self.assertTrue({'house-latch','house-door-open','house-door-close','car-latch','car-door-open',
                         'seat-contact','car-door-close','key-turn','starter','starter-decay','final-pause',
                         'watch-sting','comic-sting','run-breath','run-cloth','street-ambience',
                         'cabin-ambience','score-bed'}<=d.keys())
        self.assertEqual(d['starter']['endFrame'],d['starter-decay']['frame'])
        self.assertEqual(d['score-bed']['endFrame'],d['starter-decay']['frame'])
        closing=self.sync['speech'][-1]
        self.assertEqual(d['comic-sting']['frame'],closing['endFrameExclusive'])
        self.assertEqual(d['final-pause']['endFrame'],closing['startFrame'])
        frames=self.plan['listenerFrames']
        self.assertLess(frames[0]['inside'],.01)
        self.assertGreater(frames[-1]['inside'],.95)
        self.assertTrue(any(0<f['inside']<1 for f in frames))
        a,b,c=(decode(self.p/f'{name}.wav') for name in ('actions','music','atmosphere'))
        self.assertLess(rms(c[-RATE:]),rms(c[:RATE*2])*.7)
        hop=RATE//24
        gap=b[(d['final-pause']['frame']+5)*hop:d['final-pause']['endFrame']*hop]
        self.assertLess(rms(gap),.002)
        self.assertGreater(rms(a[:,0]-a[:,1]),.001)

    def test_revision_watch_anchoring_and_support(self):
        watch=read(self.p/'watch-readability.json')
        rows=[r for r in watch['scores'] if r['readable']]
        self.assertEqual(watch['text'],'09:00')
        self.assertGreaterEqual(len(rows),8)
        self.assertTrue(all(r['segmentsMatched']==28 and r['widthPx']>=245 and r['wristDistanceM']<.04 for r in rows))
        self.assertGreater(self.plan['approvedGaitFrames'],80)
        ir=read(self.p/'engine-render-report.json')['checks']
        d=ir['boarding']
        s=d['support']
        self.assertEqual((s['unsupported'],s['doubleAirborne']),([],[]))
        self.assertLess(s['leadPlant'],s['seat'])
        self.assertLess(s['seat'],s['trailLift'])
        self.assertLess(s['trailLift'],s['trailPlant'])
        self.assertLessEqual(d['maxKneeStep'],.21)
        self.assertTrue({'steering','door','sill','body','seat-pad','seat-back','floor'}<=d['clearance'].keys())
        self.assertTrue(all(row['meters']>=-.008 for row in d['clearance'].values()))
        self.assertTrue(all((self.p/f'boarding-{k}.mp4').stat().st_size>10000 for k in ('quarter-speed','side','overhead')))

    def test_real_motor_remains_off_and_review_ends_in_silence(self):
        journal=self.sync['cues']
        crank=next(e for e in journal if e['kind']=='starter')
        stop=next(e for e in journal if e['kind']=='starter-decay')
        trace=read(self.p/'frame-trace.json')
        self.assertTrue(all(t['power']=='starting' for t in trace[crank['frame']:stop['frame']]))
        self.assertTrue(all(t['power']=='off' for t in trace[stop['frame']:]))
        self.assertFalse(any(t['power']=='running' for t in trace))
        credits=read(self.p/'sound-catalog.json')['library']['assets']
        for k in ('starter','starter-decay'):
            self.assertEqual(credits[k]['license'],'CC BY 4.0')
            self.assertEqual(credits[k]['author'],'lonemonk')
        x=decode(self.p/'starter-review.wav')
        self.assertTrue(rms(x[:len(x)//2])>.002)
        self.assertLess(rms(x[-RATE//10:]),.00001)
        acting=read(self.p/'acting'/'acting-sync-proof.json')
        self.assertEqual(acting['voice'],'ru_dmitriy')
        self.assertEqual(acting['narratorSha256'],'2bdd360f3b42a756d73c360a93aa95917023cb2e45a9eb07df02165b6f8af169')
        self.assertTrue(all(len(item['takes'])==3 for item in acting['lines'].values()))

    def test_lossless_speech_and_output_sums(self):
        name=self.p/'speech.wav'
        self.assertEqual(hashlib.sha256(name.read_bytes()).hexdigest(),self.report['sourceSpeechSha256'])
        full=decode(self.p/'mix-full.wav')
        alt=decode(self.p/'mix-no-music.wav')
        music=decode(self.p/'music.wav')
        mono=decode(self.p/'mix-mono.wav',channels=1)[:,0]
        np.testing.assert_allclose(full-alt,music*self.report['masterLinearGain'],atol=5e-7)
        np.testing.assert_allclose(mono,full.mean(axis=1),atol=3e-7)
        self.assertEqual(len(full),15*RATE)
        for variant in ('mp4-full','mp4-no-music'):
            m=self.report['metrics'][variant]
            self.assertLessEqual(m['true_peak_dbtp'],-1)
            self.assertGreater(m['correlation'],.98)
            self.assertEqual(len(m['dialogue']),3)
        self.assertGreater(self.report['monoFoldDownLossDb'],-3)

if __name__=='__main__':
    unittest.main(argv=[sys.argv[0]],verbosity=2)

