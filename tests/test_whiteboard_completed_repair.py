"""Offline fixture tests for the operator: no provider, no production access."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.content.whiteboard import completed_repair as repair
from app.content.whiteboard.jobs import digest, job_directory, RESUME_ACTION
from app.content.whiteboard.runtime import ReadinessError, WhiteboardModels
from app.models.domain import AgentRun, Approval, Artifact, ArtifactStatus, Task, TaskStatus
from test_whiteboard_jobs import environment, new_job, client


def _output(directory, tag):
    directory.mkdir(parents=True)
    for name in repair.OUTPUT_NAMES:
        (directory / name).write_bytes((tag + ":" + name).encode())
    return repair.output_hashes(directory)


def test_exchange_preserves_all_previous_files(tmp_path):
    live, candidate = tmp_path / "live", tmp_path / "candidate"
    old = _output(live, "old")
    new = _output(candidate, "new")
    repair.exchange_output(live, candidate)
    assert repair.output_hashes(live) == new
    assert repair.output_hashes(candidate) == old
    repair.exchange_output(live, candidate)
    assert repair.output_hashes(live) == old


def test_ledger_counts_failed_attempts_and_rejects_duplicate_science(environment, monkeypatch):
    factory, settings, product_id, _ = environment
    task_id = new_job(environment)
    grant_id, source_id = uuid4(), uuid4()
    models = WhiteboardModels(storyboard="kimi-k3", image="gpt-image-2.6",
                             speech="speechify/simba-3.5", regions="gemini-flash-3.8")
    ledger = repair.CandidateLedger(factory, product_id, task_id, grant_id, {}, SimpleNamespace(models=models))
    monkeypatch.setattr(ledger, "_check", lambda db: SimpleNamespace(id=source_id))
    run = ledger.begin("science_review")
    ledger.finish(run, error="synthetic")
    with pytest.raises(ReadinessError, match="call_limit"):
        ledger.begin("science_review")
    run = ledger.begin("science_correction")
    ledger.finish(run)
    assert ledger.counts() == {"science_review": 1, "science_correction": 1}
    with pytest.raises(ReadinessError, match="repair_source_invalid"):
        ledger.begin("storyboard")
    run = ledger.begin("image_revision", scene_index=1)
    ledger.finish(run)
    with pytest.raises(ReadinessError, match="call_limit"):
        ledger.begin("image_revision", scene_index=1)
    # A reduced test cap proves even unsuccessful begun attempts consume it.
    monkeypatch.setattr(repair, "CAP", 3)
    with pytest.raises(ReadinessError, match="call_limit"):
        ledger.begin("speech")
    with factory() as db:
        rows = list(db.scalars(select(AgentRun).where(AgentRun.task_id == task_id)))
        assert len(rows) == 3
        assert any(row.input_references == [str(source_id), str(grant_id)] for row in rows)


@pytest.fixture
def publication(environment, monkeypatch):
    factory, settings, product_id, other_id = environment
    task_id = new_job(environment)
    root = job_directory(settings.products_root, product_id, task_id)
    live, staged = root / "output", root / repair.DIR_NAME / "output"
    prior_hashes, new_hashes = _output(live, "old"), _output(staged, "new")
    (root / "stages").mkdir()
    (root / "stages" / "manifest.json").write_text("{}")
    with factory() as db:
        task = db.get(Task, task_id)
        task.status = TaskStatus.COMPLETED
        source = db.scalar(select(Artifact).where(Artifact.task_id == task_id, Artifact.kind == "whiteboard_request"))
        state = db.scalar(select(Artifact).where(Artifact.task_id == task_id, Artifact.kind == "whiteboard_job_state"))
        old = Artifact(product_id=product_id, task_id=task_id, kind="whiteboard_video", title="old",
            status=ArtifactStatus.AWAITING_APPROVAL, content=json.dumps({"scene_count":2,"duration_seconds":11.95}))
        db.add(old); db.flush()
        value = {"artifact_id":str(old.id)}
        state.content = json.dumps(value)
        data = {"task_id":str(task_id), "request_digest":digest(source.content),
            "prior_artifact_id":str(old.id), "prior_artifact_digest":digest(old.content),
            "topic_digest":digest("synthetic"),
            "prior_outputs":prior_hashes, "source_manifest_sha256":repair._sha(root / "stages" / "manifest.json")}
        grant = Approval(product_id=product_id, artifact_id=source.id, action_type=RESUME_ACTION, risk_level="YELLOW",
            status="approved", requested_by="owner", decided_by=repair.MARKER, reason=repair._json(data),
            decided_at=datetime.now(timezone.utc))
        db.add(grant); db.flush()
        snapshot = {"grant_id":str(grant.id), "grant_data":data, "output_hashes":new_hashes,
            "result":{"scene_count":5,"duration_seconds":43.0,"suggested_youtube_title":"new",
                "science_review":{"status":"supported"}, "visual_review":{}, "storyboard_quality":None},
            "attempts":{"science_review":1,"speech":10}}
        source_id, old_id, old_source = source.id, old.id, source.content
        db.commit()
    repair._write_once(root / repair.DIR_NAME / "prepared.json", snapshot)
    monkeypatch.setattr(repair, "_selected", lambda db:(product_id,task_id))
    def scope(db, pid, tid, *, lock=False):
        assert (pid,tid)==(product_id,task_id)
        task=db.get(Task,tid)
        source=db.get(Artifact,source_id)
        state=db.scalar(select(Artifact).where(Artifact.task_id==tid,Artifact.kind=="whiteboard_job_state"))
        return task,source,state,SimpleNamespace(request=SimpleNamespace(topic="synthetic")),json.loads(state.content)
    monkeypatch.setattr(repair, "_scope", scope)
    return factory,settings,task_id,root,live,staged,snapshot,old_id,source_id,old_source


def test_publish_hash_bound_same_task_backup_and_idempotent(publication):
    factory,settings,task_id,root,live,staged,snapshot,old_id,source_id,old_source=publication
    with factory() as db:
        product_id=db.get(Task,task_id).product_id
    url=f"/studio/products/{product_id}/whiteboard/{task_id}/files/video.mp4"
    with client() as browser:
        before=browser.get(url)
        assert before.status_code==200 and before.content==b"old:video.mp4"
    with pytest.raises(ReadinessError, match="repair_source_invalid"):
        repair.publish(factory,settings,expected_sha256="f"*64)
    assert repair.output_hashes(live)==snapshot["grant_data"]["prior_outputs"]
    expected=snapshot["output_hashes"]["video.mp4"]
    repair.publish(factory,settings,expected_sha256=expected)
    repair.publish(factory,settings,expected_sha256=expected)
    assert repair.output_hashes(live)==snapshot["output_hashes"]
    assert repair.output_hashes(staged)==snapshot["grant_data"]["prior_outputs"]
    assert repair.inspect_prepared(factory,settings)["published"]
    with client() as browser:
        after=browser.get(url)
        assert after.status_code==200 and after.content==b"new:video.mp4"
    with factory() as db:
        assert db.get(Task,task_id).status==TaskStatus.COMPLETED
        assert db.get(Artifact,source_id).content==old_source
        assert db.get(Artifact,old_id).status==ArtifactStatus.REJECTED
        rows=list(db.scalars(select(Artifact).where(Artifact.task_id==task_id,Artifact.kind=="whiteboard_video")))
        assert len(rows)==2
        new=next(x for x in rows if x.id!=old_id)
        assert new.version==2 and new.status==ArtifactStatus.AWAITING_APPROVAL
        saved=db.scalar(select(Artifact).where(Artifact.task_id==task_id,Artifact.kind=="whiteboard_job_state"))
        state=json.loads(saved.content)
        assert state["artifact_id"]==str(new.id)
        assert state["actual_scene_count"]==5
        assert state["completed_content_repair"]["video_sha256"]==expected


def test_publish_recovers_crash_after_exchange(publication):
    factory,settings,task_id,root,live,staged,snapshot,*_=publication
    repair.exchange_output(live,staged)
    repair.publish(factory,settings,expected_sha256=snapshot["output_hashes"]["video.mp4"])
    assert repair.output_hashes(live)==snapshot["output_hashes"]
    assert repair.output_hashes(staged)==snapshot["grant_data"]["prior_outputs"]


def test_publish_refuses_approved_old_result(publication):
    factory,settings,task_id,root,live,staged,snapshot,old_id,*_=publication
    with factory() as db:
        db.get(Artifact,old_id).status=ArtifactStatus.APPROVED
        db.commit()
    with pytest.raises(ReadinessError, match="repair_source_invalid"):
        repair.publish(factory,settings,expected_sha256=snapshot["output_hashes"]["video.mp4"])
    assert repair.output_hashes(live)==snapshot["grant_data"]["prior_outputs"]


def test_visual_repair_fails_closed_for_replaced_legacy_stages(environment, monkeypatch):
    from app.content.whiteboard import repair as visual
    factory,settings,product_id,_=environment
    task_id=new_job(environment)
    with factory() as db:
        task=db.get(Task,task_id)
        task.status=TaskStatus.COMPLETED
        source=SimpleNamespace(status=ArtifactStatus.APPROVED)
        state=SimpleNamespace(content=json.dumps({"completed_content_repair":{"grant_id":"test"}}))
        approval=SimpleNamespace(status="approved")
        payload=SimpleNamespace(visual_repair_from=None)
        monkeypatch.setattr(visual,"records",lambda *args:(source,state,approval,payload))
        with pytest.raises(ReadinessError,match="repair_source_invalid"):
            visual.source_store(db,settings,product_id,task_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("same_speech_model", [True, False])
@pytest.mark.parametrize("manual_repair", [True, False])
async def test_prime_only_imports_exact_matching_cta_audio(tmp_path, same_speech_model, manual_repair):
    from app.content.whiteboard.checkpoints import CheckpointStore
    from app.content.whiteboard.contracts import WhiteboardRequest
    from app.content.whiteboard.jobs import JobRequest
    from app.content.whiteboard.motion_direction import MotionStoryboard, MotionScene, MotionBeat
    from app.content.whiteboard.science import ScienceSources
    request=WhiteboardRequest(product_id=uuid4(),topic="Почему соль действует на лёд",duration_seconds="auto",
        scenes=6,visual_style="motion_lite",voice="Kore",science_mode="scientific",
        science_policy_version=2,quality_policy_version=2)
    models=WhiteboardModels(storyboard="kimi-k3",image="gpt-image-2.6",
        speech="speechify/simba-3.5",regions="gemini-flash-3.8")
    original=JobRequest(request=request,models=models,visual_review=True,image_provider="claudehub",max_api_calls=40)
    candidate=original.model_copy(update={"request":request.model_copy(update={"quality_policy_version":0})})
    beat=MotionBeat(label="Описание",narration="Вода замерзает при нуле градусов.",
        visual="Схема молекул воды и температурная шкала",motion="fade")
    cta=MotionBeat(label="Призыв",narration="Подпишитесь на канал и поставьте лайк.",
        visual="Простая кнопка подписки и большой палец",motion="fade")
    base=MotionScene(title="Сцена",beats=[beat,beat])
    draft=MotionStoryboard(scenes=[base,base,base,base,base.model_copy(update={"beats":[beat,beat,cta]})])
    corrected=MotionStoryboard(scenes=[base,base.model_copy(update={"beats":[beat,beat,cta]})])
    sources=ScienceSources(sources=[])
    old=CheckpointStore(tmp_path/"old",request,models=models.model_dump(),visual_review=True,image_provider="claudehub")
    async def audio(): return b"synthetic-cta"
    async def fact_audio(): return b"wrong-factual-clip"
    await old.bytes_stage("scene-01-beat-02-speech",audio)
    await old.bytes_stage("scene-01-beat-00-speech",fact_audio)
    dest=CheckpointStore(tmp_path/"new",candidate.request,models=models.model_dump(),visual_review=True,image_provider="claudehub")
    await repair._prime(dest,old,draft,corrected,sources,original,candidate,
        {"final_speech_model":models.speech if same_speech_model else "other/model"},uuid4(),reuse_audio=True,manual_repair=manual_repair)
    assert MotionStoryboard.model_validate_json(dest.load("storyboard"))==draft
    assert dest._read_manifest()["stages"]["storyboard"]["imported_from"]["source_model_id"]==("manual-repair" if manual_repair else models.storyboard)
    names=set(dest._read_manifest()["stages"])
    assert names==({"storyboard","science-sources","scene-04-beat-02-speech"} if same_speech_model
                   else {"storyboard","science-sources"})
    if same_speech_model:
        assert dest.load("scene-04-beat-02-speech")==b"synthetic-cta"


def test_publish_rolls_back_directory_exchange_when_db_write_fails(publication):
    factory,settings,task_id,root,live,staged,snapshot,*_=publication
    def failing_factory():
        session=factory()
        def fail_commit():
            raise RuntimeError("synthetic commit failure")
        session.commit=fail_commit
        return session
    with pytest.raises(RuntimeError,match="synthetic commit failure"):
        repair.publish(failing_factory,settings,expected_sha256=snapshot["output_hashes"]["video.mp4"])
    assert repair.output_hashes(live)==snapshot["grant_data"]["prior_outputs"]
    assert repair.output_hashes(staged)==snapshot["output_hashes"]
    # Reconciliation remains possible with the very same verified candidate.
    repair.publish(factory,settings,expected_sha256=snapshot["output_hashes"]["video.mp4"])
    assert repair.output_hashes(live)==snapshot["output_hashes"]


@pytest.mark.asyncio
@pytest.mark.parametrize("same_family_reserve",[False,True])
async def test_prepare_sets_strict_gate_each_time_and_failure_preserves_live_output(publication,monkeypatch,same_family_reserve):
    from app.content.whiteboard.contracts import WhiteboardRequest
    from app.content.whiteboard.jobs import JobRequest
    factory,settings,task_id,root,live,staged,snapshot,old_id,*_=publication
    # An unprepared candidate directory, not a previously reviewed, immutable output.
    (root/repair.DIR_NAME/"prepared.json").unlink()
    for name in repair.OUTPUT_NAMES:
        (staged/name).unlink()
    with factory() as db:
        product_id=db.get(Task,task_id).product_id
    request=WhiteboardRequest(product_id=product_id,topic="Проверка научного объяснения",
        duration_seconds="auto",scenes=6,visual_style="motion_lite",voice="Kore",
        science_mode="scientific",science_policy_version=2)
    models=WhiteboardModels(storyboard="kimi-k3",image="gpt-image-2.6",
        speech="speechify/simba-3.5",regions="gemini-flash-3.8")
    candidate=JobRequest(request=request,models=models,max_api_calls=40,visual_review=True,
        image_provider="claudehub",science_repair=True,
        storyboard_reserves=["kimi-k3.1-pro"] if same_family_reserve else [])
    from app.content.whiteboard import runtime
    if not hasattr(runtime,"science_correction_reserve_model"):
        monkeypatch.setattr(runtime,"science_correction_reserve_model",lambda models,reserves:None,raising=False)
    monkeypatch.setattr(repair,"_candidate_payload",lambda *args:candidate)
    monkeypatch.setattr(repair,"_candidate_source",lambda *args:(None,None,None,None,"test"))
    monkeypatch.setattr(repair,"_grant_data",lambda *args:snapshot["grant_data"])
    async def prime(*args,**kwargs): pass
    monkeypatch.setattr(repair,"_prime",prime)
    async def readiness(*args,**kwargs):return {}
    entered=[]
    class StoppedPipeline:
        def __init__(self):
            for name in ("images","speech","regions","science_reviewer","science_corrector",
                         "science_recheck","critic","visual_author"):
                setattr(self,name,object())
        async def produce(self,request,destination,*,approval_verified):
            assert self.strict_science_repair and not self.cached_audio_only and approval_verified
            assert getattr(self,"science_corrector_reserve",None) is None
            assert not destination.exists()
            entered.append(True)
            raise ReadinessError("science_unsupported")
    settings=settings.model_copy(update={"motion_lite_enabled":True})
    # A subsequent operator invocation must not lose strict mode. This fake
    # blocking stage creates no paid checkpoint or output; real paid failed
    # checkpoints would refuse automatic repetition through CheckpointStore.
    for _ in range(2):
        with pytest.raises(ReadinessError,match="science_unsupported"):
            await repair.prepare(factory,settings,factory=lambda *args,**kwargs:StoppedPipeline(),readiness=readiness)
    assert entered==[True,True]
    assert repair.output_hashes(live)==snapshot["grant_data"]["prior_outputs"]
    assert not (root/repair.DIR_NAME/"prepared.json").exists()
    with factory() as db:
        assert db.get(Artifact,old_id).status==ArtifactStatus.AWAITING_APPROVAL
        assert not list(db.scalars(select(AgentRun).where(AgentRun.task_id==task_id)))


@pytest.mark.parametrize("case",["failed","missing_trace","http_502","wrong_model","http_200"])
def test_science_reserve_only_after_known_completed_primary(environment,monkeypatch,case):
    from app.content.whiteboard import runtime
    factory,settings,product_id,_=environment
    task_id=new_job(environment)
    models=WhiteboardModels(storyboard="kimi-k3",image="gpt-image-2.6",
        speech="speechify/simba-3.5",regions="gemini-flash-3.8")
    candidate=SimpleNamespace(models=models,storyboard_reserves=["grok-4.7"])
    ledger=repair.CandidateLedger(factory,product_id,task_id,uuid4(),{},candidate)
    monkeypatch.setattr(ledger,"_check",lambda db:SimpleNamespace(id=uuid4()))
    # Isolated PR can run before the guard helper is deployed. The integrated
    # branch uses the actual helper and its distinct-family policy.
    if not hasattr(runtime,"science_correction_reserve_model"):
        monkeypatch.setattr(runtime,"science_correction_reserve_model",lambda models,reserves:reserves[0],raising=False)
    with pytest.raises(ReadinessError,match="repair_source_invalid"):
        ledger.begin("science_correction_reserve")
    first=ledger.begin("science_correction")
    evidence=[] if case=="missing_trace" else [{"kind":"whiteboard_provider_attempt",
        "requested_model":"other" if case=="wrong_model" else models.storyboard,
        "http_status":502 if case=="http_502" else 200}]
    ledger.finish(first,error="synthetic timeout" if case=="failed" else None,trace=evidence)
    if case!="http_200":
        with pytest.raises(ReadinessError,match="repair_source_invalid"):
            ledger.begin("science_correction_reserve")
        return
    reserve=ledger.begin("science_correction_reserve")
    ledger.finish(reserve)
    with pytest.raises(ReadinessError,match="call_limit"):
        ledger.begin("science_correction_reserve")
    with factory() as db:
        assert db.get(AgentRun,reserve).model=="grok-4.7"


def test_restored_draft_rejects_missing_answer_and_duplicate_cta():
    from app.content.whiteboard.contracts import WhiteboardRequest, ShortsPackaging
    from app.content.whiteboard.motion_direction import MotionStoryboard, MotionScene, MotionBeat
    from app.content.whiteboard.adapters import closing_beat
    req=WhiteboardRequest(product_id=uuid4(),topic="Почему вода замерзает",duration_seconds="auto",scenes=6,
        visual_style="motion_lite")
    beat=MotionBeat(label="Свойство",narration="Вода замерзает при нуле градусов.",visual="Термометр и кубик льда",motion="fade")
    cta=MotionBeat(**closing_beat(req).model_dump(),motion="fade")
    base=MotionScene(title="Сцена",beats=[beat,beat,cta])
    packaging=ShortsPackaging(formula="F01",central_question="Почему вода замерзает?",
        central_answer="Температура определяет состояние воды.",visual_payoff="Лёд и вода рядом",
        youtube_title="Почему вода замерзает")
    missing=MotionStoryboard(scenes=[base])
    with pytest.raises(ReadinessError,match="storyboard_unresolved"):
        repair._validate_initial_draft(missing,req)
    duplicate=MotionStoryboard(packaging=packaging,scenes=[base.model_copy(update={"beats":[cta,beat,cta]})])
    with pytest.raises(ReadinessError,match="storyboard_unresolved"):
        repair._validate_initial_draft(duplicate,req)
    repair._validate_initial_draft(MotionStoryboard(packaging=packaging,scenes=[base]),req)


def test_actual_hard_cap_36_cannot_be_replenished_by_failed_attempts(environment, monkeypatch):
    factory,settings,product_id,_=environment
    task_id=new_job(environment)
    grant_id,source_id=uuid4(),uuid4()
    models=WhiteboardModels(storyboard="kimi-k3",image="gpt-image-2.6",
        speech="speechify/simba-3.5",regions="gemini-flash-3.8")
    assert repair.CAP==36 and sum(repair.STAGE_LIMITS.values())<=repair.CAP
    ledger=repair.CandidateLedger(factory,product_id,task_id,grant_id,{},SimpleNamespace(models=models))
    monkeypatch.setattr(ledger,"_check",lambda db:SimpleNamespace(id=source_id))
    with factory() as db:
        for _ in range(36):
            db.add(AgentRun(task_id=task_id,agent_name=repair.RUN_PREFIX+"image",status="failed",
                input_references=[str(source_id),str(grant_id)],model=models.image,
                error="synthetic_unknown_bill",started_at=datetime.now(timezone.utc)))
        db.commit()
    with pytest.raises(ReadinessError,match="call_limit"):
        ledger.begin("speech")
    assert sum(ledger.counts().values())==36


def test_prepared_symlink_and_wrong_original_size_fail_closed(tmp_path):
    root=tmp_path/"job"
    (root/"output").mkdir(parents=True)
    (root/"output"/"video.mp4").write_bytes(b"not-the-audited-mp4")
    with pytest.raises(ReadinessError,match="repair_source_invalid"):
        repair._grant_data(None,None,None,root,None,None)
    candidate=root/repair.DIR_NAME
    candidate.mkdir()
    target=root/"unrelated.json"
    target.write_text("{}")
    (candidate/"prepared.json").symlink_to(target)
    with pytest.raises(ReadinessError,match="repair_source_invalid"):
        repair._read_prepared(candidate)


def _synthetic_role_draft(product_id):
    from app.content.whiteboard.contracts import WhiteboardRequest, ShortsPackaging
    from app.content.whiteboard.motion_direction import MotionStoryboard, MotionScene, MotionBeat
    from app.content.whiteboard.adapters import closing_beat
    request=WhiteboardRequest(product_id=product_id,topic="Объяснение устройства с примерами",
        duration_seconds="auto",scenes=6,visual_style="motion_lite",voice="Kore",
        science_mode="scientific",science_policy_version=2,content_guard_version=1)
    # Exactly 122 factual words; never reproduce the private original.
    nouns=["системы","раствора","объекта","среды","процесса","материала","образца","потока","состава","жидкости"]
    beats=[]
    for i,noun in enumerate(nouns):
        narration="Молекулы воды при охлаждении образуют устойчивую структуру и постепенно меняют свойства "+noun+"."
        if i<2:
            narration=narration.replace("постепенно", "постепенно заметно")
        beats.append(MotionBeat(label="Описание",narration=narration,
            visual="Покажи последовательность расположения молекул в двух состояниях.",motion="fade"))
    scenes=[MotionScene(title="Сцена",beats=beats[i:i+2]) for i in range(0,10,2)]
    cta=MotionBeat(**closing_beat(request).model_dump(),motion="fade")
    scenes[-1]=scenes[-1].model_copy(update={"beats":[*scenes[-1].beats,cta]})
    package=ShortsPackaging(formula="F01",central_question="Как устроен процесс?",
        central_answer="Свойства зависят от структуры вещества.",visual_payoff="Сравнение двух состояний вещества",
        youtube_title="Как устроен процесс",roles=list(repair.ORIGINAL_ROLES),ending="demonstration")
    return request,MotionStoryboard(packaging=package,scenes=scenes)


def test_exact_metadata_revision_only_changes_roles():
    from app.content.whiteboard.story_validation import story_text_issues, story_text_metrics
    req,draft=_synthetic_role_draft(uuid4())
    assert story_text_metrics(draft,req).factual_words==122
    assert story_text_issues(draft,req)==("PACKAGING_COVERAGE",)
    revised=repair._normalize_exact_roles(draft,req)
    assert tuple(revised.packaging.roles)==repair.REPAIRED_ROLES
    assert not story_text_issues(revised,req)
    original_bytes=[s.model_dump_json() for s in draft.scenes]
    assert [s.model_dump_json() for s in revised.scenes]==original_bytes
    restored=revised.model_dump()
    restored["packaging"]["roles"]=list(repair.ORIGINAL_ROLES)
    assert restored==draft.model_dump()
    assert tuple(draft.packaging.roles)==repair.ORIGINAL_ROLES
    # A different malformed payload cannot use this one-shot exception.
    wrong=draft.model_copy(update={"packaging":draft.packaging.model_copy(update={"roles":["HOOK","REVEAL"]})})
    with pytest.raises(ReadinessError,match="repair_source_invalid"):
        repair._normalize_exact_roles(wrong,req)
    damaged=draft.model_copy(update={"scenes":[draft.scenes[0].model_copy(update={
        "beats":[draft.scenes[0].beats[0].model_copy(update={"narration":"English placeholder..."}),draft.scenes[0].beats[1]]}),*draft.scenes[1:]]})
    with pytest.raises(ReadinessError,match="repair_source_invalid"):
        repair._normalize_exact_roles(damaged,req)


@pytest.mark.asyncio
@pytest.mark.parametrize("prior_attempt",[False,True])
async def test_v2_grant_requires_exact_zero_attempt_v1_and_supersedes_it(publication,prior_attempt):
    from app.content.whiteboard.checkpoints import CheckpointStore
    from app.content.whiteboard.jobs import JobRequest
    from app.content.whiteboard.motion_direction import MotionStoryboard
    factory,settings,task_id,root,live,staged,snapshot,old_id,source_id,_=publication
    # Recreate only a synthetic, pre-media v1 checkpoint directory.
    (root/repair.DIR_NAME/"prepared.json").unlink()
    for name in repair.OUTPUT_NAMES:
        (staged/name).unlink()
    with factory() as db:
        task=db.get(Task,task_id)
        req,draft=_synthetic_role_draft(task.product_id)
    models=WhiteboardModels(storyboard="kimi-k3",image="gpt-image-2.6",
        speech="speechify/simba-3.5",regions="gemini-flash-3.8")
    candidate=JobRequest(request=req,models=models,max_api_calls=40,visual_review=True,
        image_provider="claudehub",science_repair=True)
    old=CheckpointStore(root/repair.DIR_NAME/"stages",req,models=models.model_dump(),
        visual_review=True,image_provider="claudehub")
    async def storyboard(): return draft
    await old.json_stage("storyboard",storyboard,MotionStoryboard)
    base={**snapshot["grant_data"],"max_attempts":36,
          "candidate_request_digest":digest(candidate.model_dump_json())}
    with factory() as db:
        task=db.get(Task,task_id)
        source=db.get(Artifact,source_id)
        prior=repair._grant_row(db,source)
        prior.reason=repair._json(base)
        if prior_attempt:
            db.add(AgentRun(task_id=task_id,agent_name=repair.RUN_PREFIX+"science_review",status="failed",
                input_references=[str(source.id),str(prior.id)],model=models.regions,error="synthetic"))
            db.flush()
            with pytest.raises(ReadinessError,match="repair_source_invalid"):
                repair._v2_grant_data(db,task,source,root,candidate,draft,base,None)
            return
        revised,data=repair._v2_grant_data(db,task,source,root,candidate,draft,base,None)
        assert data["prior_zero_grant_id"]==str(prior.id)
        assert data["prior_zero_grant_digest"]==digest(prior.reason)
        assert data["max_attempts"]==36 and data["prior_attempts"]==0
        assert data["repaired_draft_sha256"]==digest(revised.model_dump_json())
        assert data["revision"]==2
        grant=Approval(product_id=task.product_id,artifact_id=source.id,action_type=RESUME_ACTION,
            risk_level="YELLOW",status="approved",requested_by="owner",decided_by=repair.MARKER_V2,
            decided_at=datetime.now(timezone.utc),reason=repair._json(data))
        db.add(grant)
        db.flush()
        repair._verify_grant(db,task,source,grant,data)
        with pytest.raises(ReadinessError,match="repair_source_invalid"):
            repair._verify_grant(db,task,source,prior,base)
        # A subsequent revision cannot ignore an attempt under the earlier grant.
        db.add(AgentRun(task_id=task_id,agent_name=repair.RUN_PREFIX+"science_review",status="failed",
            input_references=[str(source.id),str(prior.id)],model=models.regions,error="synthetic"))
        db.flush()
        with pytest.raises(ReadinessError,match="repair_source_invalid"):
            repair._v2_grant_data(db,task,source,root,candidate,draft,base,grant)



def _failed_v2_run(task_id, source_id, grant_id, *, status=502, model=repair.FAILED_REVIEWER):
    return AgentRun(id=uuid4(), task_id=task_id, agent_name=repair.RUN_PREFIX+"science_review",
        model=repair.FAILED_REVIEWER, provider="configured_text", status="failed",
        input_references=[str(source_id),str(grant_id)], error="synthetic",
        started_at=datetime.now(timezone.utc),finished_at=datetime.now(timezone.utc),
        output_references=[{"kind":"whiteboard_provider_attempt","requested_model":model,"http_status":status}])


@pytest.mark.parametrize("variant",["missing","wrong_model","wrong_status","duplicate","wrong_stage","running","wrong_grant"])
def test_v3_rejects_nonexact_failure(variant):
    task_id,source_id,prior_id=uuid4(),uuid4(),uuid4()
    row=_failed_v2_run(task_id,source_id,prior_id)
    assert repair._failed_review_proof(row,source_id,prior_id)["http_status"]==502
    if variant=="missing": row.output_references=[]
    if variant=="wrong_model": row.output_references=[{"kind":"whiteboard_provider_attempt","requested_model":"kimi-k3","http_status":502}]
    if variant=="wrong_status": row.output_references=[{"kind":"whiteboard_provider_attempt","requested_model":repair.FAILED_REVIEWER,"http_status":504}]
    if variant=="duplicate": row.output_references=[*row.output_references,*row.output_references]
    if variant=="wrong_stage": row.agent_name=repair.RUN_PREFIX+"image"
    if variant=="running": row.status="running"
    if variant=="wrong_grant": row.input_references=[str(source_id),str(uuid4())]
    with pytest.raises(ReadinessError,match="repair_source_invalid"):
        repair._failed_review_proof(row,source_id,prior_id)


def test_v3_reviewer_and_prior_attempt_share_original_hard_cap(environment,monkeypatch):
    factory,settings,product_id,_=environment
    task_id=new_job(environment)
    source_id,old_grant,new_grant=uuid4(),uuid4(),uuid4()
    old=_failed_v2_run(task_id,source_id,old_grant)
    proof=repair._failed_review_proof(old,source_id,old_grant)
    with factory() as db:
        db.add(old)
        db.commit()
    models=WhiteboardModels(storyboard="kimi-k3",image="gpt-image-2.6",
        speech="speechify/simba-3.5",regions=repair.FAILED_REVIEWER)
    ledger=repair.CandidateLedger(factory,product_id,task_id,new_grant,
        {"revision":3,"prior_failed_review":proof,"reviewer_model":repair.RESERVE_REVIEWER},
        SimpleNamespace(models=models))
    monkeypatch.setattr(ledger,"_check",lambda db:SimpleNamespace(id=source_id))
    run=ledger.begin("science_review")
    ledger.finish(run)
    with factory() as db:
        assert db.get(AgentRun,run).model==repair.RESERVE_REVIEWER
    with pytest.raises(ReadinessError,match="call_limit"):
        ledger.begin("science_review")
    run=ledger.begin("science_corrected_review")
    ledger.finish(run)
    with factory() as db:
        assert db.get(AgentRun,run).model==repair.RESERVE_REVIEWER
        for _ in range(33):
            db.add(AgentRun(task_id=task_id,agent_name=repair.RUN_PREFIX+"image",status="failed",
                input_references=[str(source_id),str(new_grant)],model=models.image,
                error="synthetic",started_at=datetime.now(timezone.utc)))
        db.commit()
    assert sum(ledger.counts().values())==36
    with pytest.raises(ReadinessError,match="call_limit"):
        ledger.begin("speech")
    with factory() as db:
        proof2,rows=repair._v3_rows(db,task_id,source_id,old_grant,new_grant)
        assert proof==proof2 and len(rows)==36
        db.add(_failed_v2_run(task_id,source_id,old_grant))
        db.flush()
        with pytest.raises(ReadinessError,match="repair_source_invalid"):
            repair._v3_rows(db,task_id,source_id,old_grant,new_grant)


@pytest.mark.asyncio
async def test_v3_grant_binds_exact_failed_v2_and_frozen_reserve(publication):
    from app.content.whiteboard.checkpoints import CheckpointStore
    from app.content.whiteboard.jobs import JobRequest
    from app.content.whiteboard.motion_direction import MotionStoryboard
    factory,settings,task_id,root,live,staged,snapshot,old_id,source_id,_=publication
    (root/repair.DIR_NAME/"prepared.json").unlink()
    for name in repair.OUTPUT_NAMES:
        (staged/name).unlink()
    with factory() as db:
        task=db.get(Task,task_id)
        req,draft=_synthetic_role_draft(task.product_id)
    models=WhiteboardModels(storyboard="kimi-k3",image="gpt-image-2.6",
        speech="speechify/simba-3.5",regions=repair.FAILED_REVIEWER)
    candidate=JobRequest(request=req,models=models,max_api_calls=40,visual_review=True,
        image_provider="claudehub",science_repair=True,
        storyboard_reserves=[repair.RESERVE_REVIEWER,repair.OPTIONAL_AUTHOR])
    store=CheckpointStore(root/repair.DIR_NAME/"stages",req,models=models.model_dump(),
        visual_review=True,image_provider="claudehub")
    async def storyboard(): return draft
    await store.json_stage("storyboard",storyboard,MotionStoryboard)
    base={**snapshot["grant_data"],"max_attempts":36,
          "candidate_request_digest":digest(candidate.model_dump_json())}
    with factory() as db:
        task=db.get(Task,task_id)
        source=db.get(Artifact,source_id)
        prior=repair._grant_row(db,source)
        prior.reason=repair._json(base)
        revised,data=repair._v2_grant_data(db,task,source,root,candidate,draft,base,None)
        v2=Approval(product_id=task.product_id,artifact_id=source.id,action_type=RESUME_ACTION,
            risk_level="YELLOW",status="approved",requested_by="owner",decided_by=repair.MARKER_V2,
            decided_at=datetime.now(timezone.utc),reason=repair._json(data))
        db.add(v2);db.flush()
        v2dir=root/repair.DIR_NAME_V2
        (v2dir/"output").mkdir(parents=True)
        v2store=CheckpointStore(v2dir/"stages",req,models=models.model_dump(),
            visual_review=True,image_provider="claudehub")
        async def normalized(): return revised
        await v2store.json_stage("storyboard",normalized,MotionStoryboard)
        async def unavailable(): raise RuntimeError("synthetic outage")
        with pytest.raises(RuntimeError,match="synthetic outage"):
            await v2store.json_stage("science-review",unavailable,MotionStoryboard)
        with pytest.raises(ReadinessError,match="repair_source_invalid"):
            repair._v3_grant_data(db,task,source,root,candidate,draft,base,None)
        attempt=_failed_v2_run(task_id,source.id,v2.id)
        db.add(attempt);db.flush()
        restored,chosen,grant_data=repair._v3_grant_data(db,task,source,root,candidate,draft,base,None)
        assert restored==revised and chosen.storyboard_reserves==[repair.OPTIONAL_AUTHOR]
        assert grant_data["reviewer_model"]==repair.RESERVE_REVIEWER
        assert grant_data["prior_attempts"]==1 and grant_data["max_new_attempts"]==35 and grant_data["max_attempts"]==36
        assert grant_data["prior_v2_grant_id"]==str(v2.id)
        v3=Approval(product_id=task.product_id,artifact_id=source.id,action_type=RESUME_ACTION,
            risk_level="YELLOW",status="approved",requested_by="owner",decided_by=repair.MARKER_V3,
            decided_at=datetime.now(timezone.utc),reason=repair._json(grant_data))
        db.add(v3);db.flush()
        repair._verify_grant(db,task,source,v3,grant_data)
        with pytest.raises(ReadinessError,match="repair_source_invalid"):
            repair._verify_grant(db,task,source,v2,data)
        with pytest.raises(ReadinessError,match="repair_source_invalid"):
            repair._verify_grant(db,task,source,prior,base)
        # Repeat is idempotent before any further provider call.
        assert repair._v3_grant_data(db,task,source,root,candidate,draft,base,v3)[2]==grant_data


def test_v4_private_patch_validates_scope_and_preserves_cta_motion():
    from app.content.whiteboard.completed_repair_v4 import apply_private_patch
    from app.content.whiteboard.story_validation import story_text_metrics
    req,draft=_synthetic_role_draft(uuid4())
    original=repair._normalize_exact_roles(draft,req)
    patch={"scenes":[{"title":s.title,"beats":[{k:getattr(b,k) for k in ("label","narration","visual")}
        for b in s.beats[:2]]} for s in original.scenes],
        "packaging":{k:getattr(original.packaging,k) for k in ("central_question","central_answer","visual_payoff","youtube_title")}}
    patch["scenes"][0]["beats"][0]["label"]="Новый пример"
    result=apply_private_patch(original,req,patch)
    assert result.scenes[-1].beats[-1]==original.scenes[-1].beats[-1]
    assert [b.motion for s in result.scenes for b in s.beats]==[b.motion for s in original.scenes for b in s.beats]
    assert result.packaging.roles==original.packaging.roles
    assert result.packaging.formula==original.packaging.formula
    assert story_text_metrics(result,req).factual_words==122
    assert result.scenes[0].beats[0].label=="Новый пример"
    patch["scenes"][0]["beats"][0]["narration"]="English placeholder..."
    with pytest.raises(ReadinessError,match="repair_source_invalid"):
        apply_private_patch(original,req,patch)
    patch["scenes"][0]["beats"][0]["motion"]="fade"
    with pytest.raises(ReadinessError,match="repair_source_invalid"):
        apply_private_patch(original,req,patch)


def test_v4_ciphertext_exact_recipient_and_plaintext_hash(tmp_path):
    import base64, hashlib, os, subprocess
    from app.content.whiteboard.completed_repair_v4 import decrypt_patch
    directory=tmp_path/"private"
    directory.mkdir(mode=0o700)
    cert,key=directory/"cert.pem",directory/"key.pem"
    subprocess.run(["openssl","req","-newkey","rsa:2048","-nodes","-x509","-days","1",
        "-subj","/CN=synthetic", "-keyout",str(key),"-out",str(cert)],check=True,capture_output=True)
    os.chmod(key,0o600)
    raw=b'{"synthetic":true}'
    encrypted=subprocess.run(["openssl","cms","-encrypt","-binary","-aes256","-outform","DER",str(cert)],
        input=raw,capture_output=True,check=True).stdout
    sha=lambda x:hashlib.sha256(x).hexdigest()
    encoded=base64.b64encode(encrypted).decode()
    proof=(sha(encrypted),sha(raw),sha(cert.read_bytes()))
    assert decrypt_patch(directory,encoded,*proof)=={"synthetic":True}
    for i in range(3):
        wrong=list(proof); wrong[i]="0"*64
        with pytest.raises(ReadinessError,match="repair_source_invalid"):
            decrypt_patch(directory,encoded,*wrong)
    key.chmod(0o644)
    with pytest.raises(ReadinessError,match="repair_source_invalid"):
        decrypt_patch(directory,encoded,*proof)


def test_v4_source_exception_is_exact_and_adds_only_reviewed_material():
    from app.content.whiteboard.completed_repair_v4 import repair_sources, UIUC_URL
    from app.content.whiteboard.science import ScienceSources, deicing_reference_anchors, _source_url_allowed
    request=SimpleNamespace(topic="Соль и лёд")
    old=ScienceSources(sources=deicing_reference_anchors(request))
    result=repair_sources(old)
    assert len(result.sources)==5 and len(old.sources)==4
    assert result.sources[-1]["url"]==UIUC_URL
    assert _source_url_allowed(UIUC_URL)
    assert not _source_url_allowed(UIUC_URL+"?other=1")
    assert not _source_url_allowed("https://van.physics.illinois.edu/ask/listing/999")
    assert result.sources[0]==old.sources[0]
    assert old.sources[2]["claim"] in result.sources[2]["claim"]


def test_v4_hard_cap_and_no_paid_author_stage(environment,monkeypatch):
    from app.content.whiteboard import completed_repair_v4 as v4
    factory,settings,product_id,_=environment
    task_id=new_job(environment)
    source_id,v2_id,v3_id,v4_id=uuid4(),uuid4(),uuid4(),uuid4()
    v2=_failed_v2_run(task_id,source_id,v2_id)
    proof=repair._failed_review_proof(v2,source_id,v2_id)
    prior=SimpleNamespace(id=v3_id,reason=repair._json({"prior_failed_review":proof}))
    source=SimpleNamespace(id=source_id)
    current=SimpleNamespace(id=v4_id)
    task=SimpleNamespace(id=task_id)
    models=WhiteboardModels(storyboard="kimi-k3",image="gpt-image-2.6",
        speech="speechify/simba-3.5",regions=repair.FAILED_REVIEWER)
    monkeypatch.setattr(repair,"_grant_row",lambda db,s,m=repair.MARKER:SimpleNamespace(id=v2_id))
    with factory() as db:
        db.add(v2)
        for stage,model in (("science_review","grok-4.7"),("science_correction","kimi-k3"),("science_corrected_review","grok-4.7")):
            db.add(AgentRun(task_id=task_id,agent_name=repair.RUN_PREFIX+stage,status="completed",
                input_references=[str(source_id),str(v3_id)],output_references=[{"kind":"whiteboard_provider_attempt",
                "requested_model":model,"http_status":200}],provider="configured_text",model=model,
                started_at=datetime.now(timezone.utc),finished_at=datetime.now(timezone.utc)))
        db.commit()
        completed,rows=v4.completed_proof(db,task,source,prior,current)
        assert len(completed)==3 and len(rows)==4
    ledger=repair.CandidateLedger(factory,product_id,task_id,v4_id,
        {"revision":4,"reviewer_model":"grok-4.7"},SimpleNamespace(models=models))
    monkeypatch.setattr(ledger,"_check",lambda db:source)
    monkeypatch.setattr(ledger,"_runs",lambda db:v4.completed_proof(db,task,source,prior,current)[1])
    for stage in ("science_correction","science_correction_reserve","science_corrected_review"):
        with pytest.raises(ReadinessError,match="repair_source_invalid"):
            ledger.begin(stage)
    run=ledger.begin("science_review")
    ledger.finish(run)
    with pytest.raises(ReadinessError,match="call_limit"):
        ledger.begin("science_review")
    with factory() as db:
        assert db.get(AgentRun,run).model=="grok-4.7"
        for _ in range(31):
            db.add(AgentRun(task_id=task_id,agent_name=repair.RUN_PREFIX+"image",status="failed",
                input_references=[str(source_id),str(v4_id)],model=models.image,
                started_at=datetime.now(timezone.utc)))
        db.commit()
        assert sum(ledger.counts().values())==36
        target=db.scalar(select(AgentRun).where(AgentRun.task_id==task_id,AgentRun.agent_name==repair.RUN_PREFIX+"science_correction"))
        target.output_references=[{"kind":"whiteboard_provider_attempt","requested_model":"kimi-k3","http_status":502}]
        db.flush()
        with pytest.raises(ReadinessError,match="repair_source_invalid"):
            v4.completed_proof(db,task,source,prior,current)
        db.rollback()
    with pytest.raises(ReadinessError,match="call_limit"):
        ledger.begin("speech")
