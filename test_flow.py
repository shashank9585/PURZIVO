import os
os.environ["DATABASE_URL"] = "sqlite:///./test_purzivo_v2.db"
os.environ["DEMO_MODE"] = "1"
os.environ["DISABLE_BACKGROUND_WAVES"] = "1"

from fastapi.testclient import TestClient
from app import app
from models import Base, engine, SessionLocal, Part
from seed import seed_db


def setup_module():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        seed_db(db)
    finally:
        db.close()


def test_catalog_has_4_categories_and_30_plus_parts():
    client = TestClient(app)
    r = client.get("/api/catalog")
    assert r.status_code == 200
    d = r.json()
    assert len(d["categories"]) == 4
    assert d["total_canonical"] >= 30
    assert d["total_stock_rows"] >= 200


def test_brand_aware_and_spec_safe_matching():
    client = TestClient(app)
    # Query SKF 6205-2RS -> should NOT mark non-SKF as Exact!
    r = client.post("/api/requests", json={
        "buyer_name": "Plant Alpha",
        "buyer_phone": "+919900022222",
        "query": "SKF 6205-2RS",
        "urgency": "Line is down",
        "area": "Hingna MIDC",
    })
    assert r.status_code == 200
    matches = r.json()["matches"]
    assert len(matches) > 0
    for m in matches:
        if m["brand"].lower() != "skf":
            assert m["match_type"] != "Exact", f"Non-SKF {m['brand']} should not be Exact!"

    # Query 230VAC contactor -> must NOT recommend 24VDC LC1D18BD coil!
    r2 = client.post("/api/requests", json={
        "buyer_name": "Plant Alpha",
        "buyer_phone": "+919900022222",
        "query": "Schneider LC1D18M7 230VAC",
        "urgency": "Line is down",
    })
    assert r2.status_code == 200
    for m in r2.json()["matches"]:
        assert m["part_no"] != "LC1D18BD"


def test_full_wave_lock_taken_and_order_delivery_flow():
    client = TestClient(app)
    r = client.post("/api/requests", json={
        "buyer_name": "Test Plant",
        "buyer_phone": "+919900011111",
        "query": "SKF 6205-2RS",
        "urgency": "Line is down",
        "preferred_qty": 2,
    })
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "open"
    assert len(data["pings"]) == 3

    # First supplier replies YES -> soft-locks
    t1 = data["pings"][0]["token"]
    resp1 = client.post(f"/api/respond/{t1}", json={"answer": "yes", "quoted_price": 410})
    assert resp1.status_code == 200
    assert resp1.json()["status"] == "locked"

    # Second supplier replies YES -> gets "taken"
    t2 = data["pings"][1]["token"]
    resp2 = client.post(f"/api/respond/{t2}", json={"answer": "yes", "quoted_price": 400})
    assert resp2.status_code == 200
    assert resp2.json()["status"] == "taken"

    # Buyer approves with YES -> places PO, decrements stock
    part_id = data["matches"][0]["part_id"]
    db = SessionLocal()
    qty_before = db.query(Part).filter(Part.id == part_id).first().qty
    db.close()

    dec = client.post(f"/api/requests/{data['id']}/decide", json={
        "action": "yes",
        "part_id": part_id,
        "supplier_id": data["matches"][0]["supplier_id"],
    })
    assert dec.status_code == 200
    order = dec.json()["order"]
    assert order["po_number"].startswith("PZ-")
    assert order["delivery_fee"] > 0
    assert order["downtime_value_saved"] > 0

    db = SessionLocal()
    qty_after = db.query(Part).filter(Part.id == part_id).first().qty
    db.close()
    assert qty_after == qty_before - 2

    # Advance delivery status to delivered
    oid = order["id"]
    for expected in ["supplier_packed", "picked_up", "in_transit", "delivered"]:
        adv = client.post(f"/api/orders/{oid}/advance")
        assert adv.status_code == 200
        assert adv.json()["status"] == expected


def test_proactive_auto_alerts_and_no_learning_memory():
    client = TestClient(app)
    scan = client.post("/api/inventory/scan")
    assert scan.status_code == 200
    d = scan.json()
    assert d["alerts_created"] >= 2

    alert = d["alerts"][0]
    rej = client.post(f"/api/requests/{alert['id']}/decide", json={
        "action": "no",
        "reason_code": "too_expensive",
    })
    assert rej.status_code == 200
    assert rej.json()["status"] == "rejected"

    mem = client.get("/api/memory")
    assert mem.status_code == 200
    assert len(mem.json()) >= 1
    assert mem.json()[0]["max_unit_price"] is not None


def test_wanted_board_reopens_once_on_stock_ingest():
    client = TestClient(app)
    r_miss = client.post("/api/requests", json={
        "buyer_name": "Test Plant",
        "buyer_phone": "+919900011111",
        "query": "CUSTOM-VALVE-XYZ-9988",
        "urgency": "This week",
    })
    assert r_miss.status_code == 200
    assert r_miss.json()["status"] == "wanted"
    req_id = r_miss.json()["id"]

    sups = client.get("/api/suppliers").json()
    sid = sups[0]["id"]
    ing = client.post(
        f"/api/suppliers/{sid}/stock",
        data={"text": "Custom Valve, CUSTOM-VALVE-XYZ-9988, Festo, 4, 1500, Pneumatics & Hydraulics"},
    )
    assert ing.status_code == 200
    assert ing.json()["added_count"] == 1
    assert ing.json()["wanted_alerts"] == 1

    # Request is now reopened ("open") so subsequent uploads won't spam it again
    req_after = client.get(f"/api/requests/{req_id}").json()
    assert req_after["status"] == "open"
    assert len(req_after["pings"]) >= 1

    ing2 = client.post(
        f"/api/suppliers/{sid}/stock",
        data={"text": "Another Part, OTHER-PART-777, SKF, 2, 500, Industrial Machinery"},
    )
    assert ing2.status_code == 200
    assert ing2.json()["wanted_alerts"] == 0
