from contextlib import asynccontextmanager

from fastapi import FastAPI, Depends
from app.api.content_studio_auth import require_studio_auth, require_studio_csrf

from app.api.health import router as health_router

from app.llm.text_policy_654 import apply_on_startup as apply_text_policy_654


@asynccontextmanager
async def lifespan(_app: FastAPI):
    apply_text_policy_654()
    yield


app = FastAPI(title="AI Growth OS", version="0.1.0", lifespan=lifespan)
from app.api.content_studio_auth import StudioOriginError
from app.api.content_studio_errors import studio_origin_error
app.add_exception_handler(StudioOriginError, studio_origin_error)
app.include_router(health_router)

from app.api.products import router as products_router
app.include_router(products_router, dependencies=[Depends(require_studio_auth), Depends(require_studio_csrf)])

from app.api.research_sources import router as research_sources_router
app.include_router(research_sources_router, dependencies=[Depends(require_studio_auth), Depends(require_studio_csrf)])

from app.api.competitive_intelligence import router as intelligence_router
app.include_router(intelligence_router, dependencies=[Depends(require_studio_auth), Depends(require_studio_csrf)])


from app.api.control import router as control_router
app.include_router(control_router, dependencies=[Depends(require_studio_auth), Depends(require_studio_csrf)])

from app.api.company_profiles import router as company_profiles_router
app.include_router(company_profiles_router, dependencies=[Depends(require_studio_auth), Depends(require_studio_csrf)])

from app.api.company_intake import router as company_intake_router
app.include_router(company_intake_router, dependencies=[Depends(require_studio_auth), Depends(require_studio_csrf)])

from app.api.yandex_discovery import router as yandex_discovery_router
app.include_router(yandex_discovery_router, dependencies=[Depends(require_studio_auth), Depends(require_studio_csrf)])

# Public sign-in page; registered before the protected Studio routes.
from app.api.studio_login import router as studio_login_router
app.include_router(studio_login_router)
from app.api.studio_sso import router as studio_sso_router
app.include_router(studio_sso_router)
from app.api.content_studio import brand_router as studio_brand_router, router as content_studio_router
app.include_router(studio_brand_router)
app.include_router(content_studio_router)
from app.api.content_studio_company import router as content_studio_company_router
app.include_router(content_studio_company_router)
from app.api.brand_kit import router as brand_kit_router
app.include_router(brand_kit_router)
from app.api.brand_kit_design import router as brand_kit_design_router
app.include_router(brand_kit_design_router)
from app.api.brand_story_editor import router as brand_story_editor_router
app.include_router(brand_story_editor_router)
from app.api.tune import router as tune_router
app.include_router(tune_router)

from app.api.comments import router as comments_router
app.include_router(comments_router, dependencies=[Depends(require_studio_auth), Depends(require_studio_csrf)])
# Instagram OAuth is protected by the exact same Studio company scope;
# only Meta's HMAC-verified webhook endpoint is public.
from app.api.comments_instagram import studio_router as instagram_studio_router, public_router as instagram_webhook_router
app.include_router(instagram_studio_router, dependencies=[Depends(require_studio_auth), Depends(require_studio_csrf)])
app.include_router(instagram_webhook_router)
from app.api.vk_publishing import router as vk_publishing_router
app.include_router(vk_publishing_router)
from app.api.vk_callbacks import public_router as vk_callback_public, studio_router as vk_callback_studio
app.include_router(vk_callback_public)
app.include_router(vk_callback_studio)
from app.api.team_dashboard import router as team_dashboard_router
app.include_router(team_dashboard_router)

from app.api.whiteboard import router as whiteboard_router
app.include_router(whiteboard_router)

# Public read-only feed of published articles for the blog on servgo.ru.
from app.api.public_blog import router as public_blog_router
app.include_router(public_blog_router)

from app.api.dispatcher import router as dispatcher_router
app.include_router(dispatcher_router)
from app.api.admin_schedule_dispatch import router as admin_schedule_dispatch_router
app.include_router(admin_schedule_dispatch_router)

from app.api.studio_accounts import router as studio_accounts_router
app.include_router(studio_accounts_router)
from app.api.internal_models import router as internal_models_router
app.include_router(internal_models_router)

from app.api.voice import service_router as voice_service_router, studio_router as voice_studio_router
app.include_router(voice_studio_router)
app.include_router(voice_service_router)

# Review-only UI: disabled unless explicitly enabled; existing Studio remains unchanged.
from app.api.growth_design_preview import router as growth_design_preview_router
app.include_router(growth_design_preview_router)

from app.api.growth_live import router as growth_live_router, GrowthDesignMiddleware
app.include_router(growth_live_router)
app.add_middleware(GrowthDesignMiddleware)

from app.api.growth_campaigns import router as growth_campaigns_router
app.include_router(growth_campaigns_router)

from app.api.ai_chat import router as ai_chat_router
app.include_router(ai_chat_router)
