"""Guard the UI-owned text, markup and styles against decorative action arrows.

Real browser coverage of chat video cards and the full completed video screen is in
scripts/check_studio_reference_ui.py and scripts/check_growth_live.py. Content, directional controls and semantic
change sequences must not be rewritten by a blanket arrow sanitizer.
"""
from pathlib import Path
import re


API = Path(__file__).resolve().parents[1] / "app" / "api"


def test_action_arrows_do_not_return_in_studio_source():
    # Keep arrow semantics in instructions, analytics icons and before/after
    # comparisons. Everything else in these UI sources is reviewed explicitly.
    semantic_lines = {
        "content_studio.py": ("\"Публикации\"", "Одна тема → адаптации", "Публикационная аналитика"),
        "tune.py": ("join(main)", "join(critic)", "основная → запасные"),
        "vk_publishing.py": ("Работа с API» → «Ключи доступа", "Управление → Работа с API"),
        "studio_accounts.py": ("Настройки → Маркетинг",),
        "team_dashboard_assets/team.js": ("models.join(' → ')",),
        "ai_chat_assets/ai-chat.js": ("sales_manager: \"↗\"", "item.from} → ${item.to}"),
        "dispatcher_assets/dispatcher.js": ("было → станет", "item.from + ' → ' + item.to"),
    }
    decorative = re.compile(
        r"[←↑→↓↖↗↘↙➜➝➔]|&(?:larr|uarr|rarr|darr|nearr|nwarr|searr|swarr);"
        r"|&#(?:859[2-9]|860[01]|x219[0-9]);|\\(?:u)?219[0-9]", re.IGNORECASE
    )
    errors = []
    for path in API.rglob("*"):
        if path.suffix not in {".py", ".js", ".css", ".html"} or path.name.endswith(".bundle.js"):
            continue
        rel = path.relative_to(API).as_posix()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if decorative.search(line) and not any(
                fragment in line for fragment in semantic_lines.get(rel, ())
            ):
                errors.append(f"{rel}:{number}")
    assert not errors, "Review newly introduced arrow glyphs: " + ", ".join(errors)


def test_content_links_retained_and_action_controls_not_underlined():
    # Distinguish standalone action links from article/chat prose hyperlinks.
    css = (API / "assets/growth-live.css").read_text()
    assert "text-decoration:underline" not in css
    dispatcher_css = (API / "dispatcher_assets/dispatcher.css").read_text()
    assert ".dp-link::after" not in dispatcher_css
    assert "dp-resource-arrow" not in (API / "dispatcher_assets/dispatcher.js").read_text()
    assert "Посмотреть видео →" not in (API / "dispatcher_assets/dispatcher.js").read_text()
    assert ".ai-msg-body a {\n  color: var(--s-accent);\n  text-decoration: underline;" in (
        API / "ai_chat_assets/ai-chat.css"
    ).read_text()
