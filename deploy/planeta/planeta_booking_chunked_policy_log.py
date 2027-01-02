#!/usr/bin/env python3
"""Bounded canonical public metadata records for held v2 image policy handoff."""
import datetime as dt,json,sys
import planeta_booking_chunked_receiver as rec
MAX_LINE=768
HEAD="HELD_RECEIVER_POLICY_HEADER"
CHUNK="HELD_RECEIVER_POLICY_CHUNK"
END="HELD_RECEIVER_POLICY_END"
def line(prefix,obj):
    rec.need(isinstance(prefix,str) and prefix in (HEAD,CHUNK,END,"HELD_TRANSFER_METADATA"))
    text=prefix+" "+rec.canon(obj).decode("ascii")
    rec.need(len(text.encode("ascii"))<=MAX_LINE)
    return text
def records(policy,now):
    rec.verify(policy,now)
    digest=rec.sha(rec.canon(policy));rows=policy["chunks"]
    header={k:v for k,v in policy.items() if k!="chunks"}
    yield line(HEAD,{"policy":header,"chunk_count":len(rows),"policy_sha256":digest})
    for row in rows:yield line(CHUNK,{"nonce":policy["nonce"],"chunk":row})
    yield line(END,{"nonce":policy["nonce"],"chunk_count":len(rows),"policy_sha256":digest})
def parse_line(raw,prefix):
    rec.need(isinstance(raw,str) and len(raw.encode("ascii"))<=MAX_LINE and raw.startswith(prefix+" "))
    obj=json.loads(raw[len(prefix)+1:],object_pairs_hook=rec.unique)
    rec.need(raw==line(prefix,obj))
    return obj
def reconstruct(lines,now):
    rec.need(isinstance(lines,list) and 3<=len(lines)<=130)
    h=parse_line(lines[0],HEAD)
    rec.need(isinstance(h,dict) and set(h)=={"policy","chunk_count","policy_sha256"} and type(h["chunk_count"]) is int and 1<=h["chunk_count"]<=128 and len(lines)==h["chunk_count"]+2 and rec.valid_hash(h["policy_sha256"]))
    p=h["policy"]
    rec.need(isinstance(p,dict) and "chunks" not in p and isinstance(p.get("nonce"),str) and rec.NONCE.fullmatch(p["nonce"]))
    rows=[]
    for i,raw in enumerate(lines[1:-1]):
        x=parse_line(raw,CHUNK)
        rec.need(isinstance(x,dict) and set(x)=={"nonce","chunk"} and x["nonce"]==p["nonce"] and isinstance(x["chunk"],dict) and type(x["chunk"].get("index")) is int and x["chunk"]["index"]==i)
        rows.append(x["chunk"])
    f=parse_line(lines[-1],END)
    rec.need(isinstance(f,dict) and type(f.get("chunk_count")) is int and f=={"nonce":p["nonce"],"chunk_count":h["chunk_count"],"policy_sha256":h["policy_sha256"]})
    policy={**p,"chunks":rows}
    rec.need(rec.sha(rec.canon(policy))==h["policy_sha256"])
    rec.verify(policy,now)
    return policy,h["policy_sha256"]
def main():
    rec.need(len(sys.argv)==1)
    limit=130*(MAX_LINE+1)
    raw=sys.stdin.buffer.read(limit+1);rec.need(0<len(raw)<=limit)
    lines=raw.decode("ascii").splitlines()
    p,d=reconstruct(lines,dt.datetime.now(dt.timezone.utc))
    print(rec.canon({"policy":p,"policy_sha256":d}).decode("ascii"))
if __name__=="__main__":
    try:main()
    except Exception:print("HELD_POLICY_LOG_REFUSED",file=sys.stderr);sys.exit(2)
