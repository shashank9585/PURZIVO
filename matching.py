import math
import re
from typing import Optional, Tuple, Dict, List
try:
    from rapidfuzz import fuzz
except ImportError:  # pragma: no cover - lightweight fallback if rapidfuzz not installed
    import difflib

    class _FallbackFuzz:
        @staticmethod
        def token_set_ratio(a: str, b: str) -> float:
            ta = " ".join(sorted(set((a or "").split())))
            tb = " ".join(sorted(set((b or "").split())))
            return difflib.SequenceMatcher(None, ta, tb).ratio() * 100.0

    fuzz = _FallbackFuzz()
from sqlalchemy.orm import Session
from models import Part, Supplier, BuyerPreference

KNOWN_BRANDS = [
    # Industrial Machinery / Bearings / Belts
    "skf", "fag", "nbc", "ntn", "timken", "nsk", "fenner", "gates", "optibelt",
    "bando", "pix", "renold", "diamond",
    # Electrical & Automation
    "omron", "sick", "pepperl", "schneider", "siemens", "abb", "l&t", "eaton",
    "honeywell", "telemecanique", "mitsubishi", "delta", "havells", "legrand",
    # Pneumatics & Hydraulics
    "festo", "smc", "janatics", "parker", "rexroth", "danfoss", "norgren",
    "camozzi", "gates", "aeroquip", "polyhose",
    # Fleet / Commercial Vehicle & Generator
    "bosch", "mahle", "fleetguard", "donaldson", "cummins", "kirloskar",
    "delphi", "denso", "exide", "amaron", "luK", "luk", "valeO", "valeo",
    "tata", "ashok leyland", "mico", "wix", "mann", "purolator"
]

SPEC_LABELS = {
    "2RS": "rubber-sealed (dust & moisture)",
    "ZZ": "metal-shielded (dry/dusty only, not wet)",
    "2Z": "metal-shielded (dry/dusty only, not wet)",
    "C3": "increased internal clearance (high temp/speed)",
    "C4": "extra-large internal clearance",
    "24VDC": "24V DC coil",
    "230VAC": "230V AC coil",
    "110VAC": "110V AC coil",
    "12V": "12V electrical",
    "24V": "24V electrical",
}

HARD_INCOMPATIBLE_PAIRS = [
    ({"24VDC"}, {"230VAC", "110VAC"}),
    ({"12V"}, {"24V", "24VDC", "230VAC"}),
]


def normalize_text(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def extract_spec_tag(text: str) -> str:
    up = (text or "").upper()
    if re.search(r"24\s*V\s*DC|24VDC", up):
        return "24VDC"
    if re.search(r"230\s*V\s*AC|230VAC|220\s*V\s*AC|M7$", up):
        return "230VAC"
    if re.search(r"110\s*V\s*AC|110VAC", up):
        return "110VAC"
    if re.search(r"\b12\s*V\b", up):
        return "12V"
    if re.search(r"2RS1?", up):
        return "2RS"
    if re.search(r"(-|\b)(ZZ|2Z)(\b|$)", up):
        return "ZZ"
    if re.search(r"(-|\b)C3(\b|$)", up):
        return "C3"
    if re.search(r"(-|\b)C4(\b|$)", up):
        return "C4"
    return ""


def extract_core(part_no: str) -> str:
    """Extract base number by stripping common bearing/industrial suffixes only at boundary."""
    s = (part_no or "").lower().strip()
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"(-?2rs1?|-?2rs|-?zz|-?2z|-?c3|-?c4|-nr|-rs)$", "", s)
    return normalize_text(s)


def detect_brand(text: str) -> Optional[str]:
    low = (text or "").lower()
    for b in sorted(KNOWN_BRANDS, key=len, reverse=True):
        bl = b.lower()
        if re.search(rf"(?<![a-z0-9]){re.escape(bl)}(?![a-z0-9])", low):
            return bl
    return None


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def assess_compatibility(
    query_brand: Optional[str],
    query_spec: str,
    part_brand: str,
    part_spec: str,
    match_type: str,
) -> Tuple[str, str]:
    """Return (fit_verdict, fit_reason) in plain language."""
    qb = (query_brand or "").lower().strip()
    pb = (part_brand or "").lower().strip()
    qs = (query_spec or "").upper().strip()
    ps = (part_spec or "").upper().strip()

    if qs and ps and qs != ps:
        for group_a, group_b in HARD_INCOMPATIBLE_PAIRS:
            if (qs in group_a and ps in group_b) or (qs in group_b and ps in group_a):
                return (
                    "Do Not Substitute",
                    f"Hard mismatch: requested {SPEC_LABELS.get(qs, qs)}, part is {SPEC_LABELS.get(ps, ps)}. Risk of equipment damage."
                )
        return (
            "Check Before Fit",
            f"Same base size, different spec: requested {qs} ({SPEC_LABELS.get(qs, qs)}), part is {ps} ({SPEC_LABELS.get(ps, ps)})."
        )

    if match_type == "Exact":
        return ("Drop-in Fit", f"Exact {part_brand} part number and spec match.")
    if match_type == "Same base + brand":
        return ("Drop-in Fit", f"Same base number and brand ({part_brand}). Confirm minor suffix if critical.")
    if match_type == "Equivalent":
        if qb and pb and qb != pb:
            return ("Drop-in Fit", f"Cross-brand equivalent: {part_brand} matches {qb.upper()} base size and spec.")
        return ("Drop-in Fit", f"Equivalent base number and spec ({part_brand}).")
    return ("Check Before Fit", "Fuzzy text match — confirm part number and dimensions before dispatch.")


def calculate_delivery(
    distance_km: float,
    weight_kg: float = 0.5,
    qty: int = 1,
    urgency: str = "Line is down",
    unit_price: Optional[float] = None,
) -> Dict:
    total_kg = max(0.1, float(weight_kg or 0.5) * max(1, int(qty or 1)))
    if total_kg <= 4.0:
        mode = "2-wheeler courier"
        base_fee, per_km, rider_dispatch = 40.0, 8.0, 5
    elif total_kg <= 25.0:
        mode = "3-wheeler / auto"
        base_fee, per_km, rider_dispatch = 90.0, 14.0, 8
    else:
        mode = "Mini-truck"
        base_fee, per_km, rider_dispatch = 250.0, 22.0, 14

    fee = round(base_fee + (distance_km * per_km), 0)
    pack_min = 5
    travel_min = max(4, int(round(distance_km * 3.0)))
    eta_min = pack_min + rider_dispatch + travel_min
    breakdown = f"Pack {pack_min}m + Dispatch {rider_dispatch}m + Travel {travel_min}m ({distance_km} km)"

    recommend_batched = False
    if urgency == "This week" and unit_price and (fee > unit_price * max(1, qty) * 0.25):
        recommend_batched = True

    return {
        "delivery_mode": mode,
        "delivery_fee": fee,
        "eta_min": eta_min,
        "eta_breakdown": breakdown,
        "total_weight_kg": round(total_kg, 2),
        "recommend_batched": recommend_batched,
    }


def extract_query_part_tokens(query: str) -> List[str]:
    tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9\-/]*", query or "")
    return [t for t in tokens if len(normalize_text(t)) >= 3]


def match_parts(
    db: Session,
    query: str,
    buyer_lat: float,
    buyer_lon: float,
    limit: int = 8,
    buyer_phone: Optional[str] = None,
    urgency: str = "Line is down",
    qty: int = 1,
    include_incompatible: bool = False,
):
    tokens = extract_query_part_tokens(query)
    norm_tokens = {normalize_text(t) for t in tokens}
    q_cores = {extract_core(t) for t in tokens if len(extract_core(t)) >= 3}
    q_brand = detect_brand(query)
    q_spec = extract_spec_tag(query)

    # Load learned buyer preferences keyed by core
    prefs_by_core: Dict[str, BuyerPreference] = {}
    if buyer_phone:
        for pref in db.query(BuyerPreference).filter(BuyerPreference.buyer_phone == buyer_phone).all():
            prefs_by_core[pref.core] = pref

    rows = (
        db.query(Part, Supplier)
        .join(Supplier, Part.supplier_id == Supplier.id)
        .filter(Part.qty > 0)
        .all()
    )

    best_per_supplier = {}
    excluded_by_memory = []

    for part, sup in rows:
        p_norm = normalize_text(part.part_no)
        p_core = part.core or extract_core(part.part_no)
        p_brand = (part.brand or "").lower()
        p_spec = part.spec_tag or extract_spec_tag(f"{part.part_no} {part.name}")

        score = 0.0
        match_type = None

        # Exact token match (avoids substring bug like "b52" inside "ab520")
        exact_token_hit = bool(p_norm and p_norm in norm_tokens)
        if not exact_token_hit and p_norm and len(p_norm) >= 5:
            # Handle queries like "6205 2RS" where normalized query equals part_no without brand
            q_no_brand = normalize_text(re.sub(rf"\b{re.escape(q_brand)}\b", "", query, flags=re.I)) if q_brand else normalize_text(query)
            if p_norm == q_no_brand:
                exact_token_hit = True

        same_brand = bool(q_brand and p_brand and (q_brand == p_brand or q_brand in p_brand or p_brand in q_brand))

        if exact_token_hit and (not q_brand or same_brand):
            score = 100.0
            match_type = "Exact"
        elif exact_token_hit and q_brand and not same_brand:
            # Same exact part number, DIFFERENT brand -> Equivalent (fixes v1 bug!)
            score = 85.0
            match_type = "Equivalent"
        elif p_core and p_core in q_cores:
            if same_brand:
                score = 95.0
                match_type = "Same base + brand"
            else:
                score = 85.0
                match_type = "Equivalent"
        else:
            candidate = f"{part.name} {part.brand} {part.part_no} {part.category}"
            fz = fuzz.token_set_ratio((query or "").lower(), candidate.lower())
            if fz >= 72:
                score = round(fz * 0.8, 2)
                match_type = "Fuzzy"

        if not match_type:
            continue

        # Check learned buyer preferences (memory)
        pref = prefs_by_core.get(p_core)
        memory_note = ""
        if pref:
            blocked_sups = pref.blocked_suppliers or []
            blocked_brands = [b.lower() for b in (pref.blocked_brands or [])]
            allowed_brands = [b.lower() for b in (pref.allowed_brands or [])]
            if sup.id in blocked_sups:
                excluded_by_memory.append({"supplier": sup.name, "part_no": part.part_no, "reason": "Blocked supplier (learned)"})
                continue
            if p_brand in blocked_brands:
                excluded_by_memory.append({"supplier": sup.name, "part_no": part.part_no, "reason": f"Brand {part.brand} blocked (learned)"})
                continue
            if allowed_brands and p_brand not in allowed_brands:
                excluded_by_memory.append({"supplier": sup.name, "part_no": part.part_no, "reason": f"Only {', '.join(b.upper() for b in allowed_brands)} allowed (learned)"})
                continue
            if pref.max_unit_price and part.price and part.price > pref.max_unit_price:
                memory_note = f"Above your learned cap ₹{int(pref.max_unit_price)}"

        fit_verdict, fit_reason = assess_compatibility(q_brand, q_spec, part.brand, p_spec, match_type)
        if fit_verdict == "Do Not Substitute" and not include_incompatible:
            excluded_by_memory.append({"supplier": sup.name, "part_no": part.part_no, "reason": fit_reason})
            continue

        dist = round(haversine_km(buyer_lat, buyer_lon, sup.lat, sup.lon), 1)
        proximity = max(0.0, 1.0 - min(dist, 40.0) / 40.0) * 100.0
        rel_pct = max(0.0, min(sup.reliability, 1.0)) * 100.0
        # Small penalty if price exceeds learned cap so compliant options rank higher
        pref_penalty = 12.0 if memory_note else 0.0
        rank_score = round(max(0.0, 0.6 * score + 0.25 * proximity + 0.15 * rel_pct - pref_penalty), 2)

        delivery = calculate_delivery(dist, part.weight_kg, qty, urgency, part.price)

        item = {
            "part_id": part.id,
            "supplier_id": sup.id,
            "supplier_name": sup.name,
            "supplier_phone": sup.phone,
            "area": sup.area,
            "category": part.category,
            "part_name": part.name,
            "part_no": part.part_no,
            "brand": part.brand,
            "core": p_core,
            "spec_tag": p_spec,
            "weight_kg": part.weight_kg,
            "qty": part.qty,
            "price": part.price,
            "match_type": match_type,
            "match_score": score,
            "fit_verdict": fit_verdict,
            "fit_reason": fit_reason,
            "memory_note": memory_note,
            "distance_km": dist,
            "reliability": round(sup.reliability, 2),
            "rank": rank_score,
            **delivery,
        }

        existing = best_per_supplier.get(sup.id)
        if not existing or item["rank"] > existing["rank"]:
            best_per_supplier[sup.id] = item

    ranked = sorted(best_per_supplier.values(), key=lambda x: x["rank"], reverse=True)
    return ranked[:limit]
