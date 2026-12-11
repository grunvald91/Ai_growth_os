"""Independent booking context; the live BookingBot role is checked by the caller.

Product is the existing dispatcher persistence anchor, not an activated
Growth workspace. Never match by company name or silently reassign a link.
"""
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.domain import Product
from app.schedule.source import linked_business_ids
from app.sso.models import ScheduleBusinessContext, StudioBusinessLink


class ScheduleContextConflict(ValueError):
    pass


def private_product_ids():
    return select(ScheduleBusinessContext.product_id)


def is_private_product(db, product_id):
    return db.scalar(select(ScheduleBusinessContext.servgo_business_id).where(
        ScheduleBusinessContext.product_id == product_id)) is not None


def booking_business_ids(db, product_id, *, admin_business_id=None):
    """Ordinary Studio users can use only ordinary links.

    The private mapping is usable solely by a server-scoped admin surface,
    with its exact checked business id. Never accept a mapping from the model.
    """
    private = db.scalar(select(ScheduleBusinessContext.servgo_business_id).where(
        ScheduleBusinessContext.product_id == product_id))
    ordinary = linked_business_ids(db, product_id)
    if private is not None:
        return [private] if admin_business_id == private and not ordinary else []
    if admin_business_id is not None:
        return ordinary if ordinary == [admin_business_id] else []
    return ordinary


def _existing(db, business_id):
    private = db.get(ScheduleBusinessContext, business_id)
    link = db.scalar(select(StudioBusinessLink).where(
        StudioBusinessLink.servgo_business_id == business_id))
    # Do not silently repair ambiguous historical marketing links.
    if link is not None and (db.get(Product, link.product_id) is None
            or linked_business_ids(db, link.product_id) != [business_id]
            or is_private_product(db, link.product_id)):
        raise ScheduleContextConflict("ambiguous_marketing_link")
    # Keep an initialized schedule context stable if marketing is linked later.
    if private is not None:
        product = db.get(Product, private.product_id)
        if product is None or booking_business_ids(db, product.id, admin_business_id=business_id) != [business_id]:
            raise ScheduleContextConflict("invalid_private_context")
        return product
    return db.get(Product, link.product_id) if link is not None else None


def resolve_schedule_product(db, business_id, *, provision=False):
    """Call only after a fresh server-to-server role check.

    Existing unique Growth links keep their history. Missing links receive a
    private anchor on first use; no intake, profile, task, marketing link,
    SEO opt-in, or LLM call. DB uniqueness arbitrates concurrent first use.
    Confirm/receipt must never create a new anchor.
    """
    if type(business_id) is not int or not 0 < business_id < 2**31:
        raise ScheduleContextConflict("invalid_business_id")
    existing = _existing(db, business_id)
    if existing is not None or not provision:
        return existing
    product = Product(name="Расписание ServGo", slug="schedule-context-" + uuid4().hex)
    try:
        db.add(product)
        db.flush()
        db.add(ScheduleBusinessContext(servgo_business_id=business_id, product_id=product.id))
        db.commit()
    except IntegrityError:
        # The losing transaction must not leave an orphan Product.
        db.rollback()
        existing = _existing(db, business_id)
        if existing is None:
            raise ScheduleContextConflict("context_creation_conflict") from None
        return existing
    return _existing(db, business_id)
