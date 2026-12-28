"""Re-encode the local SOL-08 insert with unchanged audio and verify the actual MP4."""
import json
from pathlib import Path
import sys
import shutil

from app.content.sol10.dial import inspect_dials
from app.content.sol10.media import decode,ff
from app.content.sol10.pipeline import read


def replace_hold(src,folder):
    temp = folder/'insert'
    samples = read(temp/'probes.json')
    start = samples[0]['f']
    stop = start+len(samples)
    assert [r['f'] for r in samples]==list(range(start,stop))
    after = folder/'candidate.mp4'
    # Concat the three video streams on frame boundaries, copying the original AAC.
    graph = (f'[0:v]split=2[a][b];[a]trim=end_frame={start},setpts=PTS-STARTPTS[first];'
             f'[b]trim=start_frame={stop},setpts=PTS-STARTPTS[last];'
             '[1:v]format=yuv420p,setsar=1, setpts=PTS-STARTPTS[detail];'
             '[first][detail][last]concat=n=3:v=1:a=0[v]')
    ff('-i',src,'-framerate','24','-start_number',str(start),'-i',temp/'%d.png',
       '-filter_complex',graph,'-map','[v]','-map','0:a:0','-c:a','copy','-c:v','libx264',
       '-r','24','-preset','veryfast','-crf','16',after)
    prev,_,audio = decode(src.read_bytes())
    meta,_,actual = decode(after.read_bytes())
    assert meta==prev and actual.tobytes()==audio.tobytes(), (meta,prev)
    readings = inspect_dials(after,samples)
    assert readings and all(x['rendered'] and not x['rendered']['inverted'] and
        x['rendered']['reading']==samples[0]['watch_readout'] for x in readings),readings
    ff('-i',after,'-vf',f"select='eq(n,{start})'",'-frames:v','1',folder/'candidate.png')
    (folder/'candidate.json').write_text(json.dumps(dict(start=start,end_exclusive=stop,
        rendered_frames=len(samples),decoded=meta,readings=readings,unchanged_audio=True,
        status='review_required',scope='insert only, no automatic publication'),indent=2))
    shutil.rmtree(temp)


if __name__=='__main__':
    inputs,out = map(Path,sys.argv[1:])
    replace_hold(inputs/'not-today/final/not-today.mp4',out/'1')
