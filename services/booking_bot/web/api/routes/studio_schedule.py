"""Read-only schedule for the marketing studio's dispatcher.

One internal method, called by the studio server with the private key (same key as the sign-in check).
It only reads: bookings for a period and, on request, free start times. Free times come from the existing
public slot calculation (`get_slots`), so there is no second availability engine. Nothing here changes a booking.

Client name, phone and e-mail are included on purpose (owner decision of 22.10.2026) so the dispatcher can answer
"who is next". Notes, payment details and Telegram ids are not sent.
"""
import hmac
import json
from datetime import date, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import CRMContact, EmployeeDayOff
from ..database import Booking, Business, Employee, Service, User, get_db
from .studio_sso import _secret, studio_role

router = APIRouter()

SCHEDULE_TZ = "Europe/Moscow"  # the same zone the public slot calculation uses for "now"


class BookingRow(BaseModel):
    id: int
    date: str
    time: str
    duration_minutes: Optional[int] = None
    status: str
    service: str
    service_id: int | None = None
    resource: Optional[str] = None
    resource_id: int | None = None
    client_name: str
    client_phone: Optional[str] = None
    client_email: Optional[str] = None
    price: Optional[int] = None
    # Who booked and when the booking was made: lets the studio tell new from returning clients and see how
    # many days ahead people book. Additive: older readers ignore them.
    client_id: Optional[int] = None
    created_at: Optional[str] = None
    # False for add-ons booked together with a main service: they do not take the master's or hall's time.
    occupies_resource: bool = True


class ResourceOut(BaseModel):
    id: int
    name: str
    # Calendar dates on which this resource can work, accounting for duty and days off.
    working_dates: list[str] | None = None


class ServiceOut(BaseModel):
    id: int
    name: str
    duration_minutes: int | None = None
    price_estimate: int | None = None


class FreeSlots(BaseModel):
    date: str
    service_id: int | None = None
    resource_id: Optional[int] = None
    resource: Optional[str] = None
    times: list[str]


class ScheduleOut(BaseModel):
    today: str
    working_hours: Optional[str] = None
    break_hours: Optional[str] = None
    step_minutes: Optional[int] = None
    resources: list[ResourceOut]
    services: list[ServiceOut] = []
    bookings: list[BookingRow]
    paused_client_ids: list[int] = []
    free_slots: list[FreeSlots] = []


def _hours(start, end) -> Optional[str]:
    return f"{start.strftime('%H:%M')}–{end.strftime('%H:%M')}" if start and end else None


def _working_dates(employee: Employee, dates: list[date], off_dates: set[date]) -> list[str]:
    """Mirror resource_works duty and days-off checks without per-day database queries."""
    allowed: set[str] | None = None
    if employee.duty_schedule:
        try:
            raw = json.loads(employee.duty_schedule)
            allowed = {item for item in raw if isinstance(item, str)} if isinstance(raw, list) else set()
        except (ValueError, TypeError):
            allowed = set()  # invalid schedule is never treated as open
    return [
        day.isoformat() for day in dates
        if day not in off_dates
        and (allowed is None or day.isoformat() in allowed)
        and (allowed is not None or employee.on_duty_date is None or employee.on_duty_date == day)
    ]


@router.get("/internal/studio/schedule", response_model=ScheduleOut)
async def studio_schedule(
    business_id: int,
    date_from: date,
    date_to: date,
    user_id: Optional[int] = None,
    with_slots: bool = Query(False),
    slot_minutes: Optional[int] = Query(None, ge=1, le=24 * 60),
    slot_service_id: Optional[int] = Query(None, ge=1),
    x_studio_key: str = Header(default=""),
    db: AsyncSession = Depends(get_db),
):
    """Bookings of the business for the period (every status, so cancellations can be counted) and, when asked,
    free start times for each day and resource."""
    if not hmac.compare_digest(x_studio_key.encode(), _secret("STUDIO_INTERNAL_KEY")):
        raise HTTPException(status_code=403, detail="Forbidden")
    # With a user id the person's access is re-checked right now (signed in from ServGo). Without one the studio
    # answers for a company that its operator linked to this business by hand, and has already checked the sign-in.
    if user_id is not None and await studio_role(db, user_id, business_id) is None:
        raise HTTPException(status_code=403, detail="Forbidden")
    if date_to < date_from:
        raise HTTPException(status_code=422, detail="date_to is before date_from")
    # Free-start calculations are relatively expensive for multiple masters.
    if with_slots and (date_to - date_from).days >= 7:
        raise HTTPException(status_code=422, detail="Free-slot request exceeds 7 days")
    if slot_service_id is not None and (not with_slots or slot_minutes is not None):
        raise HTTPException(status_code=422, detail="Service-specific slots must use service duration")
    business = await db.get(Business, business_id)
    if business is None:
        raise HTTPException(status_code=404, detail="Business not found")

    active_services = (await db.scalars(select(Service).where(
        Service.business_id == business_id, Service.is_active.is_(True),
        Service.is_additional.is_(False),
    ).order_by(Service.id))).all()
    if slot_service_id is not None and not any(s.id == slot_service_id for s in active_services):
        raise HTTPException(status_code=404, detail="Service not found")

    resources = (await db.scalars(select(Employee).where(
        Employee.business_id == business_id, Employee.is_active.is_(True),
        Employee.role.notin_(["administrator", "admin"])
    ).order_by(Employee.id))).all()

    rows = (await db.execute(
        select(Booking, Service, Employee, User)
        .join(Service, Service.id == Booking.service_id)
        .join(User, User.id == Booking.client_id)
        .outerjoin(Employee, Employee.id == Booking.employee_id)
        .where(Booking.business_id == business_id, Booking.booking_date >= date_from,
               Booking.booking_date <= date_to)
        .order_by(Booking.booking_date, Booking.booking_time, Booking.id)
    )).all()
    # One batched days-off lookup for the entire requested interval, rather than N*M queries.
    days = [date_from + timedelta(days=i) for i in range((date_to - date_from).days + 1)]
    off_by_employee: dict[int, set[date]] = {}
    if resources:
        off_rows = (await db.execute(
            select(EmployeeDayOff.employee_id, EmployeeDayOff.date).where(
                EmployeeDayOff.employee_id.in_([resource.id for resource in resources]),
                EmployeeDayOff.date >= date_from, EmployeeDayOff.date <= date_to,
            )
        )).all()
        for employee_id, off_day in off_rows:
            off_by_employee.setdefault(employee_id, set()).add(off_day)

    # A paused CRM contact should not appear as a proposed reactivation audience.
    # No CRM notes or contact details are returned for this filter.
    paused_client_ids = list((await db.scalars(select(CRMContact.user_id).where(
        CRMContact.business_id == business_id,
        CRMContact.stage == "paused",
        CRMContact.user_id.is_not(None),
    ))).all())

    bookings = [BookingRow(
        id=booking.id, date=booking.booking_date.isoformat(), time=booking.booking_time.strftime("%H:%M"),
        duration_minutes=booking.duration_minutes or booking.resource_duration_minutes,
        status=booking.status, service=service.name, service_id=service.id,
        resource=employee.name if employee else None, resource_id=employee.id if employee else None,
        client_name=client.full_name, client_phone=client.phone, client_email=client.email,
        price=booking.estimated_price, occupies_resource=bool(booking.occupies_resource),
        client_id=booking.client_id,
        created_at=booking.created_at.isoformat() if booking.created_at else None,
    ) for booking, service, employee, client in rows]

    free_slots: list[FreeSlots] = []
    if with_slots:
        # Imported here: the client routes module is large and imports half of the API.
        from .client import get_slots
        day = date_from
        while day <= date_to:
            for resource in (resources or [None]):
                # A hall with a minimum rental time has no free start shorter than that minimum, so the window asked
                # for is at least that long; otherwise the platform's own step is used.
                minutes = slot_minutes
                if slot_service_id is None and minutes is None and resource is not None and resource.min_booking_minutes:
                    step = resource.booking_interval_minutes or business.booking_interval_minutes or 30
                    minutes = max(step, resource.min_booking_minutes)
                try:
                    slots = await get_slots(
                        business_id=business_id, date=day, service_id=slot_service_id,
                        employee_id=resource.id if resource else None, duration_minutes=minutes,
                        include_unavailable=False, exclude_booking_id=None, db=db)
                except HTTPException as exc:
                    if slot_service_id is not None and exc.status_code == 422:
                        # A resource that does not offer the selected service is not an available option.
                        continue
                    raise
                free_slots.append(FreeSlots(
                    date=day.isoformat(), service_id=slot_service_id,
                    resource_id=resource.id if resource else None,
                    resource=resource.name if resource else None, times=[slot.time for slot in slots]))
            day += timedelta(days=1)

    return ScheduleOut(
        today=datetime.now(ZoneInfo(SCHEDULE_TZ)).date().isoformat(),
        working_hours=_hours(business.working_hours_start, business.working_hours_end),
        break_hours=_hours(business.break_start, business.break_end),
        step_minutes=business.booking_interval_minutes,
        resources=[ResourceOut(id=item.id, name=item.name,
                               working_dates=_working_dates(item, days, off_by_employee.get(item.id, set())))
                   for item in resources],
        services=[ServiceOut(id=item.id, name=item.name, duration_minutes=item.duration_minutes,
                             price_estimate=item.price) for item in active_services],
        bookings=bookings, paused_client_ids=paused_client_ids, free_slots=free_slots)


class BookingOptionSlot(BaseModel):
    resource_id: int
    times: list[str]


class BookingOptionsOut(BaseModel):
    business_id: int
    today: str
    timezone: str
    day: str | None
    service_id: int | None
    services: list[ServiceOut]
    resources: list[ResourceOut]
    slots: list[BookingOptionSlot]
    prepayment_enabled: bool
    business_type: str


@router.get("/internal/studio/booking-options", response_model=BookingOptionsOut)
async def studio_booking_options(
    business_id: int = Query(ge=1),
    user_id: int = Query(ge=1),
    service_id: int | None = Query(None, ge=1),
    resource_id: int | None = Query(None, ge=1),
    service_query: str = Query("", max_length=100),
    resource_query: str = Query("", max_length=100),
    day: date | None = None,
    x_studio_key: str = Header(default=""),
    db: AsyncSession = Depends(get_db),
):
    """Customer-safe options only. No booking rows, CRM contacts or customer identity."""
    if not hmac.compare_digest(x_studio_key.encode(), _secret("STUDIO_INTERNAL_KEY")):
        raise HTTPException(403, "Forbidden")
    if await studio_role(db, user_id, business_id) not in {"owner", "co_owner", "administrator"}:
        raise HTTPException(403, "Forbidden")
    business = await db.get(Business, business_id)
    if not business or not business.is_active:
        raise HTTPException(404, "Business not found")
    today = datetime.now(ZoneInfo(SCHEDULE_TZ)).date()
    if day is not None and not today <= day <= today + timedelta(days=90):
        raise HTTPException(422, "Date outside supported window")
    services_stmt = select(Service).where(Service.business_id == business_id,
        Service.is_active.is_(True), Service.is_additional.is_(False))
    if service_id is not None:
        services_stmt = services_stmt.where(Service.id == service_id)
    elif service_query.strip():
        services_stmt = services_stmt.where(Service.name.icontains(service_query.strip(), autoescape=True))
    services = list((await db.scalars(services_stmt.order_by(Service.id).limit(51))).all())
    if service_id is not None and not services:
        raise HTTPException(404, "Service not found")
    if len(services) > 50:
        raise HTTPException(422, "Narrow the service search")
    resource_stmt = select(Employee).where(Employee.business_id == business_id,
        Employee.is_active.is_(True), Employee.role.notin_(["administrator", "admin"]))
    if resource_id is not None:
        resource_stmt = resource_stmt.where(Employee.id == resource_id)
    elif resource_query.strip():
        resource_stmt = resource_stmt.where(Employee.name.icontains(resource_query.strip(), autoescape=True))
    resources = list((await db.scalars(resource_stmt.order_by(Employee.id).limit(51))).all())
    if resource_id is not None and not resources:
        raise HTTPException(404, "Resource not found")
    if len(resources) > 50:
        raise HTTPException(422, "Narrow the resource search")
    slots = []
    if day is not None and service_id is not None:
        # Overnight schedules cannot be represented safely by a date and HH:MM alone.
        if (business.working_hours_start and business.working_hours_end
                and business.working_hours_end <= business.working_hours_start):
            raise HTTPException(422, "Use the booking page for overnight schedules")
        if len(resources) > 12:
            raise HTTPException(422, "Narrow the resource search before checking slots")
        from .client import get_slots
        for resource in resources:
            try:
                available = await get_slots(business_id=business_id, date=day,
                    service_id=service_id, employee_id=resource.id, duration_minutes=None,
                    include_unavailable=False, exclude_booking_id=None, db=db)
            except HTTPException as exc:
                if exc.status_code == 422:
                    continue
                raise
            slots.append(BookingOptionSlot(resource_id=resource.id,
                times=[slot.time for slot in available if slot.available is True]))
    return BookingOptionsOut(business_id=business_id, today=today.isoformat(),
        timezone=SCHEDULE_TZ, day=day.isoformat() if day else None, service_id=service_id,
        services=[ServiceOut(id=s.id, name=s.name, duration_minutes=s.duration_minutes,
                             price_estimate=s.price) for s in services],
        resources=[ResourceOut(id=r.id, name=r.name) for r in resources],
        slots=slots, prepayment_enabled=bool(business.prepayment_enabled),
        business_type=business.business_type or "")


@router.get("/internal/studio/vk-booking-status")
async def studio_vk_booking_status(
    business_id: int = Query(ge=1),
    user_id: int = Query(ge=1),
    offer_digest: str = Query(pattern=r"^[0-9a-f]{64}$"),
    x_studio_key: str = Header(default=""),
    db: AsyncSession = Depends(get_db),
):
    """Only generic status of a redeemed invitation; no client or management token."""
    from database.models import VKBookingAttribution
    if not hmac.compare_digest(x_studio_key.encode(), _secret("STUDIO_INTERNAL_KEY")):
        raise HTTPException(403, "Forbidden")
    if await studio_role(db, user_id, business_id) not in {"owner", "co_owner", "administrator"}:
        raise HTTPException(403, "Forbidden")
    business = await db.get(Business, business_id)
    if not business or not business.is_active:
        raise HTTPException(404, "Business not found")
    attribution = await db.get(VKBookingAttribution, offer_digest)
    if not attribution or attribution.business_id != business_id:
        return {"business_id": business_id, "state": "not_redeemed", "notify": False}
    booking = await db.get(Booking, attribution.booking_id) if attribution.booking_id else None
    if booking is None or booking.business_id != business_id:
        return {"business_id": business_id, "state": "removed", "notify": False}
    states = {"pending", "confirmed", "pending_prepayment", "prepayment_sent",
              "prepayment_confirmed", "cancelled", "completed"}
    state = booking.status if booking.status in states else "other"
    return {"business_id": business_id, "state": state, "notify": attribution.notify_vk is True}
