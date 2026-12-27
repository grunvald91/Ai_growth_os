"""Exact V4 completed repair: encrypted human-authored patch and one factual review."""
import base64
import hashlib
import json
import re
import stat
import subprocess
from sqlalchemy import select
from app.models.domain import AgentRun
from .checkpoints import CheckpointStore
from .motion_direction import MotionStoryboard
from .contracts import factual_narrations
from collections import Counter
from .runtime import ReadinessError
from .science import ScienceSources, FactReview, _story_digest, _evidence_digest
from .story_validation import story_text_issues, story_text_metrics

MARKER_V4 = "owner-chat-completed-content-repair-20261227-v4"
DIR_NAME_V4 = "completed-content-repair-v4"
INPUT_DIR_V4 = DIR_NAME_V4 + "-input"
UIUC_URL = "https://van.physics.illinois.edu/ask/listing/28800"
UIUC_EXCERPT = ("The salt NaCl dissolves in water forming Na^{+} and Cl^{-} ions. "
                "Some ice melts because it's above that new freezing point.")


def repair_sources(sources):
    rows=[dict(row) for row in sources.sources]
    if [r["id"] for r in rows]!=["UW_NACL","FHWA_NACL","MNDOT_NACL","MNDOT_TIME"]:
        raise ReadinessError("repair_source_invalid")
    rows[2]["claim"] += (" When the pavement temperature drops below 15° F the effectiveness of salt is decreased significantly."
        " ... prior to a storm to prevent the snow/ice from bonding")
    rows.append({"id":"WEB_UIUC_NACL","url":UIUC_URL,"claim":UIUC_EXCERPT})
    return ScienceSources(sources=rows)


def apply_private_patch(original, request, patch):
    """Only new authored text; preserve motion, CTA, roles, formula and order."""
    from .completed_repair import _validate_initial_draft, REPAIRED_ROLES
    if (not isinstance(patch,dict) or set(patch)!={"scenes","packaging"}
            or request.cta_position!="end" or not original.packaging
            or tuple(original.packaging.roles or ())!=REPAIRED_ROLES
            or [len(s.beats) for s in original.scenes]!=[2,2,2,2,3]
            or not isinstance(patch["scenes"],list) or len(patch["scenes"])!=5):
        raise ReadinessError("repair_source_invalid")
    data=original.model_dump()
    for scene,update in zip(data["scenes"],patch["scenes"]):
        if (not isinstance(update,dict) or set(update)!={"title","beats"}
                or not isinstance(update["title"],str)
                or not isinstance(update["beats"],list) or len(update["beats"])!=2):
            raise ReadinessError("repair_source_invalid")
        scene["title"]=update["title"]
        for beat,edits in zip(scene["beats"][:2],update["beats"]):
            if (not isinstance(edits,dict) or set(edits)!={"label","narration","visual"}
                    or any(not isinstance(v,str) for v in edits.values())):
                raise ReadinessError("repair_source_invalid")
            beat.update(edits)
    packaging=patch["packaging"]
    if (not isinstance(packaging,dict) or set(packaging)!={
            "central_question","central_answer","visual_payoff","youtube_title"}
            or any(not isinstance(v,str) for v in packaging.values())):
        raise ReadinessError("repair_source_invalid")
    data["packaging"].update(packaging)
    result=MotionStoryboard.model_validate(data)
    metrics=story_text_metrics(result,request)
    if (result.scenes[-1].beats[-1]!=original.scenes[-1].beats[-1]
            or metrics.scenes!=5 or metrics.factual_beats!=10
            or not 100<=metrics.factual_words<=155 or story_text_issues(result,request)):
        raise ReadinessError("repair_source_invalid")
    _validate_initial_draft(result,request)
    return result


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def decrypt_patch(directory,ciphertext,expected_cipher,expected_plain,expected_cert):
    """No clear text file/log. Verify fingerprints and recipient key."""
    if any(not isinstance(x,str) or not re.fullmatch(r"[0-9a-f]{64}",x)
           for x in (expected_cipher,expected_plain,expected_cert)):
        raise ReadinessError("repair_source_invalid")
    if not isinstance(ciphertext,str) or not 0<len(ciphertext)<=48_000:
        raise ReadinessError("repair_source_invalid")
    key,cert=directory/"key.pem",directory/"cert.pem"
    if (directory.is_symlink() or not directory.is_dir()
            or stat.S_IMODE(directory.stat().st_mode)!=0o700
            or key.is_symlink() or cert.is_symlink() or not key.is_file() or not cert.is_file()
            or stat.S_IMODE(key.stat().st_mode)!=0o600
            or not 0<key.stat().st_size<=8192 or not 0<cert.stat().st_size<=8192
            or _sha(cert.read_bytes())!=expected_cert):
        raise ReadinessError("repair_source_invalid")
    try:
        raw=base64.b64decode(ciphertext,validate=True)
        if _sha(raw)!=expected_cipher: raise ValueError("ciphertext")
        def run(args,content=None):
            return subprocess.run(["openssl",*args],input=content,capture_output=True,
                                  check=True,timeout=10).stdout
        run(["x509","-noout","-checkend","0","-in",str(cert)])
        if run(["pkey","-in",str(key),"-pubout"])!=run(["x509","-in",str(cert),"-pubkey","-noout"]):
            raise ValueError("recipient")
        result=run(["cms","-decrypt","-binary","-inform","DER","-recip",str(cert),"-inkey",str(key)],raw)
        if not 0<len(result)<=30_000 or _sha(result)!=expected_plain: raise ValueError("plaintext")
        return json.loads(result)
    except (ValueError,subprocess.SubprocessError,OSError) as exc:
        raise ReadinessError("repair_source_invalid") from exc


def completed_proof(db,task,source,previous,current):
    """Exactly one prior v2 502 + three completed v3 paid calls; never refund."""
    from .completed_repair import RUN_PREFIX,_failed_review_proof,_grant_row,MARKER_V2,_json,digest
    prior=_grant_row(db,source,MARKER_V2)
    if prior is None: raise ReadinessError("repair_source_invalid")
    rows=list(db.scalars(select(AgentRun).where(AgentRun.task_id==task.id,
                    AgentRun.agent_name.like(RUN_PREFIX+"%"))))
    old=[r for r in rows if r.input_references==[str(source.id),str(prior.id)]]
    v3=[r for r in rows if r.input_references==[str(source.id),str(previous.id)]]
    new=[r for r in rows if current is not None and (r.input_references or [])[:2]==[str(source.id),str(current.id)]]
    if len(old)!=1 or len(v3)!=3 or len(rows)!=4+len(new):
        raise ReadinessError("repair_source_invalid")
    if _failed_review_proof(old[0],source.id,prior.id)!=json.loads(previous.reason).get("prior_failed_review"):
        raise ReadinessError("repair_source_invalid")
    expected={"science_review":"grok-4.7","science_correction":"kimi-k3","science_corrected_review":"grok-4.7"}
    proof=[]
    for run in sorted(v3,key=lambda r:r.agent_name):
        stage=run.agent_name.removeprefix(RUN_PREFIX)
        traces=run.output_references or []
        if (stage not in expected or run.model!=expected[stage] or run.provider!="configured_text"
                or run.status!="completed" or not run.started_at or not run.finished_at
                or len(traces)!=1 or not isinstance(traces[0],dict)
                or traces[0].get("kind")!="whiteboard_provider_attempt"
                or traces[0].get("requested_model")!=run.model or traces[0].get("http_status")!=200):
            raise ReadinessError("repair_source_invalid")
        proof.append({"id":str(run.id),"stage":stage,"trace_digest":digest(_json(traces))})
    if {x["stage"] for x in proof}!=set(expected):
        raise ReadinessError("repair_source_invalid")
    return proof,rows


def new_grant(db,task,source,root,candidate,original_sources,base,current,
              *,ciphertext,cipher_sha,patch_sha,cert_sha):
    from .completed_repair import (_grant_row,MARKER_V3,DIR_NAME_V3,_verify_grant,_sha as file_sha,
        digest,CAP,RESERVE_REVIEWER,output_hashes,JobRequest)
    previous=_grant_row(db,source,MARKER_V3)
    if previous is None: raise ReadinessError("repair_source_invalid")
    old=json.loads(previous.reason)
    _verify_grant(db,task,source,previous,old,successor_id=current.id if current else None)
    proof,_=completed_proof(db,task,source,previous,current)
    if (any(old.get(k)!=v for k,v in base.items() if k!="candidate_request_digest")
            or old.get("prior_candidate_request_digest")!=base["candidate_request_digest"]
            or RESERVE_REVIEWER not in candidate.storyboard_reserves
            or output_hashes(root/"output")!=old["prior_outputs"]):
        raise ReadinessError("repair_source_invalid")
    prior=root/DIR_NAME_V3
    if (prior.is_symlink() or (prior/"output").is_symlink() or not (prior/"output").is_dir()
            or any((prior/"output").iterdir()) or (prior/"prepared.json").exists()):
        raise ReadinessError("repair_source_invalid")
    manifest_sha=file_sha(prior/"stages"/"manifest.json",limit=64_000)
    store=CheckpointStore(prior/"stages",candidate.request,models=candidate.models.model_dump(),
                          visual_review=True,image_provider="claudehub")
    original=MotionStoryboard.model_validate_json(store.load("storyboard",limit=64_000))
    corrected=MotionStoryboard.model_validate_json(store.load("science-corrected-storyboard",limit=64_000))
    corrected_sources=ScienceSources.model_validate_json(store.load("science-corrected-sources",limit=64_000))
    review=FactReview.model_validate_json(store.load("science-corrected-review",limit=64_000))
    if (digest(original.model_dump_json())!=old["repaired_draft_sha256"]
            or corrected.scenes[-1].beats[-1]!=original.scenes[-1].beats[-1]
            or corrected_sources!=original_sources
            or review.evidence_story_digest!=_story_digest(corrected)
            or review.evidence_request_digest!=_evidence_digest(candidate.request)
            or Counter(" ".join(x.claim.split()) for x in review.findings)!=Counter(" ".join(x.split()) for x in factual_narrations(corrected,candidate.request))
            or set(review.verified_source_ids)!={x["id"] for x in corrected_sources.sources}
            or {x.get("id"):x.get("url") for x in review.source_links}!={x["id"]:x["url"] for x in corrected_sources.sources}
            or sum(x.verdict=="contradicted" for x in review.findings)!=2
            or sum(x.verdict=="unverified" for x in review.findings)!=2 or len(review.findings)!=10):
        raise ReadinessError("repair_source_invalid")
    revised=apply_private_patch(corrected,candidate.request,
                               decrypt_patch(root/INPUT_DIR_V4,ciphertext,cipher_sha,patch_sha,cert_sha))
    updated_sources=repair_sources(corrected_sources)
    candidate=JobRequest.model_validate(candidate.model_copy(update={"storyboard_reserves":[]}).model_dump())
    data={**old,"revision":4,"prior_v3_grant_id":str(previous.id),"prior_v3_grant_digest":digest(previous.reason),
          "prior_v3_manifest_sha256":manifest_sha,"prior_completed_proof":proof,
          "prior_attempts":4,"max_new_attempts":CAP-4,"author_reserve":[],
          "ciphertext_sha256":cipher_sha,"manual_patch_sha256":patch_sha,"recipient_sha256":cert_sha,
          "manual_story_sha256":digest(revised.model_dump_json()),
          "manual_sources_sha256":digest(updated_sources.model_dump_json()),
          "candidate_request_digest":digest(candidate.model_dump_json())}
    return revised,candidate,updated_sources,data


def verify_grant(db,task,source,grant,data):
    from .completed_repair import _grant_row,MARKER_V3,_verify_grant,digest,CAP
    previous=_grant_row(db,source,MARKER_V3)
    if previous is None or str(previous.id)!=data.get("prior_v3_grant_id") or digest(previous.reason)!=data.get("prior_v3_grant_digest"):
        raise ReadinessError("repair_source_invalid")
    old=json.loads(previous.reason)
    _verify_grant(db,task,source,previous,old,successor_id=grant.id)
    proof,rows=completed_proof(db,task,source,previous,grant)
    changed={"revision","prior_attempts","max_new_attempts","candidate_request_digest","author_reserve"}
    if (any(data.get(k)!=v for k,v in old.items() if k not in changed)
            or data.get("prior_completed_proof")!=proof or data.get("prior_attempts")!=4
            or data.get("max_new_attempts")!=CAP-4 or data.get("author_reserve")!=[]
            or any(not re.fullmatch(r"[0-9a-f]{64}",str(data.get(k,""))) for k in (
                "prior_v3_manifest_sha256","ciphertext_sha256","manual_patch_sha256","recipient_sha256",
                "manual_story_sha256","manual_sources_sha256","candidate_request_digest"))):
        raise ReadinessError("repair_source_invalid")
    return rows
