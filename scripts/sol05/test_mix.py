import copy
import unittest
import numpy as np
from mix import validate_roles, validate_plan, spatialize, envelope, RATE
from synth import CATALOG, provenance, render, search, select

class SoundTests(unittest.TestCase):
    def test_distinct_seeded_materials_and_variants(self):
        assets = [select('footstep',s) for s in ('asphalt','walkway','car-floor',None)]
        self.assertEqual(len(set(assets)),4)
        a=render(assets[0],21)
        np.testing.assert_array_equal(a,render(assets[0],21))
        self.assertGreater(np.linalg.norm(a-render(assets[0],22)),.05)
        self.assertIn('step-asphalt',search('asphalt','actions'))
        self.assertEqual(search('asphalt','music'),[])

    def test_catalog_bounds_and_provenance(self):
        self.assertTrue(provenance()['externalMedia'])
        verified=provenance()['assets']
        for key,m in CATALOG.items():
            with self.subTest(asset=key):
                a=render(key,8)
                self.assertEqual(len(a),round(m['seconds']*RATE))
                self.assertTrue(np.all(np.isfinite(a)))
                self.assertGreater(np.max(np.abs(a)),.03)
                self.assertLessEqual(np.max(np.abs(a)),.901)
                if key!='starter-decay': self.assertEqual(float(a[0]),0.)
                if key!='starter': self.assertEqual(float(a[-1]),0.)
                self.assertTrue(m['license'] and m['source'] and m['author'])
                if key in {'starter','starter-decay'}:
                    self.assertEqual(verified[key]['license'],'CC BY 4.0')
                    self.assertEqual(len(verified[key]['sourceSha256']),64)
                else:
                    self.assertIsNone(m['url'])
        with self.assertRaises(KeyError):
            select('unknown')

    def test_starter_has_distinct_attempt_and_decay(self):
        a,b=render('starter',8),render('starter-decay',8)
        self.assertGreater(np.linalg.norm(a[:len(b)]-b),.3)
        self.assertLess(np.max(np.abs(b[-RATE//30:])),np.max(np.abs(a))*.25)

    def test_role_isolation(self):
        self.assertEqual(validate_roles({'actions':{'footstep':1.2},'music':{'watch-sting':.8}}),
                         {'footstep':1.2,'watch-sting':.8})
        for d in [{'actions':{'position':[0,0,0]}},{'music':{'footstep':1}},
                  {'atmosphere':{'wind':float('nan')}},{'speech':{'voice':1}},
                  {'actions':{'footstep':{'frame':12}}}]:
            with self.subTest(d=d), self.assertRaises(ValueError):
                validate_roles(d)

    def test_invalid_engine_cues_are_not_rendered(self):
        d={'version':1,'fps':24,'frames':24,
           'listenerFrames':[{'position':[0,0,0],'right':[1,0,0],'inside':0}]*24,
           'cues':[{'id':'plant_0','kind':'footstep','frame':12,'position':[0,0,0]}]}
        self.assertEqual(validate_plan(d),2000)
        for override in [{'frame':24},{'frame':-1},{'frame':True},{'kind':'external-url'},
                         {'endFrame':12},{'position':[float('nan'),0,0]}]:
            invalid=copy.deepcopy(d)
            invalid['cues'][0].update(override)
            with self.subTest(override=override),self.assertRaises(ValueError):
                validate_plan(invalid)
        d['cues']*=2
        with self.assertRaises(ValueError):
            validate_plan(d)

    def test_distance_pan_and_mono(self):
        n=2000
        s=np.sin(np.linspace(0,40,n))
        center=np.zeros((n,3))
        right=np.tile([1,0,0],(n,1))
        inside=np.zeros(n)
        l,_,_=spatialize(s,[-2,0,1],center,right,inside,'footstep')
        r,_,_=spatialize(s,[2,0,1],center,right,inside,'footstep')
        f,_,_=spatialize(s,[14,0,1],center,right,inside,'footstep')
        self.assertGreater(np.linalg.norm(l[:,0]),np.linalg.norm(l[:,1]))
        self.assertGreater(np.linalg.norm(r[:,1]),np.linalg.norm(r[:,0]))
        self.assertGreater(np.linalg.norm(r),np.linalg.norm(f)*2)
        self.assertGreater(np.linalg.norm(r.mean(axis=1)),np.linalg.norm(r)*.5)

    def test_duck_attacks_and_releases(self):
        a=envelope([(RATE//2,RATE)],RATE*2)
        self.assertLess(a[0],.001)
        self.assertGreater(a[RATE//2],.9)
        self.assertGreater(a[RATE+2000],.5)
        self.assertLess(a[-1],.005)

if __name__=='__main__':
    unittest.main()
