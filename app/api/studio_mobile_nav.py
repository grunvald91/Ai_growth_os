"""Common order for the mobile Studio menu, independent of the page shell."""

# Shell-specific actions (owner-only Mail, logout, switch company) remain
# opt-in: each shell provides the links it is already allowed to render.
STUDIO_MOBILE_GROUPS = (
    ("Контент и продвижение", ("calendar", "seo", "plan", "materials", "review", "channels", "campaigns", "mail", "comments")),
    ("Аналитика и исследования", ("analytics", "intelligence")),
    ("ИИ-инструменты", ("team", "tune", "speed")),
    ("Компания и управление", ("profile", "brand", "accounts", "switch", "servgo", "logout")),
)
