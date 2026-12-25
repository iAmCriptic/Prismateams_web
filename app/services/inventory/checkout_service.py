"""Checkout service: create checkouts, return items, refresh status."""

from __future__ import annotations

from datetime import datetime, date, timedelta
from typing import Iterable, Optional, Sequence
import re

from app import db
from app.models.inventory import Checkout, CheckoutItem, Product
from app.utils.qr_code import generate_borrow_qr_code
from app.utils.common import portal_now_naive
from sqlalchemy import or_
import secrets
import string


BLOCKED_STATUSES = frozenset({"borrowed", "in_repair", "defective", "missing", "retired"})
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class CheckoutUnavailableError(ValueError):
    """Mindestens ein angefragtes Produkt ist nicht ausleihbar — Checkout wird nicht angelegt."""

    def __init__(self, product_labels: Sequence[str]):
        labels = [str(label).strip() for label in product_labels if str(label).strip()]
        self.product_labels = labels
        super().__init__("products_unavailable")

    @property
    def products_display(self) -> str:
        return ", ".join(self.product_labels)


def checkout_error_message(exc: BaseException) -> str:
    """User-facing Meldung für create_checkout-Fehler (i18n)."""
    from app.utils.i18n import translate

    if isinstance(exc, CheckoutUnavailableError):
        return translate(
            "inventory.flash.products_unavailable",
            products=exc.products_display or "—",
        )
    code = str(exc)
    if code:
        key = f"inventory.flash.{code}"
        msg = translate(key)
        if msg != key:
            return msg
    return translate("inventory.flash.borrow_failed")


def generate_checkout_number() -> str:
    timestamp = portal_now_naive().strftime("%Y%m%d%H%M%S")
    random_part = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(4))
    return f"CHK-{timestamp}-{random_part}"


def _as_datetime(value) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time())
    raise ValueError("Invalid date/datetime")


def create_checkout(
    *,
    product_ids: Sequence[int],
    event_name: str,
    borrower_name: str,
    created_by_id: int,
    start_date=None,
    end_date=None,
    borrower_id: Optional[int] = None,
    contact_email: Optional[str] = None,
    require_event: bool = True,
    require_end_date: bool = True,
    event_id: Optional[int] = None,
    event_appointment_id: Optional[int] = None,
    product_source_sets: Optional[dict] = None,
    consumable_quantities: Optional[dict] = None,
) -> Checkout:
    event_name = (event_name or "").strip()
    borrower_name = (borrower_name or "").strip()
    contact_email = (contact_email or "").strip() or None

    if not require_event and not event_name:
        event_name = "Quick Scan"
    if require_event and not event_name:
        raise ValueError("event_name_required")
    if not borrower_name:
        raise ValueError("borrower_name_required")
    consumable_quantities = consumable_quantities or {}
    if not product_ids and not consumable_quantities:
        raise ValueError("no_products")

    # Deduplicate IDs (preserve order) to avoid double CheckoutItems / double status flips
    seen_ids: set[int] = set()
    unique_ids: list[int] = []
    for raw_pid in product_ids:
        try:
            pid = int(raw_pid)
        except (TypeError, ValueError):
            continue
        if pid in seen_ids:
            continue
        seen_ids.add(pid)
        unique_ids.append(pid)
    if not unique_ids and not consumable_quantities:
        raise ValueError("no_products")

    if not borrower_id:
        if not contact_email:
            raise ValueError("contact_email_required")
        if not EMAIL_RE.match(contact_email):
            raise ValueError("contact_email_invalid")
    else:
        # Portal-User: E-Mail optional speichern, aber nicht erzwingen
        contact_email = contact_email

    start_dt = _as_datetime(start_date) if start_date else portal_now_naive()
    if end_date:
        end_dt = _as_datetime(end_date)
    elif require_end_date:
        raise ValueError("end_date_required")
    else:
        end_dt = start_dt + timedelta(days=1)

    if end_dt < start_dt:
        raise ValueError("end_before_start")

    # Row-lock products (ordered by id → fewer deadlocks) before availability check
    products = (
        Product.query.filter(Product.id.in_(unique_ids))
        .order_by(Product.id.asc())
        .with_for_update()
        .all()
    )
    by_id = {p.id: p for p in products}
    available = []
    unavailable_labels: list[str] = []
    for pid in unique_ids:
        product = by_id.get(pid)
        if not product:
            unavailable_labels.append(f"#{pid}")
            continue
        if product.status != "available":
            unavailable_labels.append(product.name or f"#{pid}")
            continue
        available.append(product)

    available_assets = [p for p in available if p.item_type != "consumable"]
    available_consumables = {}
    if consumable_quantities:
        consumable_ids = []
        requested_by_id: dict[int, int] = {}
        for raw_pid, raw_qty in consumable_quantities.items():
            try:
                pid = int(raw_pid)
                qty = int(raw_qty)
            except (TypeError, ValueError):
                continue
            if qty <= 0:
                continue
            consumable_ids.append(pid)
            requested_by_id[pid] = qty
        if consumable_ids:
            consumables = (
                Product.query.filter(Product.id.in_(consumable_ids))
                .order_by(Product.id.asc())
                .with_for_update()
                .all()
            )
            found_ids = {p.id for p in consumables}
            for pid in consumable_ids:
                if pid not in found_ids:
                    unavailable_labels.append(f"#{pid}")
            valid = {}
            for product in consumables:
                requested_qty = requested_by_id.get(product.id, 0)
                label = product.name or f"#{product.id}"
                if product.item_type != "consumable":
                    unavailable_labels.append(label)
                    continue
                if product.status != "available":
                    unavailable_labels.append(label)
                    continue
                if requested_qty > int(product.total_available or 0):
                    unavailable_labels.append(label)
                    continue
                valid[product.id] = (product, requested_qty)
            available_consumables = valid
        else:
            available_consumables = {}

    if unavailable_labels:
        raise CheckoutUnavailableError(unavailable_labels)

    if not available_assets and not available_consumables:
        raise ValueError("no_available_products")

    checkout_number = generate_checkout_number()
    checkout = Checkout(
        checkout_number=checkout_number,
        event_name=event_name,
        borrower_name=borrower_name,
        borrower_id=borrower_id,
        contact_email=contact_email,
        start_date=start_dt,
        end_date=end_dt,
        status="active",
        created_by=created_by_id,
        qr_code_data=generate_borrow_qr_code(checkout_number),
        event_id=event_id,
        event_appointment_id=event_appointment_id,
    )
    db.session.add(checkout)
    db.session.flush()

    for product in available_assets:
        source_set_id = None
        if product_source_sets:
            raw = product_source_sets.get(product.id)
            if raw is None:
                raw = product_source_sets.get(str(product.id))
            try:
                source_set_id = int(raw) if raw is not None else None
            except (TypeError, ValueError):
                source_set_id = None
        db.session.add(
            CheckoutItem(
                checkout_id=checkout.id,
                product_id=product.id,
                source_set_id=source_set_id,
                returned_at=None,
            )
        )
        from app.services.inventory import LifecycleService
        LifecycleService.change_status(
            product,
            "borrowed",
            created_by_id,
            reason="checkout",
            note=checkout_number,
        )

    if available_consumables:
        from app.services.inventory.stock_service import StockService

        for product, qty in available_consumables.values():
            StockService.reserve_stock(
                product,
                qty,
                created_by_id,
                reason=f"Checkout {checkout_number}",
                context_type="borrow",
                context_id=checkout_number,
            )
            db.session.add(
                CheckoutItem(
                    checkout_id=checkout.id,
                    product_id=product.id,
                    source_set_id=None,
                    returned_at=None,
                    legacy_transaction_id=qty,
                )
            )

    checkout.refresh_status()
    db.session.commit()

    receipt_email_sent = False
    try:
        from app.utils.email_sender import send_borrow_receipt_email
        receipt_email_sent = bool(send_borrow_receipt_email(checkout))
    except Exception as email_err:
        import logging
        logging.error(f"Borrow receipt email failed for {checkout.checkout_number}: {email_err}")
        receipt_email_sent = False
    checkout.receipt_email_sent = receipt_email_sent
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        checkout.receipt_email_sent = receipt_email_sent

    try:
        from app.utils.notifications import send_inventory_borrow_notification
        send_inventory_borrow_notification(checkout, actor_id=created_by_id)
    except Exception as notify_err:
        import logging
        logging.warning(
            "Inventory-Borrow-Benachrichtigung fehlgeschlagen für %s: %s",
            checkout.checkout_number,
            notify_err,
        )

    return checkout


def user_can_return_checkout(user, checkout: Checkout) -> bool:
    """Admin, Ausleiher oder Ersteller dürfen zurückgeben (wie PDF-Endpoints)."""
    if not user or not checkout:
        return False
    if getattr(user, "is_admin", False):
        return True
    uid = getattr(user, "id", None)
    if uid is None:
        return False
    return checkout.borrower_id == uid or checkout.created_by == uid


def ensure_user_can_return_checkout(user, checkout: Checkout) -> None:
    if not user_can_return_checkout(user, checkout):
        raise PermissionError("return_forbidden")


def return_checkout_items(
    item_ids: Iterable[int],
    *,
    mark_defective: bool = False,
    damage_image_path: Optional[str] = None,
    actor=None,
) -> list[CheckoutItem]:
    from sqlalchemy.orm import joinedload
    from app.services.inventory.stock_service import StockService

    id_list = sorted({int(i) for i in item_ids})
    items = (
        CheckoutItem.query.options(
            joinedload(CheckoutItem.checkout),
            joinedload(CheckoutItem.product),
        )
        .filter(CheckoutItem.id.in_(id_list))
        .order_by(CheckoutItem.id.asc())
        .with_for_update()
        .all()
    )
    if not items:
        raise ValueError("no_items")

    if actor is not None:
        seen_checkout_ids: set[int] = set()
        for item in items:
            checkout = item.checkout
            if not checkout:
                raise PermissionError("return_forbidden")
            if checkout.id in seen_checkout_ids:
                continue
            seen_checkout_ids.add(checkout.id)
            ensure_user_can_return_checkout(actor, checkout)

    now = portal_now_naive()
    checkouts = {}
    returned = []
    for item in items:
        if item.returned_at is not None:
            continue
        item.returned_at = now
        if item.product:
            if item.product.item_type == "consumable":
                qty = int(item.legacy_transaction_id or 1)
                qty = max(1, qty)
                if item.checkout and item.checkout.created_by:
                    # ValueError (z. B. insufficient_reserved_stock) bewusst durchreichen —
                    # sonst bleibt quantity_reserved inkonsistent bei „erfolgreicher“ Rückgabe.
                    StockService.release_reserved_stock(
                        item.product,
                        qty,
                        user_id=item.checkout.created_by,
                        reason=f"Return {item.checkout.checkout_number}",
                        context_type="borrow",
                        context_id=item.checkout.checkout_number,
                    )
            else:
                from app.services.inventory import LifecycleService
                actor_id = (
                    getattr(actor, "id", None)
                    or (item.checkout.created_by if item.checkout else None)
                )
                if mark_defective:
                    if damage_image_path:
                        item.product.damage_image_path = damage_image_path
                    if actor_id:
                        LifecycleService.change_status(
                            item.product,
                            "defective",
                            actor_id,
                            reason="return_defective",
                            note=item.checkout.checkout_number if item.checkout else None,
                        )
                elif actor_id:
                    LifecycleService.change_status(
                        item.product,
                        "available",
                        actor_id,
                        reason="return",
                        note=item.checkout.checkout_number if item.checkout else None,
                    )
        checkouts[item.checkout_id] = item.checkout
        returned.append(item)

    for checkout in checkouts.values():
        if checkout:
            checkout.refresh_status()

    db.session.commit()

    return_email_sent = True
    if returned:
        try:
            from app.utils.email_sender import send_return_confirmation_email
            by_checkout = {}
            for item in returned:
                if item.checkout_id not in by_checkout:
                    by_checkout[item.checkout_id] = []
                by_checkout[item.checkout_id].append(item)
            for checkout_id, items in by_checkout.items():
                checkout = checkouts.get(checkout_id) or items[0].checkout
                if checkout:
                    if not send_return_confirmation_email(checkout, returned_items=items):
                        return_email_sent = False
        except Exception as email_err:
            import logging
            logging.error(f"Return confirmation email failed: {email_err}")
            return_email_sent = False

    for item in returned:
        item.return_email_sent = return_email_sent
    for checkout in checkouts.values():
        if checkout:
            checkout.return_email_sent = return_email_sent
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()

    return returned


def return_checkout_by_ref(
    ref: str,
    item_ids: Optional[Sequence[int]] = None,
    *,
    actor=None,
) -> Checkout:
    """Return items by checkout_number, qr payload, or numeric id."""
    checkout = find_checkout(ref)
    if not checkout:
        raise ValueError("checkout_not_found")

    if actor is not None:
        ensure_user_can_return_checkout(actor, checkout)

    targets = checkout.active_items
    if item_ids:
        id_set = set(int(i) for i in item_ids)
        targets = [i for i in targets if i.id in id_set]
    if not targets:
        raise ValueError("no_active_items")

    returned = return_checkout_items([i.id for i in targets], actor=actor)
    db.session.refresh(checkout)
    checkout.return_email_sent = (
        getattr(returned[0], "return_email_sent", True) if returned else True
    )
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
    return checkout


def resolve_return_item_ids(raw_id: int) -> list[int]:
    """Ambige transaction_id auf CheckoutItem-IDs auflösen.

    Reihenfolge (wie return-pdf / Mobile):
    1. CheckoutItem.id (Historie-UI)
    2. Checkout.id → aktive Items, sonst alle Items
    3. legacy_transaction_id
    """
    item = CheckoutItem.query.get(int(raw_id))
    if item:
        return [item.id]

    checkout = Checkout.query.get(int(raw_id))
    if checkout:
        active = [i.id for i in checkout.active_items]
        if active:
            return active
        return [i.id for i in checkout.items]

    legacy_items = CheckoutItem.query.filter_by(legacy_transaction_id=int(raw_id)).all()
    if legacy_items:
        return [i.id for i in legacy_items]

    raise ValueError("no_items")


def find_checkout(ref: str) -> Optional[Checkout]:
    if not ref:
        return None
    ref = ref.strip()
    if ref.upper().startswith("BORROW-"):
        ref = ref[7:]
    if ref.upper().startswith("CHECKOUT-"):
        ref = ref[9:]

    checkout = Checkout.query.filter_by(checkout_number=ref).first()
    if checkout:
        return checkout
    checkout = Checkout.query.filter_by(qr_code_data=ref).first()
    if checkout:
        return checkout
    checkout = Checkout.query.filter_by(qr_code_data=f"BORROW-{ref}").first()
    if checkout:
        return checkout
    checkout = Checkout.query.filter_by(legacy_borrow_group_id=ref).first()
    if checkout:
        return checkout
    if ref.isdigit():
        return Checkout.query.get(int(ref))
    return None


def find_active_checkout_item_for_product(
    product_id: int,
    *,
    actor=None,
) -> Optional[CheckoutItem]:
    q = (
        CheckoutItem.query.join(Checkout)
        .filter(
            CheckoutItem.product_id == product_id,
            CheckoutItem.returned_at.is_(None),
            Checkout.status.in_(("active", "partially_returned")),
        )
    )
    if actor is not None and not getattr(actor, "is_admin", False):
        uid = getattr(actor, "id", None)
        if uid is not None:
            q = q.filter(or_(Checkout.borrower_id == uid, Checkout.created_by == uid))
    return q.order_by(CheckoutItem.id.desc()).first()


def looks_like_return_qr(ref: str) -> bool:
    """True if payload looks like a checkout/borrow return code."""
    if not ref:
        return False
    raw = ref.strip()
    upper = raw.upper()
    if upper.startswith("BORROW-") or upper.startswith("CHECKOUT-") or upper.startswith("CHK-"):
        return True
    return find_checkout(raw) is not None


def serialize_checkout(checkout: Checkout) -> dict:
    return {
        "id": checkout.id,
        "checkout_number": checkout.checkout_number,
        "event_name": checkout.event_name,
        "borrower_name": checkout.borrower_name,
        "borrower_id": checkout.borrower_id,
        "contact_email": checkout.contact_email,
        "start_date": checkout.start_date.isoformat() if checkout.start_date else None,
        "end_date": checkout.end_date.isoformat() if checkout.end_date else None,
        "status": checkout.status,
        "is_overdue": checkout.is_overdue,
        "qr_code_data": checkout.qr_code_data,
        "item_count": len(checkout.items),
        "active_count": len(checkout.active_items),
        "items": [
            {
                "id": item.id,
                "product_id": item.product_id,
                "product_name": item.product.name if item.product else None,
                "serial_number": item.product.serial_number if item.product else None,
                "quantity": (int(item.legacy_transaction_id or 1) if item.product and item.product.item_type == "consumable" else 1),
                "returned_at": item.returned_at.isoformat() if item.returned_at else None,
                "is_out": item.is_out,
            }
            for item in checkout.items
        ],
    }
