"""Re-encode only after the renderer has produced the affected frames."""
from pathlib import Path
from app.content.sol10.media import decode,ff


def splice(src,folder,spans,dest,*,silent=False):
    cmd = ['-i',src]
    graph,parts = [],[]
    first = 0
    for i,(lo,hi) in enumerate(spans,1):
        if not first<=lo<hi:
            raise ValueError('overlapping replacement windows')
        if lo>first:
            graph.append(f'[0:v]trim=start_frame={first}:end_frame={lo},setpts=PTS-STARTPTS,setsar=1[old{i}]')
            parts.append(f'[old{i}]')
        cmd.extend(['-framerate','24','-start_number',str(lo),'-i',Path(folder)/'%d.png'])
        graph.append(f'[{i}:v]trim=end_frame={hi-lo},format=yuv420p,setsar=1,setpts=PTS-STARTPTS[new{i}]')
        parts.append(f'[new{i}]')
        first = hi
    if silent:
        from app.content.sol10.delivery import video_frames
        meta={'frames':len(video_frames(src))}
        audio=None
    else:
        meta,_,audio = decode(Path(src).read_bytes())
    if not first or first>meta['frames']:
        raise ValueError('outside source stream')
    if first<meta['frames']:
        graph.append(f'[0:v]trim=start_frame={first},setpts=PTS-STARTPTS,setsar=1[last]')
        parts.append('[last]')
    graph.append(''.join(parts)+f'concat=n={len(parts)}:v=1:a=0[v]')
    audio_args=['-an'] if silent else ['-map','0:a:0','-c:a','copy']
    ff(*cmd,'-filter_complex',';'.join(graph),'-map','[v]',*audio_args,'-map_metadata','0',
       '-c:v','libx264','-r','24','-preset','veryfast','-crf','16',dest)
    if silent:
        if len(video_frames(dest))!=meta['frames']:
            raise ValueError('staged picture clock changed')
        return
    after,_,pcm = decode(Path(dest).read_bytes())
    if after!=meta or audio.tobytes()!=pcm.tobytes():
        raise ValueError('splice changed the clock or decoded audio')

