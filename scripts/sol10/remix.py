"""Invoke the existing local mixer in an isolated process."""
from pathlib import Path
import sys
import json


def main(source,target):
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'sol05'))
    from mix import work
    work(source,source/'mix-input.json',target,source/'mix-settings.json',target_lufs=-15,
         music_enabled=json.loads((source/'mix-input.json').read_text()).get('musicEnabled',True))


if __name__=='__main__':
    main(*map(Path,sys.argv[1:]))
