import io
import os
import re
import secrets
import statistics
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Form, Request
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import update
from sqlalchemy.orm import Session

from models import (
    init_db, get_db, SessionLocal,
    Supplier, Part, PartRequest, Ping, Outbox, PriceObservation,
    InternalInventory, Order, DecisionFeedback, BuyerPreference,
)
from matching import (
    match_parts, extract_core, extract_spec_tag, detect_brand, calculate_delivery
)
from notifications import send_whatsapp, DEMO_MODE
from ai import (
    identify_part_from_image, extract_stock_rows, explain_alternative_fit, active_ai_provider
)
from seed import seed_db

WAVE_GAP_SECONDS = int(os.getenv("WAVE_GAP_SECONDS", "120"))
OPS_PHONE = os.getenv("OPS_PHONE", "+919999900000")
BASELINE_HOURS = float(os.getenv("BASELINE_HOURS", "48"))
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000")

DELIVERY_STAGES = ["po_sent", "supplier_packed", "picked_up", "in_transit", "delivered"]

AREA_COORDS = {
    "Hingna MIDC": (21.1060, 78.9950),
    "Butibori": (20.9380, 79.0070),
    "MIHAN": (21.0570, 79.0510),
    "Kalmeshwar": (21.2360, 78.9180),
    "Sitabuldi": (21.1458, 79.0850),
    "Wadi": (21.1520, 79.0060),
    "Dharampeth": (21.1420, 79.0610),
}

app = FastAPI(title="Purzivo API", version="2.0.0")
app.mount("/static", StaticFiles(directory="static"), name="static")


def utcnow():
    return datetime.now(timezone.utc)


def _as_aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


@app.on_event("startup")
def on_startup():
    init_db()
    db = SessionLocal()
    try:
        seed_db(db)
    finally:
        db.close()


# ---------- Helpers ----------

def next_short_code(db: Session, supplier_id: int) -> str:
    active_codes = {
        p.short_code for p in
        db.query(Ping).filter(Ping.supplier_id == supplier_id, Ping.answer.is_(None)).all()
    }
    for letter in "ABCDEFGHJKLMNPQRSTUVWXYZ":
        if letter not in active_codes:
            return letter
    return secrets.token_hex(1).upper()


def create_pings_for_wave(db: Session, req: PartRequest, matches_slice: list, wave: int):
    created = []
    for m in matches_slice:
        token = secrets.token_urlsafe(8)
        code = next_short_code(db, m["supplier_id"])
        ping = Ping(
            request_id=req.id,
            supplier_id=m["supplier_id"],
            part_id=m["part_id"],
            token=token,
            short_code=code,
            wave=wave,
            sent_at=utcnow(),
        )
        db.add(ping)
        db.flush()
        link = f"{PUBLIC_BASE_URL}/r/{token}"
        body = (
            f"Purzivo SOS [{code}] ({req.urgency}): Need {req.preferred_qty}x {m['part_no']} ({m['part_name']}). "
            f"Buyer: {req.buyer_name}, {m['distance_km']} km away. "
            f"Reply '1 {code}' for YES, '2 {code}' for NO, or tap: {link}"
        )
        send_whatsapp(db, m["supplier_phone"], body)
        created.append(ping)
    db.commit()
    return created


def advance_request_wave(db: Session, req: PartRequest) -> dict:
    """Advance one open request: send Wave 2 if not sent yet, else escalate."""
    if req.status != "open":
        return {"status": req.status, "action": "none"}

    existing_waves = {p.wave for p in db.query(Ping).filter(Ping.request_id == req.id).all()}
    wave2_matches = (req.matches or [])[3:8]
    if 2 not in existing_waves and wave2_matches:
        pings = create_pings_for_wave(db, req, wave2_matches, wave=2)
        req.next_wave_at = None
        req.escalate_at = utcnow() + timedelta(seconds=WAVE_GAP_SECONDS)
        db.commit()
        return {"status": "open", "action": "wave2_sent", "pings_created": len(pings)}

    req.status = "escalated"
    req.escalate_at = None
    # Mild reliability decay for unanswered wave-1 suppliers
    unanswered = db.query(Ping).filter(Ping.request_id == req.id, Ping.answer.is_(None)).all()
    for p in unanswered:
        sup = db.query(Supplier).filter(Supplier.id == p.supplier_id).first()
        if sup:
            sup.reliability = max(0.20, round(sup.reliability - 0.02, 3))
    db.commit()
    send_whatsapp(
        db,
        OPS_PHONE,
        f"ESCALATION: Request #{req.id} ({req.query}) for {req.buyer_name} ({req.buyer_phone}) has no lock yet. Please phone suppliers."
    )
    return {"status": "escalated", "action": "escalated_to_ops"}


def schedule_wave2_and_escalation(request_id: int):
    def worker():
        time.sleep(WAVE_GAP_SECONDS)
        db = SessionLocal()
        try:
            req = db.query(PartRequest).filter(PartRequest.id == request_id).first()
            if not req or req.status != "open":
                return
            res = advance_request_wave(db, req)
            if res.get("action") == "wave2_sent":
                time.sleep(WAVE_GAP_SECONDS)
                db.refresh(req)
                if req.status == "open":
                    advance_request_wave(db, req)
        finally:
            db.close()

    threading.Thread(target=worker, daemon=True).start()


def compute_price_check(
    db: Session,
    core: str,
    quoted_price: Optional[float],
    brand: Optional[str] = None,
):
    obs = []
    scope = "core+brand"
    if brand:
        obs = [
            o.price for o in db.query(PriceObservation)
            .filter(PriceObservation.core == core, PriceObservation.brand.ilike(brand))
            .all() if o.price is not None and o.price > 0
        ]
    if len(obs) < 2:
        scope = "cross-brand median"
        obs = [
            o.price for o in db.query(PriceObservation)
            .filter(PriceObservation.core == core)
            .all() if o.price is not None and o.price > 0
        ]
    median = round(statistics.median(obs), 2) if obs else None
    flagged = False
    pct_above = None
    if median and quoted_price and quoted_price > median * 1.30:
        flagged = True
        pct_above = round(((quoted_price - median) / median) * 100, 1)
    return {
        "median_price": median,
        "median_scope": scope,
        "price_flagged": flagged,
        "pct_above_median": pct_above,
    }


def enrich_matches_with_prices(db: Session, matches: list) -> list:
    enriched = []
    for m in matches:
        pc = compute_price_check(db, m.get("core", ""), m.get("price"), m.get("brand"))
        enriched.append({**m, **pc})
    return enriched


def process_supplier_reply(db: Session, ping: Ping, answer: str, quoted_price: Optional[float] = None):
    ans = answer.strip().lower()
    if ans in ("1", "yes", "y", "have", "available"):
        ans = "yes"
    elif ans in ("2", "no", "n", "unavailable"):
        ans = "no"
    else:
        raise HTTPException(status_code=400, detail="Reply must be yes/1 or no/2")

    ping.answered_at = utcnow()
    ping.answer = ans
    if quoted_price is not None:
        ping.quoted_price = quoted_price

    sup = db.query(Supplier).filter(Supplier.id == ping.supplier_id).first()
    if ans == "no":
        if sup:
            sup.reliability = min(1.0, round(sup.reliability + 0.01, 3))
        db.commit()
        return {"status": "recorded", "message": "Thanks for replying. Marked unavailable."}

    # Atomic soft-lock on the first YES
    result = db.execute(
        update(PartRequest)
        .where(PartRequest.id == ping.request_id, PartRequest.status.in_(["open", "escalated", "wanted"]))
        .values(status="locked", locked_at=utcnow(), locked_ping_id=ping.id)
    )
    if result.rowcount == 0:
        db.commit()
        return {"status": "taken", "message": "Already taken by another supplier. Thanks for replying!"}

    if sup:
        sup.reliability = min(1.0, round(sup.reliability + 0.03, 3))

    req = db.query(PartRequest).filter(PartRequest.id == ping.request_id).first()
    part = db.query(Part).filter(Part.id == ping.part_id).first()
    price_to_store = quoted_price if quoted_price is not None else (part.price if part else None)
    if price_to_store and part:
        db.add(PriceObservation(
            core=part.core, brand=part.brand, supplier_id=ping.supplier_id,
            price=price_to_store, condition="new"
        ))
    db.commit()

    price_info = compute_price_check(db, part.core if part else "", price_to_store, part.brand if part else None)
    flag_txt = (
        f" WARNING: {price_info['pct_above_median']}% above {price_info['median_scope']} Rs {price_info['median_price']}!"
        if price_info["price_flagged"] else ""
    )
    sup_phone = sup.phone if sup else ""
    sup_name = sup.name if sup else "Supplier"
    send_whatsapp(
        db,
        req.buyer_phone,
        f"HOLD CONFIRMED: {sup_name} has {part.part_no if part else req.query} ({part.brand if part else ''}). "
        f"Phone: {sup_phone}. Price: Rs {price_to_store or 'TBD'}.{flag_txt} "
        f"Tap YES on Purzivo to place PO & dispatch delivery."
    )
    return {
        "status": "locked",
        "message": "Held for buyer confirmation! We'll send the PO as soon as the buyer taps YES.",
        "price_check": price_info,
    }


def _estimate_downtime_saved(cost_per_hr: float, eta_min: int) -> float:
    actual_hrs = max(0.05, float(eta_min) / 60.0)
    return round(max(0.0, BASELINE_HOURS - actual_hrs) * float(cost_per_hr or 15000.0), 0)


def _get_or_create_pref(db: Session, buyer_phone: str, core: str) -> BuyerPreference:
    pref = db.query(BuyerPreference).filter(
        BuyerPreference.buyer_phone == buyer_phone,
        BuyerPreference.core == core,
    ).first()
    if not pref:
        pref = BuyerPreference(
            buyer_phone=buyer_phone, core=core,
            allowed_brands=[], blocked_brands=[], blocked_suppliers=[],
        )
        db.add(pref)
        db.flush()
    return pref


def serialize_order(db: Session, o: Order):
    sup = db.query(Supplier).filter(Supplier.id == o.supplier_id).first()
    part = db.query(Part).filter(Part.id == o.part_id).first()
    return {
        "id": o.id,
        "po_number": o.po_number,
        "request_id": o.request_id,
        "supplier_name": sup.name if sup else "Unknown",
        "supplier_phone": sup.phone if sup else "",
        "part_name": part.name if part else "",
        "part_no": part.part_no if part else "",
        "brand": part.brand if part else "",
        "qty": o.qty,
        "unit_price": o.unit_price,
        "delivery_fee": o.delivery_fee,
        "delivery_mode": o.delivery_mode,
        "distance_km": o.distance_km,
        "eta_min": o.eta_min,
        "eta_breakdown": o.eta_breakdown,
        "total_amount": o.total_amount,
        "downtime_value_saved": o.downtime_value_saved,
        "status": o.status,
        "pickup_otp": o.pickup_otp,
        "auto_ordered": o.auto_ordered,
        "created_at": o.created_at.isoformat() if o.created_at else None,
        "delivered_at": o.delivered_at.isoformat() if o.delivered_at else None,
    }


def serialize_request(db: Session, req: PartRequest):
    pings = db.query(Ping).filter(Ping.request_id == req.id).all()
    sup_map = {s.id: s for s in db.query(Supplier).all()}
    ping_list = []
    locked_info = None
    for p in pings:
        sup = sup_map.get(p.supplier_id)
        item = {
            "id": p.id,
            "token": p.token,
            "short_code": p.short_code,
            "supplier_id": p.supplier_id,
            "supplier_name": sup.name if sup else "Unknown",
            "supplier_phone": sup.phone if sup else "",
            "wave": p.wave,
            "sent_at": p.sent_at.isoformat() if p.sent_at else None,
            "answered_at": p.answered_at.isoformat() if p.answered_at else None,
            "answer": p.answer,
            "quoted_price": p.quoted_price,
        }
        ping_list.append(item)
        if req.locked_ping_id == p.id:
            part = db.query(Part).filter(Part.id == p.part_id).first()
            match_meta = next((m for m in (req.matches or []) if m.get("supplier_id") == p.supplier_id), {})
            eff_price = p.quoted_price if p.quoted_price is not None else (part.price if part else None)
            price_info = compute_price_check(db, part.core if part else "", eff_price, part.brand if part else None)
            dist = match_meta.get("distance_km", 5.0)
            deliv = calculate_delivery(dist, part.weight_kg if part else 0.5, req.preferred_qty, req.urgency, eff_price)
            locked_info = {
                "ping_id": p.id,
                "part_id": p.part_id,
                "supplier_id": p.supplier_id,
                "supplier_name": sup.name if sup else "Unknown",
                "supplier_phone": sup.phone if sup else "",
                "part_no": part.part_no if part else "",
                "brand": part.brand if part else "",
                "distance_km": dist,
                "price": eff_price,
                **deliv,
                **price_info,
                "downtime_value_saved": _estimate_downtime_saved(req.cost_per_hr, deliv["eta_min"]),
            }

    order = db.query(Order).filter(Order.request_id == req.id).order_by(Order.id.desc()).first()
    matches = req.matches or []
    rec = matches[0] if matches else None
    alt = next((m for m in matches[1:] if m.get("fit_verdict") == "Drop-in Fit" and m.get("brand") != (rec or {}).get("brand")), matches[1] if len(matches) > 1 else None)

    return {
        "id": req.id,
        "buyer_name": req.buyer_name,
        "buyer_phone": req.buyer_phone,
        "query": req.query,
        "urgency": req.urgency,
        "source": req.source,
        "trigger_note": req.trigger_note,
        "machine": req.machine,
        "preferred_qty": req.preferred_qty,
        "lat": req.lat,
        "lon": req.lon,
        "status": req.status,
        "cost_per_hr": req.cost_per_hr,
        "matches": matches,
        "recommended": rec,
        "best_alternative": alt,
        "pings": ping_list,
        "locked_info": locked_info,
        "order": serialize_order(db, order) if order else None,
        "created_at": req.created_at.isoformat() if req.created_at else None,
        "locked_at": req.locked_at.isoformat() if req.locked_at else None,
    }


def _create_order_from_match(
    db: Session,
    req: PartRequest,
    supplier_id: int,
    part_id: int,
    qty: int,
    unit_price: float,
    ping_id: Optional[int] = None,
    approved_by: str = "buyer",
    auto_ordered: bool = False,
) -> Order:
    part = db.query(Part).filter(Part.id == part_id).first()
    sup = db.query(Supplier).filter(Supplier.id == supplier_id).first()
    if not part or not sup:
        raise HTTPException(status_code=404, detail="Part or supplier not found")

    match_meta = next((m for m in (req.matches or []) if m.get("part_id") == part_id), {})
    dist = float(match_meta.get("distance_km", 5.0))
    deliv = calculate_delivery(dist, part.weight_kg, qty, req.urgency, unit_price)
    total = round((unit_price * qty) + deliv["delivery_fee"], 0)
    saved = _estimate_downtime_saved(req.cost_per_hr, deliv["eta_min"])

    seq = db.query(Order).count() + 1
    po_no = f"PZ-{utcnow().year}-{seq:04d}"
    otp = str(secrets.randbelow(9000) + 1000)

    order = Order(
        po_number=po_no,
        request_id=req.id,
        ping_id=ping_id,
        supplier_id=supplier_id,
        part_id=part_id,
        qty=qty,
        unit_price=unit_price,
        delivery_fee=deliv["delivery_fee"],
        delivery_mode=deliv["delivery_mode"],
        distance_km=dist,
        eta_min=deliv["eta_min"],
        eta_breakdown=deliv["eta_breakdown"],
        total_amount=total,
        downtime_value_saved=saved,
        status="po_sent",
        approved_by=approved_by,
        auto_ordered=auto_ordered,
        pickup_otp=otp,
    )
    db.add(order)

    # Decrement stock safely
    part.qty = max(0, part.qty - qty)
    req.status = "ordered"
    if not req.locked_at:
        req.locked_at = utcnow()
    if ping_id and not req.locked_ping_id:
        req.locked_ping_id = ping_id

    db.commit()
    db.refresh(order)

    send_whatsapp(
        db,
        sup.phone,
        f"PO ISSUED {po_no}: {qty}x {part.part_no} ({part.brand}) @ Rs {unit_price}/unit. "
        f"Dispatch: {deliv['delivery_mode']} ({dist} km). Pickup OTP: {otp}. Pack within 5 min."
    )
    send_whatsapp(
        db,
        req.buyer_phone,
        f"ORDER PLACED {po_no}: {sup.name} ({part.brand} {part.part_no}). "
        f"Total Rs {total} (incl. Rs {deliv['delivery_fee']} {deliv['delivery_mode']}). "
        f"ETA {deliv['eta_min']} min. Downtime protected: Rs {saved}."
    )
    return order


# ---------- Schemas ----------

class RequestCreate(BaseModel):
    buyer_name: str
    buyer_phone: str
    query: str
    urgency: str = "Line is down"
    area: Optional[str] = None
    lat: float = 21.1060
    lon: float = 78.9950
    cost_per_hr: float = 15000.0
    preferred_qty: int = 1
    machine: str = ""


class RespondBody(BaseModel):
    answer: str
    quoted_price: Optional[float] = None


class DecisionBody(BaseModel):
    action: str  # "yes" or "no"
    part_id: Optional[int] = None
    supplier_id: Optional[int] = None
    qty: Optional[int] = None
    reason_code: str = ""  # too_expensive/wrong_qty/brand_spec/have_stock/not_urgent/trust_supplier
    note: str = ""
    max_price_override: Optional[float] = None


class SupplierCreate(BaseModel):
    name: str
    phone: str
    area: str
    lat: float = 21.1458
    lon: float = 79.0882


# ---------- Routes ----------

@app.get("/", response_class=HTMLResponse)
def root():
    return FileResponse("static/index.html")


@app.get("/r/{token}", response_class=HTMLResponse)
def supplier_response_page(token: str):
    return FileResponse("static/index.html")


@app.get("/healthz")
def healthz():
    return {"ok": True, "demo_mode": DEMO_MODE, "ai_provider": active_ai_provider()}


@app.get("/api/catalog")
def get_catalog(category: Optional[str] = None, db: Session = Depends(get_db)):
    q = db.query(Part, Supplier).join(Supplier, Part.supplier_id == Supplier.id)
    if category:
        q = q.filter(Part.category == category)
    rows = q.all()
    categories = sorted({p.category for p, _ in db.query(Part, Supplier).join(Supplier, Part.supplier_id == Supplier.id).all()})
    by_core = {}
    for p, s in rows:
        key = (p.category, p.part_no)
        entry = by_core.setdefault(key, {
            "category": p.category,
            "part_no": p.part_no,
            "name": re.sub(r"\s*\([^)]*\)$", "", p.name),
            "spec_tag": p.spec_tag,
            "weight_kg": p.weight_kg,
            "brands": set(),
            "suppliers": 0,
            "min_price": p.price,
            "total_qty": 0,
        })
        entry["brands"].add(p.brand)
        entry["suppliers"] += 1
        entry["total_qty"] += p.qty
        if p.price is not None and (entry["min_price"] is None or p.price < entry["min_price"]):
            entry["min_price"] = p.price
    items = [{**v, "brands": sorted(v["brands"])} for v in by_core.values()]
    items.sort(key=lambda x: (x["category"], x["part_no"]))
    return {"categories": categories, "total_canonical": len(items), "total_stock_rows": len(rows), "items": items}


@app.post("/api/requests")
def create_request(payload: RequestCreate, db: Session = Depends(get_db)):
    lat, lon = payload.lat, payload.lon
    if payload.area and payload.area in AREA_COORDS:
        lat, lon = AREA_COORDS[payload.area]

    matches = match_parts(
        db, payload.query, lat, lon, limit=8,
        buyer_phone=payload.buyer_phone, urgency=payload.urgency, qty=payload.preferred_qty,
    )
    matches = enrich_matches_with_prices(db, matches)
    status = "open" if matches else "wanted"
    now = utcnow()
    req = PartRequest(
        buyer_name=payload.buyer_name,
        buyer_phone=payload.buyer_phone,
        query=payload.query,
        urgency=payload.urgency,
        source="manual",
        machine=payload.machine,
        preferred_qty=max(1, payload.preferred_qty),
        lat=lat,
        lon=lon,
        status=status,
        cost_per_hr=payload.cost_per_hr,
        matches=matches,
        next_wave_at=(now + timedelta(seconds=WAVE_GAP_SECONDS)) if matches else None,
        escalate_at=(now + timedelta(seconds=WAVE_GAP_SECONDS * 2)) if matches else None,
    )
    db.add(req)
    db.commit()
    db.refresh(req)

    if matches:
        create_pings_for_wave(db, req, matches[:3], wave=1)
        if os.getenv("DISABLE_BACKGROUND_WAVES", "0") != "1":
            schedule_wave2_and_escalation(req.id)

    return serialize_request(db, req)


@app.get("/api/requests")
def list_requests(status: Optional[str] = None, source: Optional[str] = None, db: Session = Depends(get_db)):
    q = db.query(PartRequest)
    if status:
        q = q.filter(PartRequest.status == status)
    if source:
        q = q.filter(PartRequest.source == source)
    reqs = q.order_by(PartRequest.id.desc()).limit(50).all()
    return [serialize_request(db, r) for r in reqs]


@app.get("/api/requests/{request_id}")
def get_request(request_id: int, db: Session = Depends(get_db)):
    req = db.query(PartRequest).filter(PartRequest.id == request_id).first()
    if not req:
        raise HTTPException(status_code=404, detail="Request not found")
    return serialize_request(db, req)


@app.post("/api/requests/{request_id}/advance-wave")
def trigger_advance_wave(request_id: int, db: Session = Depends(get_db)):
    req = db.query(PartRequest).filter(PartRequest.id == request_id).first()
    if not req:
        raise HTTPException(status_code=404, detail="Request not found")
    res = advance_request_wave(db, req)
    return {**res, "request": serialize_request(db, req)}


@app.post("/api/requests/{request_id}/decide")
def decide_request(request_id: int, body: DecisionBody, db: Session = Depends(get_db)):
    req = db.query(PartRequest).filter(PartRequest.id == request_id).first()
    if not req:
        raise HTTPException(status_code=404, detail="Request not found")

    action = body.action.strip().lower()
    if action not in ("yes", "no"):
        raise HTTPException(status_code=400, detail="action must be yes or no")

    matches = req.matches or []
    chosen = None
    if body.part_id:
        chosen = next((m for m in matches if m.get("part_id") == body.part_id), None)
    if not chosen and req.locked_ping_id:
        lp = db.query(Ping).filter(Ping.id == req.locked_ping_id).first()
        if lp:
            chosen = next((m for m in matches if m.get("part_id") == lp.part_id), None)
    if not chosen and matches:
        chosen = matches[0]

    core = (chosen or {}).get("core") or extract_core(req.query)
    brand = (chosen or {}).get("brand") or (detect_brand(req.query) or "").upper()
    sup_id = body.supplier_id or (chosen or {}).get("supplier_id")
    part_id = body.part_id or (chosen or {}).get("part_id")
    qty = max(1, int(body.qty or req.preferred_qty or 1))
    offered_price = (chosen or {}).get("price")

    if action == "yes":
        if not part_id or not sup_id:
            raise HTTPException(status_code=400, detail="No matching part available to order")
        part = db.query(Part).filter(Part.id == part_id).first()
        if not part:
            raise HTTPException(status_code=404, detail="Part not found")
        unit_price = offered_price or part.price or 0.0
        if req.locked_ping_id:
            lp = db.query(Ping).filter(Ping.id == req.locked_ping_id).first()
            if lp and lp.quoted_price:
                unit_price = lp.quoted_price

        order = _create_order_from_match(
            db, req, sup_id, part_id, qty, unit_price, ping_id=req.locked_ping_id, approved_by=req.buyer_name
        )
        db.add(DecisionFeedback(
            request_id=req.id, buyer_phone=req.buyer_phone, core=core, brand=brand,
            supplier_id=sup_id, action="yes", reason_code="approved", note=body.note,
            offered_price=unit_price, offered_qty=qty,
        ))
        db.commit()
        return {"status": "ordered", "order": serialize_order(db, order)}

    # action == "no": capture reason & teach the preference memory!
    req.status = "rejected"
    pref = _get_or_create_pref(db, req.buyer_phone, core)
    learned_msg = []

    rc = (body.reason_code or "").strip().lower()
    if rc == "too_expensive":
        cap = body.max_price_override
        if cap is None and offered_price:
            cap = round(float(offered_price) * 0.90, 0)
        if cap:
            pref.max_unit_price = cap
            learned_msg.append(f"Saved max price cap Rs {int(cap)} for {core.upper()}.")
    elif rc == "wrong_qty":
        new_qty = max(1, int(body.qty or req.preferred_qty + 2))
        pref.preferred_qty = new_qty
        learned_msg.append(f"Updated default reorder qty to {new_qty} for {core.upper()}.")
    elif rc == "brand_spec":
        req_brand = (detect_brand(req.query) or "").upper()
        if brand and (not req_brand or brand.upper() != req_brand):
            blocked = list(pref.blocked_brands or [])
            if brand.upper() not in blocked:
                blocked.append(brand.upper())
            pref.blocked_brands = blocked
            learned_msg.append(f"Blocked brand {brand.upper()} for {core.upper()}.")
        elif req_brand:
            allowed = list(pref.allowed_brands or [])
            if req_brand not in allowed:
                allowed.append(req_brand)
            pref.allowed_brands = allowed
            learned_msg.append(f"Restricted {core.upper()} to brand {req_brand}.")
    elif rc == "have_stock":
        inv = db.query(InternalInventory).filter(
            InternalInventory.buyer_phone == req.buyer_phone,
            InternalInventory.core == core,
        ).first()
        if inv:
            inv.snooze_until = utcnow() + timedelta(days=7)
            inv.qty_on_hand = max(inv.qty_on_hand, inv.reorder_point + 1)
        learned_msg.append(f"Snoozed low-stock alerts for {core.upper()} for 7 days.")
    elif rc == "not_urgent":
        pref.urgency_default = "This week"
        learned_msg.append(f"Switched {core.upper()} default urgency to 'This week' (prioritize lowest price).")
    elif rc == "trust_supplier" and sup_id:
        blocked_s = list(pref.blocked_suppliers or [])
        if sup_id not in blocked_s:
            blocked_s.append(sup_id)
        pref.blocked_suppliers = blocked_s
        learned_msg.append(f"Blocked supplier #{sup_id} for {core.upper()}.")

    if not learned_msg:
        learned_msg.append(f"Recorded feedback ({rc or 'no_reason'}) for future ranking.")

    db.add(DecisionFeedback(
        request_id=req.id, buyer_phone=req.buyer_phone, core=core, brand=brand,
        supplier_id=sup_id, action="no", reason_code=rc, note=body.note,
        offered_price=offered_price, offered_qty=qty,
    ))
    db.commit()
    return {"status": "rejected", "reason_code": rc, "learned": " ".join(learned_msg)}


@app.get("/api/ping/{token}")
def get_ping(token: str, db: Session = Depends(get_db)):
    ping = db.query(Ping).filter(Ping.token == token).first()
    if not ping:
        raise HTTPException(status_code=404, detail="Ping not found")
    req = db.query(PartRequest).filter(PartRequest.id == ping.request_id).first()
    sup = db.query(Supplier).filter(Supplier.id == ping.supplier_id).first()
    part = db.query(Part).filter(Part.id == ping.part_id).first()
    return {
        "token": ping.token,
        "short_code": ping.short_code,
        "request_id": ping.request_id,
        "request_status": req.status if req else None,
        "urgency": req.urgency if req else None,
        "buyer_name": req.buyer_name if req else None,
        "query": req.query if req else None,
        "supplier_name": sup.name if sup else None,
        "part_name": part.name if part else None,
        "part_no": part.part_no if part else None,
        "brand": part.brand if part else None,
        "default_price": part.price if part else None,
        "answer": ping.answer,
        "already_taken": bool(req and req.status in ("locked", "ordered") and req.locked_ping_id != ping.id),
    }


@app.post("/api/respond/{token}")
def respond_ping(token: str, body: RespondBody, db: Session = Depends(get_db)):
    ping = db.query(Ping).filter(Ping.token == token).first()
    if not ping:
        raise HTTPException(status_code=404, detail="Ping not found")
    return process_supplier_reply(db, ping, body.answer, body.quoted_price)


@app.post("/api/webhook/twilio")
async def twilio_webhook(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    from_phone = str(form.get("From", "")).replace("whatsapp:", "").strip()
    raw_body = str(form.get("Body", "")).strip()

    sup = db.query(Supplier).filter(Supplier.phone.contains(from_phone[-10:])).first() if from_phone else None
    if not sup:
        return JSONResponse({"ok": False, "reason": "Supplier not found"})

    # Support disambiguated replies like "1 A" or "2 B"
    parts = raw_body.split()
    answer_token = parts[0] if parts else raw_body
    code_token = parts[1].upper() if len(parts) > 1 else None

    q = db.query(Ping).filter(Ping.supplier_id == sup.id, Ping.answer.is_(None))
    if code_token:
        ping = q.filter(Ping.short_code == code_token).order_by(Ping.id.desc()).first()
    else:
        ping = q.order_by(Ping.id.desc()).first()

    if not ping:
        msg = "No open Purzivo request found for that code."
        send_whatsapp(db, sup.phone, msg)
        return JSONResponse({"ok": False, "reason": msg})

    res = process_supplier_reply(db, ping, answer_token)
    # Always send WhatsApp confirmation back to the supplier!
    send_whatsapp(db, sup.phone, res["message"])
    return JSONResponse({"ok": True, **res})


@app.get("/api/inventory")
def list_inventory(db: Session = Depends(get_db)):
    items = db.query(InternalInventory).order_by(InternalInventory.id).all()
    now = utcnow()
    return [
        {
            "id": i.id,
            "buyer_name": i.buyer_name,
            "buyer_phone": i.buyer_phone,
            "machine": i.machine,
            "category": i.category,
            "part_name": i.part_name,
            "part_no": i.part_no,
            "core": i.core,
            "brand": i.brand,
            "qty_on_hand": i.qty_on_hand,
            "reorder_point": i.reorder_point,
            "reorder_qty": i.reorder_qty,
            "cost_per_hr": i.cost_per_hr,
            "low_stock": i.qty_on_hand <= i.reorder_point,
            "snoozed": bool(i.snooze_until and _as_aware(i.snooze_until) > now),
            "snooze_until": i.snooze_until.isoformat() if i.snooze_until else None,
        }
        for i in items
    ]


@app.post("/api/inventory/scan")
def scan_inventory_for_auto_alerts(db: Session = Depends(get_db)):
    """Proactively detect low-stock items, pre-source suppliers, and push 1-tap YES/NO alerts."""
    now = utcnow()
    items = db.query(InternalInventory).all()
    created_alerts = []
    skipped = []

    for inv in items:
        if inv.qty_on_hand > inv.reorder_point:
            continue
        if inv.snooze_until and _as_aware(inv.snooze_until) > now:
            skipped.append({"part_no": inv.part_no, "reason": "snoozed by buyer memory"})
            continue

        # Avoid duplicate active auto-alert for same machine+part
        existing_open = db.query(PartRequest).filter(
            PartRequest.source == "auto_alert",
            PartRequest.buyer_phone == inv.buyer_phone,
            PartRequest.machine == inv.machine,
            PartRequest.status.in_(["open", "locked"]),
        ).first()
        if existing_open:
            skipped.append({"part_no": inv.part_no, "reason": "active alert already open"})
            continue

        pref = db.query(BuyerPreference).filter(
            BuyerPreference.buyer_phone == inv.buyer_phone,
            BuyerPreference.core == inv.core,
        ).first()
        qty = pref.preferred_qty if (pref and pref.preferred_qty) else inv.reorder_qty
        urgency = pref.urgency_default if (pref and pref.urgency_default) else "Today"

        query = f"{inv.brand} {inv.part_no}"
        matches = match_parts(
            db, query, inv.lat, inv.lon, limit=6,
            buyer_phone=inv.buyer_phone, urgency=urgency, qty=qty,
        )
        matches = enrich_matches_with_prices(db, matches)

        trigger_note = (
            f"Auto-detected: {inv.machine} store stock is {inv.qty_on_hand} "
            f"(below min {inv.reorder_point}). Pre-checked {len(matches)} suppliers."
        )
        req = PartRequest(
            buyer_name=inv.buyer_name,
            buyer_phone=inv.buyer_phone,
            query=query,
            urgency=urgency,
            source="auto_alert",
            trigger_note=trigger_note,
            machine=inv.machine,
            preferred_qty=qty,
            lat=inv.lat,
            lon=inv.lon,
            status="open" if matches else "wanted",
            cost_per_hr=inv.cost_per_hr,
            matches=matches,
        )
        db.add(req)
        inv.last_alerted_at = now
        db.commit()
        db.refresh(req)

        if matches:
            top = matches[0]
            create_pings_for_wave(db, req, matches[:3], wave=1)
            alt = next((m for m in matches[1:] if m.get("fit_verdict") == "Drop-in Fit" and m.get("brand") != top.get("brand")), None)
            alt_txt = f" Alt: {alt['brand']} {alt['part_no']} @ Rs {alt['price']} ({alt['fit_verdict']})." if alt else ""
            saved = _estimate_downtime_saved(inv.cost_per_hr, top["eta_min"])
            send_whatsapp(
                db,
                inv.buyer_phone,
                f"PURZIVO AUTO-ALERT ({inv.machine}): {inv.part_no} stock {inv.qty_on_hand}<=min {inv.reorder_point}. "
                f"Best: {top['supplier_name']} {top['brand']} @ Rs {top['price']} + Rs {top['delivery_fee']} {top['delivery_mode']} "
                f"(ETA {top['eta_min']}m, protects Rs {saved}).{alt_txt} Reply YES to order or NO with reason."
            )
        created_alerts.append(serialize_request(db, req))

    return {"alerts_created": len(created_alerts), "alerts": created_alerts, "skipped": skipped}


@app.get("/api/orders")
def list_orders(db: Session = Depends(get_db)):
    orders = db.query(Order).order_by(Order.id.desc()).limit(50).all()
    return [serialize_order(db, o) for o in orders]


@app.post("/api/orders/{order_id}/advance")
def advance_order_status(order_id: int, db: Session = Depends(get_db)):
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.status in ("delivered", "cancelled"):
        return serialize_order(db, order)
    idx = DELIVERY_STAGES.index(order.status) if order.status in DELIVERY_STAGES else 0
    order.status = DELIVERY_STAGES[min(idx + 1, len(DELIVERY_STAGES) - 1)]
    if order.status == "delivered":
        order.delivered_at = utcnow()
    db.commit()
    db.refresh(order)

    req = db.query(PartRequest).filter(PartRequest.id == order.request_id).first()
    if req:
        send_whatsapp(db, req.buyer_phone, f"DELIVERY UPDATE {order.po_number}: Status is now '{order.status}'.")
    return serialize_order(db, order)


@app.get("/api/memory")
def list_memory(db: Session = Depends(get_db)):
    prefs = db.query(BuyerPreference).order_by(BuyerPreference.updated_at.desc()).all()
    return [
        {
            "id": p.id,
            "buyer_phone": p.buyer_phone,
            "core": p.core,
            "max_unit_price": p.max_unit_price,
            "allowed_brands": p.allowed_brands or [],
            "blocked_brands": p.blocked_brands or [],
            "blocked_suppliers": p.blocked_suppliers or [],
            "preferred_qty": p.preferred_qty,
            "urgency_default": p.urgency_default,
        }
        for p in prefs
    ]


@app.delete("/api/memory/{pref_id}")
def delete_memory(pref_id: int, db: Session = Depends(get_db)):
    pref = db.query(BuyerPreference).filter(BuyerPreference.id == pref_id).first()
    if not pref:
        raise HTTPException(status_code=404, detail="Preference not found")
    db.delete(pref)
    db.commit()
    return {"deleted": True}


@app.get("/api/feedback")
def list_feedback(db: Session = Depends(get_db)):
    rows = db.query(DecisionFeedback).order_by(DecisionFeedback.id.desc()).limit(50).all()
    return [
        {
            "id": f.id,
            "request_id": f.request_id,
            "core": f.core,
            "brand": f.brand,
            "action": f.action,
            "reason_code": f.reason_code,
            "note": f.note,
            "offered_price": f.offered_price,
            "created_at": f.created_at.isoformat() if f.created_at else None,
        }
        for f in rows
    ]


@app.get("/api/suppliers")
def list_suppliers(db: Session = Depends(get_db)):
    sups = db.query(Supplier).order_by(Supplier.name).all()
    return [
        {
            "id": s.id, "name": s.name, "phone": s.phone,
            "area": s.area, "lat": s.lat, "lon": s.lon,
            "reliability": round(s.reliability, 2),
        }
        for s in sups
    ]


@app.post("/api/suppliers")
def create_supplier(payload: SupplierCreate, db: Session = Depends(get_db)):
    sup = Supplier(**payload.model_dump())
    db.add(sup)
    db.commit()
    db.refresh(sup)
    return {"id": sup.id, "name": sup.name, "phone": sup.phone, "area": sup.area}


@app.post("/api/suppliers/{supplier_id}/stock")
async def ingest_stock(
    supplier_id: int,
    text: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
):
    sup = db.query(Supplier).filter(Supplier.id == supplier_id).first()
    if not sup:
        raise HTTPException(status_code=404, detail="Supplier not found")

    ai_status = "text"
    if file is not None:
        raw = await file.read()
        fname = (file.filename or "").lower()
        if fname.endswith(".xlsx"):
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
            ws = wb.active
            lines = [", ".join("" if c is None else str(c) for c in r) for r in ws.iter_rows(values_only=True)]
            rows, ai_status = extract_stock_rows(raw_text="\n".join(lines))
        else:
            rows, ai_status = extract_stock_rows(raw_text=text or "", image_bytes=raw, media_type=file.content_type or "image/jpeg")
    else:
        rows, ai_status = extract_stock_rows(raw_text=text or "")

    added = []
    for r in rows:
        pno = str(r.get("part_no") or "").strip()
        if not pno:
            continue
        core = extract_core(pno)
        brand = str(r.get("brand") or "Generic")
        name = str(r.get("name") or pno)
        category = str(r.get("category") or "Industrial Machinery")
        price = float(r["price"]) if r.get("price") not in (None, "") else None
        spec = extract_spec_tag(f"{pno} {name}")
        part = Part(
            supplier_id=sup.id,
            category=category,
            name=name,
            part_no=pno,
            brand=brand,
            core=core,
            spec_tag=spec,
            qty=int(r.get("qty") or 1),
            price=price,
        )
        db.add(part)
        if price:
            db.add(PriceObservation(core=core, brand=brand, supplier_id=sup.id, price=price, condition="new"))
        added.append({"name": name, "part_no": pno, "brand": brand, "core": core, "category": category, "qty": part.qty, "price": price})

    db.commit()

    # Check wanted board: reopen atomically & notify once (fixes v1 spam bug!)
    wanted_reqs = db.query(PartRequest).filter(PartRequest.status == "wanted").all()
    alerts = 0
    for wr in wanted_reqs:
        m = match_parts(db, wr.query, wr.lat, wr.lon, limit=5, buyer_phone=wr.buyer_phone, urgency=wr.urgency, qty=wr.preferred_qty)
        if m:
            m = enrich_matches_with_prices(db, m)
            wr.matches = m
            wr.status = "open"
            wr.source = "wanted_reopen"
            wr.wanted_notified_at = utcnow()
            create_pings_for_wave(db, wr, m[:3], wave=1)
            send_whatsapp(
                db,
                wr.buyer_phone,
                f"WANTED MATCH: {sup.name} just added stock matching '{wr.query}' ({m[0]['part_no']}). Wave 1 pings sent!"
            )
            alerts += 1
    db.commit()

    return {"added_count": len(added), "rows": added, "wanted_alerts": alerts, "ai_status": ai_status}


@app.post("/api/identify")
async def identify(file: UploadFile = File(...)):
    data = await file.read()
    line, provider = identify_part_from_image(data, file.content_type or "image/jpeg")
    return {"query": line, "provider": provider}


@app.get("/api/outbox")
def get_outbox(db: Session = Depends(get_db)):
    if not DEMO_MODE:
        raise HTTPException(status_code=403, detail="Outbox is demo-only")
    msgs = db.query(Outbox).order_by(Outbox.id.desc()).limit(60).all()
    return [
        {"id": m.id, "to": m.to, "body": m.body, "created_at": m.created_at.isoformat() if m.created_at else None}
        for m in msgs
    ]


@app.get("/api/stats")
def get_stats(db: Session = Depends(get_db)):
    reqs = db.query(PartRequest).all()
    orders = db.query(Order).all()
    feedback = db.query(DecisionFeedback).all()
    total = len(reqs)
    matched = [r for r in reqs if r.status in ("locked", "ordered")]
    match_rate = round((len(matched) / total) * 100, 1) if total else 0.0

    minutes = []
    downtime_saved = 0.0
    for r in matched:
        if r.locked_at and r.created_at:
            diff_sec = max(0.0, (_as_aware(r.locked_at) - _as_aware(r.created_at)).total_seconds())
            mins = diff_sec / 60.0
            hrs = diff_sec / 3600.0
            minutes.append(mins)
            downtime_saved += max(0.0, BASELINE_HOURS - hrs) * r.cost_per_hr

    avg_min = round(sum(minutes) / len(minutes), 2) if minutes else 0.0
    auto_alerts = sum(1 for r in reqs if r.source == "auto_alert")
    rejections = sum(1 for f in feedback if f.action == "no")
    total_order_value = round(sum(o.total_amount for o in orders), 0)

    return {
        "requests": total,
        "matched": len(matched),
        "orders_placed": len(orders),
        "total_order_value_inr": total_order_value,
        "auto_alerts": auto_alerts,
        "rejections_learned": rejections,
        "match_rate_pct": match_rate,
        "avg_minutes_to_match": avg_min,
        "baseline_hours": BASELINE_HOURS,
        "estimated_downtime_saved_inr": round(downtime_saved, 0),
        "ai_provider": active_ai_provider(),
    }
