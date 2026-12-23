"""SEO content plan: every article must rest on real collected queries; seeds come from the company profile."""
import json
from datetime import datetime, timezone

import pytest

from app.llm.schemas import LLMResponse, LLMUsage
from app.llm.service import LLMService
from app.models.domain import Product, Task, TaskStatus
from app.privacy import PrivacyGateway
from app.seo.contracts import QueryCluster, SemanticCore, SeoContentPlan, SourceStatus
from app.seo.planner import PlanError, plan_content, plan_seeds, validate_plan
from app.seo.activation import set_enabled


class Provider:
    def __init__(self, *outputs):
        self.outputs, self.requests = list(outputs), []

    async def generate(self, request):
        self.requests.append(request)
        return LLMResponse(content=json.dumps(self.outputs.pop(0)), model="fake", usage=LLMUsage(), stop_reason="end_turn")


def core():
    return SemanticCore(
        seeds=["запись клиентов"], collected_at=datetime.now(timezone.utc),
        sources=[SourceStatus(engine="yandex", requests=1, failed_requests=0, queries_found=3)],
        clusters=[
            QueryCluster(id="c001", head_query="как вести запись клиентов", intent="informational", stage="awareness",
                         queries=["как вести запись клиентов", "как вести запись клиентов в салоне"], engines=["yandex"]),
            QueryCluster(id="c002", head_query="программа для записи клиентов цена", intent="commercial",
                         stage="consideration", queries=["программа для записи клиентов цена"], engines=["yandex"]),
        ])


def item(**over):
    base = dict(id="a001", cluster_ids=["c001"], primary_query="как вести запись клиентов",
                working_title="Как вести запись клиентов и не терять их", stage="awareness", intent="informational",
                reader_problem="Мастер теряет клиентов из-за записи в мессенджерах.",
                ai_questions=["как лучше вести запись клиентов мастеру"], next_step="Показать онлайн-запись ServGo")
    base.update(over)
    return base


def plan(*items):
    return SeoContentPlan.model_validate({"items": list(items)})


def test_valid_plan_passes_even_with_different_case_and_punctuation():
    validate_plan(plan(item(primary_query="Как вести запись клиентов?")), core())


@pytest.mark.parametrize("over,message", [
    ({"cluster_ids": ["c999"]}, "Unknown cluster"),
    ({"primary_query": "как открыть салон красоты"}, "not a collected query"),
    ({"stage": "decision"}, "differs from cluster"),
])
def test_invented_or_mismatched_items_are_rejected(over, message):
    with pytest.raises(PlanError, match=message):
        validate_plan(plan(item(**over)), core())


def test_repeated_primary_query_rejected():
    with pytest.raises(PlanError, match="repeated"):
        validate_plan(plan(item(), item(id="a002")), core())


@pytest.fixture
def product(db, tmp_path):
    row = Product(name="ServGo", slug="servgo")
    db.add(row)
    db.commit()
    set_enabled(db, row.id, enabled=True, actor='test-owner')
    products = tmp_path / "products" / "servgo"
    products.mkdir(parents=True)
    (products / ".claude").mkdir()
    (products / ".claude" / "product-marketing-context.md").write_text("ServGo: онлайн-запись клиентов для малого бизнеса.", encoding="utf-8")
    return row


def service(provider):
    return LLMService(privacy_gateway=PrivacyGateway(), provider=provider)


@pytest.mark.asyncio
async def test_plan_saved_as_artifact_with_completed_task(db, product, tmp_path):
    provider = Provider({"items": [item()]})
    artifact = await plan_content(db, service(provider), PrivacyGateway(), product.id, core(),
                                  products_root=tmp_path / "products", model="fake")
    assert artifact.kind == "seo_content_plan" and artifact.task_id
    assert db.get(Task, artifact.task_id).status == TaskStatus.COMPLETED
    sent = json.loads(provider.requests[0].messages[0].content)
    assert [c["id"] for c in sent["clusters"]] == ["c001", "c002"]  # most evidenced cluster first


@pytest.mark.asyncio
async def test_invented_plan_fails_task_and_saves_nothing(db, product, tmp_path):
    provider = Provider({"items": [item(primary_query="выдуманный запрос")]},
                        {"items": [item(primary_query="выдуманный запрос")]})
    with pytest.raises(PlanError):
        second = await plan_content(db, service(provider), PrivacyGateway(), product.id, core(),
                           products_root=tmp_path / "products", model="fake")
    task = db.query(Task).one()
    assert task.status == TaskStatus.FAILED
    assert not [a for a in db.query(__import__("app.models.domain", fromlist=["Artifact"]).Artifact)
                if a.kind == "seo_content_plan"]


@pytest.mark.asyncio
async def test_seeds_use_company_profile(db, product, tmp_path):
    provider = Provider({"seeds": ["онлайн запись клиентов", "программа для записи к мастеру", "crm для салона"]})
    seeds = await plan_seeds(db, service(provider), PrivacyGateway(), product.id,
                             products_root=tmp_path / "products", model="fake")
    assert seeds[0] == "онлайн запись клиентов"
    assert "онлайн-запись клиентов" in provider.requests[0].messages[0].content


def c002_item():
    return item(id="a002", cluster_ids=["c002"], primary_query="программа для записи клиентов цена",
                stage="consideration", intent="commercial", working_title="Сколько стоит программа для записи клиентов")


@pytest.mark.asyncio
async def test_next_plan_skips_topics_already_written(db, product, tmp_path):
    from app.seo.queue import SEO_TASK_PREFIX
    first = await plan_content(db, service(Provider({"items": [item()]})), PrivacyGateway(), product.id, core(),
                               products_root=tmp_path / "products", model="fake")
    from app.seo.queue import queue_plan
    queue_plan(db, first, {c.id: c for c in core().clusters})
    provider = Provider({"items": [c002_item()]})
    second = await plan_content(db, service(provider), PrivacyGateway(), product.id, core(),
                       products_root=tmp_path / "products", model="fake")
    queue_plan(db, second, {c.id: c for c in core().clusters})
    sent = json.loads(provider.requests[0].messages[0].content)
    assert [c["id"] for c in sent["clusters"]] == ["c001", "c002"]
    assert sent["clusters"][0]["queries"] == ["как вести запись клиентов в салоне"]
    # a failed article frees its query for a later plan
    from sqlalchemy import select
    db.scalar(select(Task).where(Task.title == f"{SEO_TASK_PREFIX}{first.id}:a001")).status = TaskStatus.FAILED
    db.commit()
    from app.seo.planner import planned_queries
    assert planned_queries(db, product.id) == {"программа для записи клиентов цена"}


@pytest.mark.asyncio
async def test_plan_stops_when_everything_is_covered(db, product, tmp_path):
    # Include BOTH distinct queries of c001; using only its first query
    # must no longer discard the remaining buyer query as already covered.
    extra_item = item(id="a003", primary_query="как вести запись клиентов в салоне",
                      working_title="Как вести запись клиентов в салоне: распределение смен")
    saved = await plan_content(db, service(Provider({"items": [item(), extra_item, c002_item()]})), PrivacyGateway(), product.id, core(),
                       products_root=tmp_path / "products", model="fake")
    from app.seo.queue import queue_plan
    queue_plan(db, saved, {c.id: c for c in core().clusters})
    with pytest.raises(PlanError, match="already covered"):
        await plan_content(db, service(Provider()), PrivacyGateway(), product.id, core(),
                           products_root=tmp_path / "products", model="fake")



@pytest.mark.asyncio
async def test_plan_without_article_task_does_not_reserve_query(db, product, tmp_path):
    from app.seo.planner import planned_queries
    await plan_content(db, service(Provider({"items": [item()]})), PrivacyGateway(), product.id, core(),
                       products_root=tmp_path / "products", model="fake")
    assert planned_queries(db, product.id) == set()


def test_b2b_consumer_query_is_rejected_but_b2c_customer_query_is_allowed():
    consumer_core = SemanticCore(
        seeds=["запись к психологу"],
        collected_at=datetime.now(timezone.utc),
        sources=[SourceStatus(engine="yandex", requests=1, failed_requests=0, queries_found=1)],
        clusters=[QueryCluster(id="c001", head_query="запись к психологу",
                               stage="awareness", intent="informational",
                               queries=["запись к психологу"], engines=["yandex"])],
    )
    proposed = plan(item(primary_query="запись к психологу", target_segment="Пациенты",
                         reader_problem="Пациент хочет узнать, как согласовать консультацию"))
    with pytest.raises(PlanError, match="Consumer appointment query"):
        validate_plan(proposed, consumer_core, buyer_segments=("Пациенты",), b2b_provider=True)
    validate_plan(proposed, consumer_core, buyer_segments=("Пациенты",), b2b_provider=False)


def test_plan_rejects_wrong_tenant_customer_segment():
    with pytest.raises(PlanError, match="declared buyer segment"):
        validate_plan(plan(item(target_segment="Пациенты")), core(),
                      buyer_segments=("Владелец салона",))


@pytest.mark.asyncio
async def test_tenant_minimal_profile_drives_seeds_and_plan_without_servgo_assumptions(db, tmp_path):
    product = Product(name="Мастерская", slug="repair-workshop")
    db.add(product)
    db.commit()
    root = tmp_path / "products"
    directory = root / product.slug
    directory.mkdir(parents=True)
    (directory / "company-profile.json").write_text(json.dumps({
        "schema_version": "1.0",
        "identity": {"name": "Мастерская", "category": "ремонт электроинструмента"},
        "customers": {"primary_segments": ["Владельцы неисправного инструмента"]},
    }, ensure_ascii=False), encoding="utf-8")
    provider = Provider({"seeds": ["ремонт шуруповерта", "сервис аккумулятора", "диагностика дрели"]})
    await plan_seeds(db, service(provider), PrivacyGateway(), product.id,
                     products_root=root, model="fake")
    payload = json.loads(provider.requests[0].messages[0].content)
    assert payload["company"]["industry"] == "ремонт электроинструмента"
    assert payload["company"]["buyer_segments"] == ["Владельцы неисправного инструмента"]
    assert payload["company"]["declared_offers"] == []  # unknown service is NOT a company fact
    assert "ServGo" not in payload["company"]["name"]

    valid = item(target_segment="Владельцы неисправного инструмента",
                 reader_problem="Владелец инструмента хочет вести его на диагностику")
    planner = Provider({"items": [valid]})
    await plan_content(db, service(planner), PrivacyGateway(), product.id, core(),
                       products_root=root, model="fake")
    plan_payload = json.loads(planner.requests[0].messages[0].content)
    assert plan_payload["company"]["buyer_segments"] == ["Владельцы неисправного инструмента"]
    assert plan_payload["company"]["declared_offers"] == []


def test_plan_rejects_an_unreleased_module_as_available_for_purchase():
    draft = plan(item(next_step="Подключить Смена прямо сейчас"))
    with pytest.raises(PlanError, match="unavailable product"):
        validate_plan(draft, core(), unavailable_offer_families=("Смена",))
    validate_plan(plan(item(next_step="Посмотреть действующий календарь BookingBot")),
                  core(), unavailable_offer_families=("Смена",))


@pytest.mark.asyncio
async def test_servgo_planner_receives_release_status_for_all_five_product_families(db, product, tmp_path):
    from shutil import copyfile
    from pathlib import Path
    reference = Path(__file__).resolve().parents[1] / "products/servgo/company-profile.json"
    copyfile(reference, tmp_path / "products" / "servgo" / "company-profile.json")
    provider = Provider({"seeds": ["запись клиентов", "CRM для салона", "маркетинг бизнеса"]})
    await plan_seeds(db, service(provider), PrivacyGateway(), product.id,
                     products_root=tmp_path / "products", model="fake")
    company = json.loads(provider.requests[0].messages[0].content)["company"]
    families = {entry["product_family"] for entry in company["offer_catalog"]}
    assert families == {"BookingBot", "Growth", "Mail", "Смена", "SEO-завод"}
    shifts = next(x for x in company["offer_catalog"] if x["product_family"] == "Смена")
    assert shifts["release_status"] == "live"
    assert shifts["conversion_action"] is not None
    assert shifts["evidence_refs"][0].startswith("owner-confirmation:servgo")
    assert any(x["release_status"] == "limited" for x in company["offer_catalog"])
    assert len(company["buyer_segments"]) > 0


@pytest.mark.asyncio
async def test_other_tenant_has_no_servgo_catalog(db, tmp_path):
    company = Product(name="Мастерская", slug="service-tools")
    db.add(company)
    db.commit()
    root = tmp_path / "products"
    folder = root / "service-tools"
    folder.mkdir(parents=True)
    (folder / "company-profile.json").write_text(json.dumps({
        "schema_version": "1.0", "identity": {"name": "Мастерская", "industry": "ремонт"},
        "offer": {"products_services": [{"name": "Ремонт дрелей",
                    "description": "Диагностика неисправностей"}]},
    }, ensure_ascii=False), encoding="utf-8")
    provider = Provider({"seeds": ["ремонт дрели", "мастер по ремонту", "сервис инструментов"]})
    await plan_seeds(db, service(provider), PrivacyGateway(), company.id,
                     products_root=root, model="fake")
    catalog = json.loads(provider.requests[0].messages[0].content)["company"]["offer_catalog"]
    assert len(catalog) == 1 and catalog[0]["name"] == "Ремонт дрелей"
    assert catalog[0]["release_status"] == "unspecified"
    assert all("ServGo" not in str(row) for row in catalog)


def test_b2b_online_booking_for_consumer_is_not_buyer_intent():
    consumer_core = SemanticCore(seeds=["онлайн-запись к психологу"],
        collected_at=datetime.now(timezone.utc),
        sources=[SourceStatus(engine="yandex", requests=1, failed_requests=0, queries_found=1)],
        clusters=[QueryCluster(id="c001", head_query="онлайн-запись к психологу",
            stage="awareness", intent="informational",
            queries=["онлайн-запись к психологу"], engines=["yandex"])])
    candidate = plan(item(primary_query="онлайн-запись к психологу",
        reader_problem="Пациент выбирает время консультации"))
    with pytest.raises(PlanError, match="Consumer appointment query"):
        validate_plan(candidate, consumer_core, b2b_provider=True)
    validate_plan(candidate, consumer_core, b2b_provider=False)


def test_seo_planner_prefers_daily_useful_topics_without_padding():
    from app.seo.planner import PLAN_PROMPT
    assert "one distinct, useful and source-backed article per day" in PLAN_PROMPT
    assert "never invent or duplicate topics just to fill a day" in PLAN_PROMPT


@pytest.mark.asyncio
async def test_invalid_plan_schema_gets_one_corrective_generation(db, product, tmp_path):
    provider = Provider({"items": [{"id": "a001"}]}, {"items": [item()]})
    artifact = await plan_content(db, service(provider), PrivacyGateway(), product.id, core(),
                                  products_root=tmp_path / "products", model="fake")
    assert artifact.kind == "seo_content_plan"
    assert len(provider.requests) == 2
    assert "invalid JSON" in provider.requests[1].messages[-1].content


@pytest.mark.asyncio
async def test_invalid_plan_schema_twice_still_fails(db, product, tmp_path):
    from pydantic import ValidationError
    provider = Provider({"items": [{"id": "a001"}]}, {"items": [{"id": "a001"}]})
    with pytest.raises(ValidationError):
        await plan_content(db, service(provider), PrivacyGateway(), product.id, core(),
                           products_root=tmp_path / "products", model="fake")
    assert len(provider.requests) == 2
    assert db.query(Task).one().status == TaskStatus.FAILED


@pytest.mark.asyncio
async def test_cancelled_plan_does_not_leave_running_child(db, product, tmp_path):
    import asyncio
    from app.models.domain import Artifact

    class CancelledProvider:
        async def generate(self, request):
            raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await plan_content(db, service(CancelledProvider()), PrivacyGateway(),
                           product.id, core(), products_root=tmp_path / "products",
                           model="fake")
    assert db.query(Task).one().status == TaskStatus.FAILED
    assert not db.query(Artifact).filter(Artifact.kind == "seo_content_plan").count()


@pytest.mark.asyncio
@pytest.mark.parametrize("classification", ["wrong", "missing", "invalid", "mixed"])
async def test_planner_derives_classification_from_primary_query(db, product, tmp_path, classification):
    proposed = item(stage="decision", intent="transactional")
    if classification == "missing":
        proposed.pop("stage")
        proposed.pop("intent")
    elif classification == "invalid":
        proposed.update(stage="made-up", intent=None)
    elif classification == "mixed":
        proposed["cluster_ids"] = ["c002", "c001"]
    provider = Provider({"items": [proposed]})
    artifact = await plan_content(db, service(provider), PrivacyGateway(), product.id, core(),
                                  products_root=tmp_path / "products", model="fake")
    saved = SeoContentPlan.model_validate_json(artifact.content).items[0]
    assert (saved.stage, saved.intent, saved.cluster_ids) == ("awareness", "informational", ["c001"])
    assert saved.primary_query == proposed["primary_query"]
    assert saved.working_title == proposed["working_title"]
    assert len(provider.requests) == 1
    validate_plan(SeoContentPlan(items=[saved]), core())


def test_cluster_binding_rejects_invented_or_ambiguous_evidence():
    from app.seo.planner import bind_plan_classification
    source = core()
    with pytest.raises(PlanError, match="Unknown cluster"):
        bind_plan_classification({"items": [item(cluster_ids=["c001", "c999"])]}, source)
    with pytest.raises(PlanError, match="not a collected query"):
        bind_plan_classification({"items": [item(cluster_ids=["c002"])]}, source)
    source.clusters[1].queries.append(item()["primary_query"])
    with pytest.raises(PlanError, match="differs from cluster"):
        bind_plan_classification({"items": [item(cluster_ids=["c001", "c002"])]}, source)


def test_plan_rejects_duplicate_item_id_even_for_distinct_queries():
    with pytest.raises(PlanError, match="Duplicate plan item id"):
        validate_plan(plan(item(), c002_item() | {"id": "a001"}), core())


@pytest.mark.asyncio
async def test_reserve_plan_requests_today_plus_seven_without_inventing_topics(db, product, tmp_path):
    missing = tuple(f"2026-12-{d:02d}" for d in range(1, 9))
    provider = Provider({"items": [item()]})
    artifact = await plan_content(db, service(provider), PrivacyGateway(), product.id, core(),
                                  products_root=tmp_path / "products", model="fake",
                                  reserve_missing_days=missing)
    payload = json.loads(provider.requests[0].messages[0].content)
    assert payload["target_article_count"] == 8
    assert payload["reserve_missing_days"] == list(missing)
    assert len(SeoContentPlan.model_validate_json(artifact.content).items) == 1


@pytest.mark.asyncio
async def test_seed_repetitions_are_corrected_without_inventing_queries(db, product, tmp_path):
    provider = Provider({"seeds": ["онлайн запись", "ОНЛАЙН ЗАПИСЬ", " онлайн запись "]},
                        {"seeds": ["онлайн запись", "запись к мастеру", "crm для салона"]})
    seeds = await plan_seeds(db, service(provider), PrivacyGateway(), product.id,
                             products_root=tmp_path / "products", model="fake")
    assert seeds == ["онлайн запись", "запись к мастеру", "crm для салона"]
    assert len(provider.requests) == 2


@pytest.mark.asyncio
async def test_seed_schema_error_from_provider_gets_bounded_correction(db, product, tmp_path):
    from app.seo.contracts import SeedList

    class InvalidFirstProvider(Provider):
        async def generate(self, request):
            if not self.requests:
                self.requests.append(request)
                SeedList.model_validate({"seeds": []})
            return await super().generate(request)

    provider = InvalidFirstProvider({"seeds": ["онлайн запись", "запись к мастеру", "crm для салона"]})
    seeds = await plan_seeds(db, service(provider), PrivacyGateway(), product.id,
                             products_root=tmp_path / "products", model="fake")
    assert len(seeds) == 3
    assert len(provider.requests) == 2


@pytest.mark.asyncio
async def test_reference_plan_resolves_exact_collected_query(db, product, tmp_path):
    proposal = item()
    for key in ("primary_query", "stage", "intent"):
        proposal.pop(key)
    proposal["primary_query_ref"] = "c001:2"
    provider = Provider({"items": [proposal]})
    artifact = await plan_content(db, service(provider), PrivacyGateway(), product.id, core(),
                                  products_root=tmp_path / "products", model="fake")
    saved = SeoContentPlan.model_validate_json(artifact.content).items[0]
    assert saved.primary_query == core().clusters[0].queries[1]
    assert (saved.stage, saved.intent) == ("awareness", "informational")
    wire = provider.requests[0].response_schema["$defs"]["PlanItem"]
    assert "primary_query_ref" in wire["required"]
    assert "primary_query" not in wire["properties"]
    payload = json.loads(provider.requests[0].messages[0].content)
    assert payload["clusters"][0]["query_refs"] == ["c001:1", "c001:2"]


@pytest.mark.parametrize("ref,cluster_ids", [("c001:99", ["c001"]), ("c002:1", ["c001"])])
def test_reference_plan_rejects_unknown_or_uncited_query(ref, cluster_ids):
    from app.seo.planner import bind_plan_classification
    proposal = item(cluster_ids=cluster_ids)
    proposal.pop("primary_query")
    proposal["primary_query_ref"] = ref
    with pytest.raises(PlanError, match="Primary query"):
        bind_plan_classification({"items": [proposal]}, core())


def _dikidi_core():
    source = core()
    base = source.clusters[0]
    q = "как настроить онлайн запись дикиди"
    return source.model_copy(update={"clusters": [
        base.model_copy(update={"head_query": q, "queries": [q, *base.queries]}),
        source.clusters[1],
    ]})


@pytest.mark.asyncio
async def test_named_platform_mismatch_drops_only_that_item(db, product, tmp_path):
    source = _dikidi_core()
    wrong = item(id="a009", primary_query=source.clusters[0].head_query,
                 working_title="Как настроить онлайн запись в YClients, Masters и Яндекс.Картах")
    provider = Provider({"items": [wrong, item()]})
    artifact = await plan_content(db, service(provider), PrivacyGateway(), product.id, source,
                                  products_root=tmp_path / "products", model="fake")
    assert [row.id for row in SeoContentPlan.model_validate_json(artifact.content).items] == ["a001"]
    assert len(provider.requests) == 1


@pytest.mark.asyncio
async def test_all_platform_mismatches_get_one_correction_and_accept_alias(db, product, tmp_path):
    source = _dikidi_core()
    wrong = item(primary_query=source.clusters[0].head_query, working_title="Как настроить запись в YClients")
    right = wrong | {"working_title": "Как настроить онлайн-запись в DIKIDI"}
    provider = Provider({"items": [wrong]}, {"items": [right]})
    artifact = await plan_content(db, service(provider), PrivacyGateway(), product.id, source,
                                  products_root=tmp_path / "products", model="fake")
    assert SeoContentPlan.model_validate_json(artifact.content).items[0].working_title == right["working_title"]
    assert len(provider.requests) == 2


@pytest.mark.asyncio
async def test_booking_query_variants_do_not_replan_same_topic_or_discard_different_intent(db, product, tmp_path):
    from app.seo.queue import queue_plan
    source = core()
    q = "ведение записи клиентов"
    c = source.clusters[0]
    source = source.model_copy(update={"clusters": [
        c.model_copy(update={"queries": [*c.queries, q]}), source.clusters[1],
    ]})
    dup = item(id="a009", primary_query=q, working_title="Ведение записи клиентов без переписки")
    provider = Provider({"items": [item(), dup, c002_item()]})
    saved = await plan_content(db, service(provider), PrivacyGateway(), product.id, source,
                               products_root=tmp_path / "products", model="fake")
    assert [row.id for row in SeoContentPlan.model_validate_json(saved.content).items] == ["a001", "a002"]
    queue_plan(db, saved, {c.id: c for c in source.clusters})
    distinct = item(primary_query="как вести запись клиентов в салоне",
                    working_title="Запись в салоне: как составить график смен")
    next_provider = Provider({"items": [distinct]})
    await plan_content(db, service(next_provider), PrivacyGateway(), product.id, source,
                       products_root=tmp_path / "products", model="fake")
    sent = json.loads(next_provider.requests[0].messages[0].content)
    assert sent["clusters"][0]["queries"] == ["как вести запись клиентов в салоне"]


@pytest.mark.asyncio
async def test_exact_duplicates_and_bad_headline_leave_good_candidate_without_retry(db, product, tmp_path):
    source = _dikidi_core()
    q = source.clusters[0].head_query
    wrong = item(id="a009", primary_query=q, working_title="Как настроить запись в YClients")
    right = item(id="a008", primary_query=q, working_title="Онлайн-запись в DIKIDI: настройка")
    repeated = item(id="a007", primary_query=q, working_title="Настройка записи в Дикиди")
    provider = Provider({"items": [wrong, right, repeated, item()]})
    article_plan = await plan_content(db, service(provider), PrivacyGateway(), product.id, source,
                                      products_root=tmp_path / "products", model="fake")
    assert [row.id for row in SeoContentPlan.model_validate_json(article_plan.content).items] == ["a008", "a001"]
    assert len(provider.requests) == 1


@pytest.mark.asyncio
async def test_servgo_skips_stock_problem_without_discarding_usable_query_slot(db, product, tmp_path):
    generic = item(id="a009", reader_problem="Повысить эффективность бизнеса.")
    concrete = item(reader_problem="Администратор теряет брони, когда два человека отвечают в одном чате.")
    provider = Provider({"items": [generic, concrete]})
    saved = await plan_content(db, service(provider), PrivacyGateway(), product.id, core(),
                               products_root=tmp_path / "products", model="fake")
    assert [row.id for row in SeoContentPlan.model_validate_json(saved.content).items] == ["a001"]
    assert len(provider.requests) == 1
    assert "worked example" in provider.requests[0].system_prompt


@pytest.mark.asyncio
async def test_servgo_stock_problem_gets_only_the_existing_correction(db, product, tmp_path):
    generic = item(reader_problem="Как сэкономить время?")
    concrete = item(reader_problem="Кто подтвердит перенос, если администратор не работает вечером?")
    provider = Provider({"items": [generic]}, {"items": [concrete]})
    saved = await plan_content(db, service(provider), PrivacyGateway(), product.id, core(),
                              products_root=tmp_path / "products", model="fake")
    assert SeoContentPlan.model_validate_json(saved.content).items[0].reader_problem == concrete["reader_problem"]
    assert len(provider.requests) == 2
    assert "concrete buyer decision or operational constraint" in provider.requests[1].messages[-1].content


@pytest.mark.asyncio
async def test_servgo_automation_paraphrase_and_distinct_qualifier(db, product, tmp_path):
    from app.seo.queue import queue_plan
    source = core()
    base = source.clusters[0]
    primary = "автоматизация записи клиентов"
    duplicate = "как автоматизировать запись клиентов"
    qualified = "как автоматизировать запись клиентов после рабочего дня"
    source = source.model_copy(update={"clusters": [
        base.model_copy(update={"head_query": primary, "queries": [primary, duplicate, qualified]}),
        source.clusters[1],
    ]})
    first = item(primary_query=primary, working_title="Автоматизация записи: единый календарь")
    dup = item(id="a009", primary_query=duplicate, working_title="Автоматизируем бронирование без переписки")
    provider = Provider({"items": [first, dup]})
    saved = await plan_content(db, service(provider), PrivacyGateway(), product.id, source,
                               products_root=tmp_path / "products", model="fake")
    assert [row.primary_query for row in SeoContentPlan.model_validate_json(saved.content).items] == [primary]
    queue_plan(db, saved, {c.id: c for c in source.clusters})
    distinct = item(primary_query=qualified, working_title="Как принимать записи вечером без администратора")
    later = Provider({"items": [distinct]})
    await plan_content(db, service(later), PrivacyGateway(), product.id, source,
                       products_root=tmp_path / "products", model="fake")
    sent = json.loads(later.requests[0].messages[0].content)
    assert sent["clusters"][0]["queries"] == [qualified]


def test_servgo_pilot_does_not_change_other_company_selection():
    from app.seo.planner import _select_distinct_topics, _topic_key
    vague = item(reader_problem="Сэкономить время.")
    chosen = _select_distinct_topics(plan(vague), set(), set(), lambda _: None)
    assert len(chosen.items) == 1
    assert _topic_key("автоматизация записи клиентов") != _topic_key("как автоматизировать запись клиентов")
    assert _topic_key("как автоматизировать онлайн-запись клиентов", servgo_pilot=True) != _topic_key(
        "как автоматизировать запись клиентов", servgo_pilot=True)


@pytest.mark.parametrize("queries", [
    ["автоматизация записи клиентов", "автоматизация запись", "автоматизация бронирования",
     "как автоматизировать запись клиентов"],
    ["ведение клиентской базы", "как правильно вести базу клиентов", "как вести клиентскую базу"],
    ["ведение записей", "журнал записей клиентов", "как вести журнал записей клиентов"],
])
def test_servgo_observed_generic_query_duplicates_share_topic(queries):
    from app.seo.planner import _topic_key
    assert len({_topic_key(q, servgo_pilot=True) for q in queries}) == 1
    assert len({_topic_key(q, servgo_pilot=False) for q in queries}) > 1


@pytest.mark.parametrize(("generic", "specific"), [
    ("автоматизация бронирования", "автоматизация бронирования катеров"),
    ("автоматизация запись", "автоматизация онлайн-записи клиентов"),
    ("ведение клиентской базы", "программа для ведения клиентской базы салона красоты"),
    ("ведение записей", "журнал записей клиентов бесплатно"),
    ("ведение записей", "журнал записей клиентов в автосервисе"),
])
def test_servgo_alias_does_not_remove_search_modifiers(generic, specific):
    from app.seo.planner import _topic_key
    assert _topic_key(generic, servgo_pilot=True) != _topic_key(specific, servgo_pilot=True)


def test_servgo_fresh_core_skips_existing_generic_topic_only():
    from app.seo.planner import fresh_core
    source = core()
    base = source.clusters[0]
    source = source.model_copy(update={"clusters": [
        base.model_copy(update={"head_query": "ведение клиентской базы",
                                "queries": ["ведение клиентской базы", "как правильно вести базу клиентов",
                                            "программа для ведения клиентской базы салона красоты"]}),
    ]})
    fresh = fresh_core(source, {"ведение клиентской базы"}, servgo_pilot=True)
    assert fresh.clusters[0].queries == ["программа для ведения клиентской базы салона красоты"]
