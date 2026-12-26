"""Synthetic regression for malformed Russian explainer rewrites."""
from uuid import uuid4

import pytest

from app.content.whiteboard.contracts import (
    WhiteboardBeat, WhiteboardRequest, WhiteboardScene, WhiteboardStoryboard,
)
from app.content.whiteboard.story_validation import (
    factual_text_issues, rewrite_text_issues, story_text_issues, story_text_metrics,
)


def _request(**kwargs):
    return WhiteboardRequest(product_id=uuid4(), topic="Как испаряется вода",
                             duration_seconds="auto", scenes=6, **kwargs)


def _story(lines, *, cta="Подпишитесь на канал и поставьте лайк, если вам было интересно!",
           labels=None, visuals=None):
    beats = [WhiteboardBeat(label=labels[i] if labels else "Движение воды",
                            narration=line, visual=visuals[i] if visuals else "Изображение двух капель воды на поверхности")
             for i, line in enumerate(lines)]
    scenes = [WhiteboardScene(title="Движение воды", beats=beats[i:i+2])
              for i in range(0, len(beats), 2)]
    if cta:
        scenes[-1].beats.append(WhiteboardBeat(label="Призыв", narration=cta,
                                              visual="Кнопка подписки на канал"))
    return WhiteboardStoryboard(scenes=scenes)


_FULL = [
    "Почему лужа исчезает даже тогда, когда солнце совсем не нагревает землю вокруг неё?",
    "Молекулы воды непрерывно движутся, сталкиваются друг с другом и иногда покидают поверхность.",
    "Для этого отдельным молекулам нужна достаточная скорость, чтобы преодолеть притяжение со стороны соседей.",
    "В воздухе над лужей постепенно накапливается водяной пар, который мешает испарению воды.",
    "Если воздух движется, поток уносит влажный слой и освобождает место новым молекулам пара.",
    "Поэтому даже прохладный ветер способен ускорить высыхание мокрой поверхности без яркого солнца.",
    "При высокой влажности процесс замедляется, поскольку воздуху труднее принимать новую порцию водяного пара.",
    "Когда поверхность получает тепло, больше молекул воды способны покинуть её и перейти в воздух.",
    "Но кипение для испарения необязательно, вода уходит постепенно даже при комнатной температуре.",
    "Сравните две одинаковые лужи: на ветру одна высохнет раньше, чем другая в тени."
]


def test_actual_failure_shape_synthetic_regression():
    request = _request()
    draft = _story(_FULL)
    edited = _story([_FULL[0], _FULL[1], _FULL[2], _FULL[3].replace("постепенно", "постепенно сейчас")])
    bad = _story(["A hint appears...", "Look over there for now.", "...pressure...", "...vapor..."],
                 labels=["Water moves", "Air over water", "Pressure", "Vapor"],
                 visuals=["macro...", "picture", "diagram", "chart..."])
    assert (story_text_metrics(draft, request).scenes,
            story_text_metrics(draft, request).factual_words,
            story_text_metrics(draft, request).cta_words) == (5, 127, 10)
    assert (story_text_metrics(edited, request).scenes,
            story_text_metrics(edited, request).factual_words,
            story_text_metrics(edited, request).cta_words) == (2, 51, 10)
    assert (story_text_metrics(bad, request).scenes,
            story_text_metrics(bad, request).factual_words,
            story_text_metrics(bad, request).cta_words) == (2, 10, 10)
    assert not story_text_issues(draft, request)
    assert {"REWRITE_TEXT_LOSS", "REWRITE_SCOPE_LOSS"} <= set(rewrite_text_issues(draft, edited, request))
    assert {"NARRATION_LANGUAGE", "NARRATION_FRAGMENT", "LABEL_LANGUAGE", "VISUAL_FRAGMENT",
            "EXPLANATION_TOO_SHORT", "CTA_DOMINATES", "REWRITE_TEXT_LOSS",
            "REWRITE_BEAT_TRUNCATED"} <= set(rewrite_text_issues(edited, bad, request))


def test_auto_valid_short_explanation_does_not_need_sixty_seconds():
    request = _request(cta_position="off")
    draft = _story([
        "Вода испаряется с поверхности, когда молекулы получают достаточную скорость.",
        "Ветер уносит влажный воздух и поэтому вода высыхает быстрее.",
        "Поток воздуха освобождает место новым молекулам пара над поверхностью воды.",
        "Испарение ускоряется при ветре даже без солнечных лучей."
    ], cta="")
    edited = _story([
        "Вода испаряется с поверхности, когда молекулы получают достаточную скорость.",
        "Ветер уносит влажный воздух, освобождая место новой порции пара.",
        "Поэтому мокрая поверхность высыхает быстрее даже без солнечных лучей.",
        "Так ветер помогает воде испаряться и продолжает процесс высыхания."
    ], cta="")
    assert not rewrite_text_issues(draft, edited, request)
    compact = _story([
        "Молекулы воды покидают поверхность, когда получают достаточно энергии.",
        "Ветер уносит влажный слой воздуха, поэтому новые молекулы воды свободнее переходят в пар."
    ], cta="")
    assert not story_text_issues(compact, request)
    assert story_text_metrics(compact, request).scenes == 1


@pytest.mark.parametrize("spoken", [
    "Раствор NaCl понижает температуру замерзания воды.",
    "При работе API запрос идёт через HTTPS.",
    "Вода H2O испаряется, когда молекулы получают достаточную скорость.",
    "Проверим pH и температуру раствора.",
    "На YouTube можно посмотреть несколько объяснений.",
    "Подключение Wi-Fi использует радиосигнал.",
    "В формуле E=mc² энергия связана с массой.",
    "Это работает… но только при достаточном нагревании.",
    "Лёд тает.",
    "Соль? Почему она действует?",
    "NaCl понижает температуру замерзания."
])
def test_technical_names_formulas_and_normal_ellipsis_are_not_blocked(spoken):
    assert not factual_text_issues(spoken)


@pytest.mark.parametrize("spoken", ["...масса...", "TBD, ...", "The water evaporates slowly.", "Схема...", "Пар.", "Лёд melts", "Соль. Лёд. Рассол."])
def test_incomplete_or_foreign_authored_utterances_fail(spoken):
    assert factual_text_issues(spoken)


def test_pure_technical_diagram_labels_and_owner_cta_are_accepted():
    custom = "Пожалуйста, расскажите нашим друзья́м об этом опыте и оставьте подробный комментарий с вашими наблюдениями, вопросами и другими идеями"
    request = _request(call_to_action=custom)
    story = _story(["Раствор NaCl понижает температуру замерзания воды.",
                    "Вода H2O остаётся жидкой ниже обычной температуры замерзания."],
                   cta=custom, labels=["NaCl", "−21°"])
    assert not story_text_issues(story, request)
    assert story_text_metrics(story, request).cta_share > 0.4
