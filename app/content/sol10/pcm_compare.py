"""Verify numerical equivalence of a mono line against a separately staged bus."""
from array import array
from hashlib import sha256
from io import BytesIO
import sys
import wave


def line_window(dialogue, start, end):
    with wave.open(str(dialogue), 'rb') as src:
        if (src.getnchannels(), src.getsampwidth(), src.getframerate()) != (1, 2, 48000):
            return b''
        if not 0 <= start < end <= src.getnframes():
            return b''
        src.setpos(start)
        buf = BytesIO()
        with wave.open(buf, 'wb') as out:
            out.setparams(src.getparams())
            out.writeframes(src.readframes(end - start))
        return buf.getvalue()


def compare_pcm(raw, window, approved_sha):
    # The independent window must reproduce the original signed-off WAV exactly.
    # Reject offsets, changed headers, gain fitting, padding and time stretching.
    if not window or sha256(window).hexdigest() != approved_sha:
        return None
    if len(raw) != len(window) or raw[:44] != window[:44] or len(raw) <= 44:
        return None
    a, b = (array('h', x[44:]) for x in (raw, window))
    if sys.byteorder != 'little':
        a.byteswap()
        b.byteswap()
    errors = [abs(x-y) for x,y in zip(a,b)]
    power = sum(y*y for y in b)
    noise = sum(e*e for e in errors)
    # Both bounds must hold, even for one transient or a very quiet reference.
    return dict(samples=len(b), peak_lsb=max(errors), different=sum(e!=0 for e in errors),
                equivalent=bool(power and max(errors)<=16 and noise*1_000_000<=power))

