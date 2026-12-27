"""Frame-clock fixture mixer. The scene owns timing; role documents own timbre, not time."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import time
import wave

import numpy as np
from scipy.signal import butter, sosfilt, resample_poly
from scipy.ndimage import maximum_filter1d

from foley_balance import IMPORTANT, balance, foreground_gain
from starter import CREDIT
from synth import RATE, CATALOG, ambience_layer, provenance, render, select

POLICIES = {
    'actions': {'footstep': .15, 'house-latch': .26, 'house-door-open': .23,
                'house-door-close': .34, 'car-latch': .23, 'car-door-open': .24,
                'car-handle-pull': .12, 'board-cloth': .18, 'seat-contact': .23,
                'car-door-close': .36, 'key-turn': .24, 'starter': .32,
                'starter-decay': .33, 'knock': .28, 'obstacle-hit': .24,
                'parcel-rustle': .14,'parcel-catch': .26,'parcel-transfer': .18, 'run-cloth': .12, 'run-breath': .15},
    'atmosphere': {'wind': .12, 'city': .11, 'birds': .045, 'room-air': .11},
    'music': {'music': .19, 'watch-sting': .24, 'comic-sting': .24},
}
MARKERS = {'street-ambience', 'cabin-ambience', 'score-bed', 'final-pause', 'dialogue'}
SUSTAIN = {'house-door-open', 'car-door-open', 'starter', 'run-cloth', 'run-breath', 'board-cloth'}
ROLES = tuple(POLICIES)


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def dump(path, obj):
    Path(path).write_text(json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + '\n', encoding='utf-8')


def db(x):
    return float(20 * np.log10(max(1e-12, x)))


def rms(x):
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float64)))) if len(x) else 0.


def execute(args, input=None):
    cmd = [str(x) for x in args]
    proc = subprocess.run(cmd, input=input, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    if proc.returncode:
        raise RuntimeError(f'{cmd[0]} returned {proc.returncode}: {proc.stderr[-2600:].decode(errors="replace")}')
    return proc


def wav(path, samples):
    x = np.asarray(samples, dtype='<f4')
    execute(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'f32le', '-ar', RATE,
             '-ac', 1 if x.ndim == 1 else x.shape[1], '-i', 'pipe:0', '-c:a', 'pcm_s24le', path],
            np.ascontiguousarray(x).tobytes())


def decode(path, channels=2):
    out = execute(['ffmpeg', '-nostdin', '-v', 'error', '-i', path, '-map', '0:a:0',
                   '-ar', RATE, '-ac', channels, '-f', 'f32le', 'pipe:1']).stdout
    return np.frombuffer(out, '<f4').reshape(-1, channels)


def metrics(path):
    p = execute(['ffmpeg', '-nostdin', '-hide_banner', '-i', path, '-map', '0:a:0',
                 '-af', 'loudnorm=I=-18:LRA=9:TP=-1.5:print_format=json', '-f', 'null', '-'])
    m = json.loads(re.findall(r'\{[^{}]+\}', p.stderr.decode())[-1])
    return {'integrated_lufs': float(m['input_i']), 'true_peak_dbtp': float(m['input_tp']),
            'loudness_range_lu': float(m['input_lra'])}


def validate_roles(documents):
    """No owned role can change times/IDs/geometry, write another role or load files."""
    if type(documents) is not dict or set(documents) - set(ROLES):
        raise ValueError('unknown audio role')
    result = {}
    for role, options in documents.items():
        if type(options) is not dict or set(options) - set(POLICIES[role]):
            raise ValueError(f'{role}: unowned sound cue')
        for cue, multiplier in options.items():
            if type(multiplier) not in (int, float) or not math.isfinite(multiplier) or not 0 <= multiplier <= 1.4:
                raise ValueError(f'{role}/{cue}: expected a gain multiplier 0..1.4')
            result[cue] = multiplier
    return result


def numeric(v, n=3):
    return type(v) is list and len(v) == n and all(type(x) in (int, float) and math.isfinite(x) and abs(x) <= 10000 for x in v)


def validate_plan(plan):
    fps, frames = plan['fps'], plan['frames']
    if plan['version'] != 1 or type(fps) is not int or fps < 12 or fps > 120 or RATE % fps:
        raise ValueError('incompatible frame clock')
    if type(frames) is not int or not fps <= frames <= fps * 120 or len(plan['listenerFrames']) != frames:
        raise ValueError('invalid timeline duration')
    for f in plan['listenerFrames']:
        if not numeric(f['position']) or not numeric(f['right']) or not .98 <= np.linalg.norm(f['right']) <= 1.02:
            raise ValueError('bad listener transform')
        if type(f['inside']) not in (float, int, bool) or not 0 <= f['inside'] <= 1:
            raise ValueError('bad acoustic blend')
    kinds = set().union(*(set(d) for d in POLICIES.values()), MARKERS)
    ids = set()
    for c in plan['cues']:
        if c['kind'] not in kinds or type(c['id']) is not str or c['id'] in ids:
            raise ValueError(f"unknown or duplicate cue: {c['id']} ({c['kind']})")
        ids.add(c['id'])
        f = c['frame']
        if type(f) is not int or not 0 <= f < frames:
            raise ValueError('cue starts off the frame clock')
        if c.get('endFrame') is not None and (type(c['endFrame']) is not int or not f < c['endFrame'] <= frames):
            raise ValueError('bad cue span')
        if c.get('position') is not None and not numeric(c['position']):
            raise ValueError('invalid source position')
        curve = c.get('trajectory')
        if curve is not None and (type(curve) is not list or len(curve) != c.get('endFrame', f)-f
                                  or any(type(row) is not dict or not numeric(row.get('position')) for row in curve)):
            raise ValueError('invalid source trajectory')
        if type(c.get('gain',1)) not in (int,float) or not 0 <= c.get('gain',1) <= 1:
            raise ValueError('invalid engine intensity')
    return RATE // fps


def smooth(samples, ms, start=None):
    a = math.exp(-1 / (RATE * ms * .001))
    memory = samples[0] if start is None else start
    return sosfilt([[1-a, 0, 0, 1, -a, 0]], samples, zi=[[a*memory, 0]])[0]


def envelope(line_bounds, size):
    target = np.zeros(size)
    for begin, end in line_bounds:
        target[max(0, begin - int(.065 * RATE)):end] = 1
    # Long release; short attack preserves consonants, including word gaps within each line.
    attack = smooth(target, 16, 0)
    release = smooth(target, 135, 0)
    return np.maximum(attack, release)



AMBIENCE_PROFILES = {
    'yard': {'wind':.50,'city':.12,'birds':.41},
    'street': {'wind':.22,'city':.61,'birds':.08},
    'room': {'room-air':.43,'wind':.04,'city':.034},
    'car': {'cabin-air':.39,'city':.095,'wind':.045},
}


def profile_ambience(row_zones, gains, count, clock, frames, ambience_seed, *, enclosure=None, outdoors=None):
    """Crossfade causal acoustic weights while keeping an independent seeded bed."""
    shape=(count,2)
    result=np.zeros(shape)
    zones=set(row_zones)
    if enclosure is not None:
        if len(enclosure)!=len(row_zones) or outdoors not in ('yard','street'):
            raise ValueError('Invalid physical acoustic transition input')
        zones.add(outdoors)
    assets=sorted({asset for zone in zones for asset in AMBIENCE_PROFILES[zone]})
    diagnostics={'seed':ambience_seed,'assets':{},'crossfade_ms':{'time_constant':130,'settle_95_percent':390}}
    for asset in assets:
        event_seed=seed(f'{ambience_seed}|{asset}')
        wave,events=ambience_layer(asset,count,event_seed)
        coefficients=[gains[z]*AMBIENCE_PROFILES[z].get(asset,0) for z in row_zones]
        if enclosure is not None:
            external=gains[outdoors]*AMBIENCE_PROFILES[outdoors].get(asset,0)
            coefficients=[(inside*value+(1-inside)*external) if z in ('room','car') else value
                          for value,inside,z in zip(coefficients,enclosure,row_zones)]
        weight=smooth(np.interp(clock,frames,coefficients),130)
        skew={'city':-.12,'birds':.16,'wind':.10}.get(asset,0)
        result+=wave[:,None]*weight[:,None]*np.sqrt([(1-skew)/2,(1+skew)/2])
        diagnostics['assets'][asset]={'seed':event_seed,'events':events}
    diagnostics['profiles']={k:AMBIENCE_PROFILES[k] for k in sorted(zones)}
    return result,diagnostics

def spatialize(signal, pos, listener, right, inside, cue, pan_limit=.78):
    n = len(signal)
    if pos is None:
        return np.tile(signal[:, None], (1, 2)) / np.sqrt(2), np.ones(n), np.zeros(n)
    vector = np.asarray(pos) - listener
    distance = np.linalg.norm(vector, axis=1)
    pan = np.clip(np.sum(vector * right, axis=1) / np.maximum(distance, .6), -pan_limit, pan_limit)
    atten = np.clip(1 / (1 + (distance / 4.5) ** 1.2), .18, 1)
    pan, atten = smooth(pan, 32), smooth(atten, 38)
    # Interior source transients are damped gently rather than silenced.
    damped = sosfilt(butter(2, 4100 if cue.startswith('starter') else 5700, fs=RATE, output='sos'), signal)
    effective = (1 - inside * .28) * signal + inside * .28 * damped
    return (effective * atten)[:, None] * np.sqrt(np.column_stack(((1-pan)/2, (1+pan)/2))), atten, pan


def seed(identifier):
    return int.from_bytes(hashlib.sha256(identifier.encode()).digest()[:4], 'big')


def canonical_video_hash(path):
    p = execute(['ffmpeg', '-v', 'error', '-i', path, '-map', '0:v:0', '-c', 'copy',
                 '-bsf:v', 'h264_mp4toannexb', '-f', 'h264', 'pipe:1'])
    return hashlib.sha256(p.stdout).hexdigest()


def mux(video, track, out):
    execute(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', video, '-i', track,
             '-map', '0:v:0', '-map', '1:a:0', '-c:v', 'copy', '-c:a', 'aac', '-b:a', '256k',
             '-metadata',f'comment={CREDIT}', '-movflags', '+faststart', out])


def correlation(a, b):
    a, b = a - np.mean(a), b - np.mean(b)
    return float(np.dot(a, b) / max(np.linalg.norm(a)*np.linalg.norm(b), 1e-12))



def oversampled_peak(audio):
    return float(np.max(np.abs(resample_poly(audio,4,1,axis=0))))


def master_to_target(premaster, initial_lufs, target_lufs, scratch):
    """Fit integrated loudness behind a stereo true-peak guard."""
    interpolated=resample_poly(premaster,4,1,axis=0).reshape(len(premaster),4,2)
    envelope_peak=np.max(np.abs(interpolated),axis=(1,2))
    max_filter=maximum_filter1d(envelope_peak,size=1921)
    del interpolated,envelope_peak
    ceiling=10**(-2.2/20)
    headroom=10**(-1.85/20)

    def evaluate(gain_db):
        gain=10**(gain_db/20)
        limit=np.minimum(1,ceiling/np.maximum(max_filter*gain,1e-12))
        multiplier=gain*np.minimum(limit,smooth(limit,75))
        mastered=premaster*multiplier[:,None]
        measured_peak=oversampled_peak(mastered)
        trim=min(1.,headroom/max(measured_peak,1e-12))
        wav(scratch,mastered*trim)
        loudness=metrics(scratch)['integrated_lufs']
        scratch.unlink()
        return loudness,multiplier*trim

    gain=float(np.clip(target_lufs-initial_lufs,-24,36))
    lower,upper=None,None
    best=None
    for _ in range(13):
        actual,multiplier=evaluate(gain)
        error=target_lufs-actual
        if best is None or abs(error)<best[0]:
            best=(abs(error),gain,actual,multiplier)
        if abs(error)<=.20:
            break
        if error>0:
            lower=gain
        else:
            upper=gain
        next_gain=(lower+upper)/2 if lower is not None and upper is not None else (
            gain+math.copysign(max(2,abs(error)*2.5),error))
        next_gain=float(np.clip(next_gain,-24,36))
        if abs(gain-next_gain)<.05:
            break
        gain=next_gain
    _,gain,actual,multiplier=best
    return multiplier,{'search_gain_db':gain,'pcm_lufs':actual}

def work(source, planfile, out, rolesfile=None, *, target_lufs=-18, music_enabled=True):
    start_time = time.perf_counter()
    out.mkdir(parents=True, exist_ok=True)
    plan = read(planfile)
    hop = validate_plan(plan)
    f_total = plan['frames']
    count = hop * f_total
    roles = validate_roles(read(rolesfile) if rolesfile else {})
    speechdir = source / 'dialogue'
    original = speechdir / 'dialogue-mix.wav'
    manifest = read(speechdir / 'speech-timeline.json')
    if manifest['fps'] != plan['fps'] or manifest['durationFrames'] != f_total or manifest['sampleRate'] != RATE:
        raise ValueError('speech and animation disagree on scope or clock')
    with wave.open(str(original), 'rb') as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()) != (RATE, 1, 2, count):
            raise ValueError('approved PCM has unexpected layout')
        speech = np.frombuffer(w.readframes(count), '<i2').astype('float64') / 32768
    bounds = [(line['startSample'], line['endSample']) for line in manifest['lines']]
    if not bounds or any(not 0 <= a < b <= count for a,b in bounds):
        raise ValueError('invalid dialogue timing')
    duck = envelope(bounds, count)
    speech_l_r = np.tile(speech[:, None], (1, 2))
    t = np.arange(count) / hop
    frames = np.arange(f_total)
    motion = plan['listenerFrames']
    def frames_for(key):
        return np.asarray([f[key] for f in motion])
    def sample_frames(arr):
        return np.column_stack([np.interp(t, frames, u) for u in arr.T]) if arr.ndim == 2 else np.interp(t, frames, arr)
    listener = sample_frames(frames_for('position'))
    right = sample_frames(frames_for('right'))
    inside = smooth(sample_frames(frames_for('inside')), 90)
    tracks = {r: np.zeros((count, 2)) for r in ROLES}
    journal = []
    foreground_balance='ambienceSeed' in plan
    unbalanced_actions=np.zeros_like(tracks['actions']) if foreground_balance else None
    envelope_guide=np.zeros_like(tracks['actions']) if foreground_balance else None
    ignition_review=np.zeros((count,2))

    for cue in plan['cues']:
        kind = cue['kind']
        role = 'actions' if kind in POLICIES['actions'] else 'music'
        if kind in MARKERS or role=='music' and not music_enabled:
            continue
        if kind not in POLICIES[role]:
            raise ValueError(f'unhandled discrete cue: {kind}')
        pos = cue.get('position')
        fid = cue['id']
        asset = cue.get('asset') or select(kind, cue.get('surface'))
        if asset not in CATALOG or CATALOG[asset]['role']!=role:
            raise ValueError(f'{fid}: disallowed sound asset')
        offset = cue['frame'] * hop
        duration = ((cue['endFrame'] - cue['frame']) * hop / RATE
                    if kind in SUSTAIN and cue.get('endFrame') else None)
        variant_seed=seed(fid+str(cue['variant']) if 'variant' in cue else fid)
        sig = np.asarray(render(asset, variant_seed, duration), dtype=np.float64)[: count-offset]
        waveform_sha=hashlib.sha256(sig.astype('<f4').tobytes()).hexdigest()
        if not len(sig) or not np.isfinite(sig).all():
            raise ValueError(f'empty or invalid synth output {asset}')
        end = offset + len(sig)
        sl = slice(offset, end)
        level = POLICIES[role][kind] * roles.get(kind, 1) * (.65 + .35*cue.get('gain',1))
        if kind == 'footstep' and cue.get('gait') == 'run':
            level *= 1.19
        if cue.get('trajectory'):
            paths=np.asarray([r['position'] for r in cue['trajectory']])
            pos=np.column_stack([np.interp(np.arange(len(sig))/hop,np.arange(len(paths)),ax) for ax in paths.T])
        sig *= level
        audio, atten, pan = spatialize(sig, pos, listener[sl], right[sl], inside[sl], kind,.52 if target_lufs!=-18 else .78)
        if kind == 'footstep' and cue.get('surface') == 'car-floor':
            audio *= .78
        origin=listener[offset] if pos is None else np.asarray(pos)[0] if np.ndim(pos)>1 else np.asarray(pos)
        source_distance=float(np.linalg.norm(origin-listener[offset]))
        presentation_gain=1.
        if foreground_balance and role=='actions':
            unbalanced_actions[sl]+=audio
            presentation_gain=foreground_gain(kind,source_distance,cue.get('gait'))
            if kind in IMPORTANT:
                # The physical event drives the ambient envelope. Variations of
                # its Foley do not invalidate the independent ambience stem.
                template=np.asarray(render(asset,seed(fid),duration),dtype=np.float64)[:count-offset]
                guide_sl=slice(offset,offset+len(template))
                template_position=pos if np.ndim(pos)<=1 else pos[:len(template)]
                guide,_,_=spatialize(template*level,template_position,listener[guide_sl],right[guide_sl],inside[guide_sl],kind,.52)
                if kind=='footstep' and cue.get('surface')=='car-floor':
                    guide*=.78
                envelope_guide[guide_sl]+=guide*presentation_gain
            audio*=presentation_gain
        tracks[role][sl] += audio
        if kind in {'key-turn','starter','starter-decay'}:
            ignition_review[sl]+=audio
        active = np.flatnonzero(np.max(np.abs(audio), axis=1) > max(1e-5, np.max(np.abs(audio)) * .012))
        onset = int(active[0]) + offset if len(active) else None
        delay = (onset-offset) if onset is not None else None
        if level > 0 and kind not in {'run-breath', 'run-cloth', 'board-cloth'} and (onset is None or delay > hop):
            raise ValueError(f'{fid}: onset out of tolerance ({delay} samples)')
        journal.append({**cue, 'role':role, 'asset':asset, 'seed':variant_seed, 'sourceWaveformSha256':waveform_sha, 'plannedSample':offset,
                        'onsetSample':onset, 'onsetOffsetMs':round(1000*delay/RATE,4) if delay is not None else None,
                        'endSampleExclusive':end, 'initialPan':float(pan[0]), 'initialRangeGain':float(atten[0]),
                        'peakDbfs':db(np.max(np.abs(audio))),'sourceDistance':source_distance,
                        'foregroundGain':presentation_gain})

    def bed(cue, role):
        return np.asarray(render(select(cue), seed(cue), count/RATE), dtype=np.float64)[:count] * POLICIES[role][cue] * roles.get(cue,1)

    amb = tracks['atmosphere']
    atmosphere_report=None
    if 'ambienceSeed' in plan:
        field,atmosphere_report=profile_ambience([row['zone'] for row in motion],plan['ambienceGains'],
                                                  count,t,frames,plan['ambienceSeed'],
                                                  enclosure=[row['inside'] for row in motion],
                                                  outdoors=plan['ambienceExterior'])
        amb+=field
    else:
        for name in ('wind','city','birds'):
            a = bed(name, 'atmosphere')
            if len(a) < count:
                a = np.pad(a,(0,count-len(a)))
            b = sosfilt(butter(2, 720 if name == 'city' else 1100, fs=RATE, output='sos'), a)
            a = (1-inside)*a + (.16*inside)*b
            # Slight stereo spread without polarity inversion or a Haas delay on speech.
            skew = {'wind':.14,'city':-.19,'birds':.28}[name]
            amb += a[:,None] * np.sqrt([(1-skew)/2,(1+skew)/2])
    if not np.any(amb):
        raise ValueError('missing ambience')
    score = np.zeros(count)
    music_spans = [c for c in plan['cues'] if c['kind'] == 'score-bed']
    if music_enabled and not music_spans:
        raise ValueError('missing score span')
    for c in music_spans:
        begin, end = c['frame'] * hop, c.get('endFrame', f_total) * hop
        score[begin:end] = c.get('gain',1.)
    score = smooth(score, 30, 0)
    run = np.zeros(count)
    for c in plan['cues']:
        if c['kind'] == 'run-breath' and c.get('endFrame'):
            a,b = c['frame']*hop,c['endFrame']*hop
            run[a:b] = np.linspace(.22, 1, b-a)
    intensity = smooth(run, 110)
    music_asset=plan.get('musicAsset','music')
    if music_asset not in ('music','music-relief'):
        raise ValueError('unsupported score selection')
    base=(np.asarray(render(music_asset,seed(music_asset),count/RATE),dtype=np.float64)[:count] *
          POLICIES['music']['music'] * roles.get('music',1)) if music_enabled else np.zeros(count)
    if len(base) < count:
        base=np.pad(base,(0,count-len(base)))
    bright = sosfilt(butter(2, 1100, btype='highpass', fs=RATE, output='sos'), base)
    seconds=np.arange(count)/RATE
    phase=np.cumsum(3.9+3.1*intensity)/RATE
    tick=np.exp(-7*(phase % 1)) * (np.sin(2*np.pi*196*seconds)+.29*np.sin(2*np.pi*392*seconds))
    tracks['music'] += ((base*(.73 + .33*intensity)+bright*(.65*intensity)+.026*intensity*tick) * score)[:,None] * np.sqrt([.58,.42])
    tracks['music'] *= (1 - .79 * duck[:,None])
    if 'ambienceGains' in plan and atmosphere_report is None:
        profiles=plan['ambienceGains']
        zone_gain=np.asarray([profiles[row['zone']] for row in motion],dtype=float)
        indoor=smooth(sample_frames(np.asarray([row['zone'] in ('room','car') for row in motion],dtype=float)),120)
        room=bed('room-air','atmosphere')[:count]
        amb+=room[:,None]*indoor[:,None]*np.sqrt(.5)
        amb *= smooth(sample_frames(zone_gain),100)[:,None]
    amb *= (1 - .46 * duck[:,None])
    tracks['actions'] *= (1 - .19 * duck[:,None])
    if foreground_balance:
        unbalanced_actions *= (1 - .19 * duck[:,None])
        envelope_guide *= (1 - .19 * duck[:,None])
        tracks['atmosphere'],masking=balance(amb,unbalanced_actions,tracks['actions'],envelope_guide,
                                             [x for x in journal if x['role']=='actions'],RATE)
        dump(out/'foley-masking.json',masking)
    for key in tracks:
        # Keep all buses independently usable and avoid non-zero final sample.
        fade=int((.24 if atmosphere_report and key in ('atmosphere','music') else .025)*RATE)
        tracks[key][-fade:] *= np.linspace(1,0,fade)[:,None]
        wav(out/f'{key}.wav', tracks[key])
    if np.any(ignition_review):
        motor=[x for x in journal if x['kind'] in {'key-turn','starter','starter-decay'}]
        start=min(x['plannedSample'] for x in motor)
        stop=max(x['endSampleExclusive'] for x in motor)
        wav(out/'starter-review.wav',ignition_review[start:min(count,stop+round(.15*RATE))])
    shutil.copyfile(original,out/'speech.wav')
    premaster = speech_l_r + sum(tracks.values())
    premix = out/'premaster.wav'
    wav(premix,premaster)
    raw = metrics(premix)
    premix.unlink()
    without_music=premaster-tracks['music']
    calibration={}
    if target_lufs==-18:
        gain_db=min(target_lufs-raw['integrated_lufs'],-1.7-raw['true_peak_dbtp'])
        multiplier=np.full(count,10**(gain_db/20))
        alternative_gain=multiplier
    else:
        multiplier,calibration['full']=master_to_target(premaster,raw['integrated_lufs'],target_lufs,premix)
        gain_db=calibration['full']['search_gain_db']
        alternative_gain=multiplier
        preview=without_music*alternative_gain[:,None]
        peak=oversampled_peak(preview)
        wav(premix,preview)
        compare_lufs=metrics(premix)['integrated_lufs']
        premix.unlink()
        if not -15.75<=compare_lufs<=-14.25 or peak>10**(-1.85/20):
            wav(premix,without_music)
            raw_alt=metrics(premix)['integrated_lufs']
            premix.unlink()
            alternative_gain,calibration['no-music']=master_to_target(without_music,raw_alt,target_lufs,premix)
        else:
            calibration['no-music']={'shared_with':'full','pcm_lufs':compare_lufs}
    full=premaster*multiplier[:,None]
    alt=without_music*alternative_gain[:,None]
    mono = np.mean(full, axis=1)
    variants = {'full':full,'no-music':alt,'mono':mono}
    applied={'full':multiplier,'no-music':alternative_gain}
    report = {'sourceSpeechSha256':hashlib.sha256(original.read_bytes()).hexdigest(),
              'fps':plan['fps'],'frames':f_total,'sampleRate':RATE,'samples':count,
              'masterLinearGain':10**(gain_db/20),'masterGainDb':gain_db,'minimumAppliedGain':float(multiplier.min()),
              'targetLufs':target_lufs,'premaster':raw,'calibration':calibration,
              'musicDuckingDb':db(.21),'atmosphereDuckingDb':db(.54),'actionDuckingDb':db(.81), 'metrics':{}}
    # Ensure layers are not near silent and compare at dialogue sample offsets.
    for key,audio in {'speech':speech,**tracks}.items():
        if key=='music' and not music_enabled:
            continue
        if rms(audio) < .001:
            raise ValueError(f'silent or unusably quiet bus: {key}')
        report['metrics'][key]=metrics(out/f'{key}.wav')
    accepted = source/'ServGo-SOL-04.mp4'
    expected = canonical_video_hash(accepted)
    report['h264ElementarySha256'] = expected
    for name,audio in variants.items():
        if np.max(np.abs(audio)) >= 1 or oversampled_peak(audio) > 10**(-1.3/20):
            raise ValueError(f'{name}: samples or oversampled peak out of bounds')
        path = out/f'mix-{name}.wav'
        wav(path,audio)
        report['metrics'][f'pcm-{name}']=metrics(path)
        if name == 'mono':
            continue
        target = out/('ServGo-SOL-05.mp4' if name == 'full' else 'ServGo-SOL-05-no-music.mp4')
        mux(accepted,path,target)
        if canonical_video_hash(target) != expected:
            raise ValueError('H.264 picture stream changed')
        streams=json.loads(execute(['ffprobe','-v','error','-count_frames','-show_streams','-of','json',target]).stdout)['streams']
        v,a=next(s for s in streams if s['codec_type']=='video'),next(s for s in streams if s['codec_type']=='audio')
        if [v['width'],v['height'],int(v['nb_read_frames']),v['avg_frame_rate'],a['channels'],int(a['sample_rate'])] != [720,1280,f_total,f"{plan['fps']}/1",2,RATE]:
            raise ValueError('container layout changed')
        if abs(float(v['duration'])-count/RATE) > .001 or abs(float(a['duration'])-count/RATE) > .001:
            raise ValueError('container duration changed')
        decoded=decode(target)
        if len(decoded) < count:
            raise ValueError('AAC shorter than source')
        decoded=decoded[:count]
        quality=metrics(target)
        oversampled=db(oversampled_peak(decoded))
        if quality['true_peak_dbtp'] > -1 or oversampled > -1:
            raise ValueError(f'{name}: decoded true peak too high {quality}')
        fidelity=correlation(decoded.mean(axis=1),audio.mean(axis=1))
        if fidelity < .98:
            raise ValueError(f'{name}: decoded mix correlation {fidelity:.5f}')
        ratios=[]
        for begin,finish in bounds:
            orig=speech[begin:finish]*applied[name][begin:finish]
            observed=decoded[begin:finish].mean(axis=1)
            ratio=db(rms(orig)/max(rms(observed-orig),1e-12))
            ratios.append({'startSample':begin,'endSample':finish,'voiceOverOtherDb':ratio,
                           'correlation':correlation(orig,observed)})
            if ratio < 9 or ratios[-1]['correlation'] < .93:
                raise ValueError(f'{name}: speech mask or shortfall {ratios[-1]}')
        report['metrics'][f'mp4-{name}']={**quality,'oversampledPeakDbtp':oversampled,
            'decodedSamples':len(decoded),'correlation':fidelity,'dialogue':ratios,
            'targetRangeMet':-16<=quality['integrated_lufs']<=-14}
    if not np.isfinite(mono).all() or rms(mono) < .65 * rms(full):
        raise ValueError('mono fold-down shows substantial cancellation')
    outside={name:report['metrics'][name]['integrated_lufs'] for name in ('mp4-full','mp4-no-music')
             if not report['metrics'][name]['targetRangeMet']}
    if target_lufs!=-18 and outside:
        dump(out/'loudness-and-verification.json',report)
        raise ValueError(f'Decoded audio outside requested SOL-09 loudness band: {outside}')
    report['monoFoldDownLossDb']=db(rms(mono)/rms(full))
    report['maxTransientSyncOffsetMs']=max(
        (j['onsetOffsetMs'] for j in journal if j['onsetOffsetMs'] is not None and
        j['kind'] not in {'run-breath','run-cloth','board-cloth'}),default=0)
    if report['maxTransientSyncOffsetMs'] > 1000/plan['fps']:
        raise ValueError('audio onset exceeds one frame')
    if atmosphere_report:
        dump(out/'ambience-profile.json',atmosphere_report)
    report['wallSeconds']=time.perf_counter()-start_time
    dump(out/'loudness-and-verification.json',report)
    catalog=provenance()
    (out/'CREDITS.txt').write_text(CREDIT+'\n',encoding='utf-8')
    ambience_assets=set(atmosphere_report['assets']) if atmosphere_report else {'wind','city','birds'} | (
        {'room-air'} if 'ambienceGains' in plan else set())
    dump(out/'sound-catalog.json',{'library':catalog,'used':sorted({x['asset'] for x in journal} |
         ambience_assets | ({music_asset} if music_enabled else set()))})
    dump(out/'synchronization.json',{'sampleRate':RATE,'fps':plan['fps'],'cues':journal,
        'markers':[c for c in plan['cues'] if c['kind'] in MARKERS],'speech':manifest['lines']})
    shutil.copyfile(planfile, out/'engine-audio-plan.json')
    shutil.copyfile(speechdir/'subtitles-ru.srt',out/'subtitles-ru.srt')
    print(json.dumps(report,ensure_ascii=False))


if __name__ == '__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--source',type=Path,required=True)
    p.add_argument('--plan',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--roles',type=Path)
    a=p.parse_args()
    work(a.source,a.plan,a.out,a.roles)
