"""Read the SOL-03 seven-segment mesh in decoded pixels, including viewer orientation."""
import numpy as np

# Correspondences in SOL-03 emission order. Markers locate the plane only.
SEGMENTS = dict(a=(0,-24),g=(0,0),d=(0,24),f=(-11,-12),b=(11,-12),e=(-11,12),c=(11,12))
MASKS = ['abcdef','bc','abdeg','abcdg','bcfg','acdfg','acdefg','abc','abcdefg','abcdfg']
REVERSE = str.maketrans('abcdefg','defabcg')


def project(image,trace):
    h,w,_ = image.shape
    points = [(cx+dx,y,k,k in MASKS[int(digit)]) for cx,digit in
              zip((-48,-19,19,48),trace['watch_readout'].replace(':',''))
              for k,(dx,y) in SEGMENTS.items()]
    markers = [m['ndc'] for m in trace['keyEvents'] if m['marker'].startswith('dial-')]
    local = [(x,y) for x,y,k,on in points if on]
    if len(markers)!=len(local) or len(local)<4:
        return None
    matrix,target = [],[]
    for (x,y),(u,v,_) in zip(local,markers):
        u,v = (u+1)*w/2,(1-v)*h/2
        matrix.extend(([x,y,1,0,0,0,-u*x,-u*y],[0,0,0,x,y,1,-v*x,-v*y]))
        target.extend((u,v))
    coeff,_,rank,_ = np.linalg.lstsq(matrix,target,rcond=None)
    if rank<8:
        return None
    transform = np.r_[coeff,1].reshape(3,3)
    def xy(x,y):
        a,b,c = transform@[x,y,1]
        return a/c,b/c
    left,right = xy(-48,0),xy(48,0)
    if abs(right[0]-left[0])<35:
        return None
    inverted = bool(left[0]>right[0])
    masks = ['']*4
    for i,(x,y,k,_) in enumerate(points):
        u,v = map(int,xy(x,y))
        if not (1<=u<w-1 and 1<=v<h-1):
            return None
        r,g,b = image[v-1:v+2,u-1:u+2].astype(int).transpose(2,0,1)
        if ((g>130)&(g-r>15)&(g-b>50)).any():
            masks[i//7] += k
    if inverted:
        masks = [s.translate(REVERSE) for s in reversed(masks)]
    digits = [''.join(sorted(s)) for s in masks]
    value = ''.join(str(MASKS.index(d)) if d in MASKS else '?' for d in digits)
    return dict(reading=value[:2]+':'+value[2:],inverted=inverted,segments=digits)


def inspect_dials(path,trace):
    from .media import ff
    selected = [r for r in trace if r['watch_readout']]
    if not selected:
        return []
    # Bound raw frame memory and check every readable frame, including cut edges.
    results = []
    for offset in range(0,len(selected),12):
        samples = selected[offset:offset+12]
        expr = '+'.join('eq(n,'+str(r['f'])+')' for r in samples)
        raw = ff('-i',path,'-vf',"select='"+expr+"',scale=720:1280",'-vsync','0','-pix_fmt','rgb24','-f','rawvideo','-')
        frames = np.frombuffer(raw,np.uint8).reshape(-1,1280,720,3)
        for i,r in enumerate(samples):
            results.append(dict(f=r['f'],rendered=project(frames[i],r) if i<len(frames) else None))
    return results

