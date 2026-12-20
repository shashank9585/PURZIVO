import random
from sqlalchemy.orm import Session
from models import Supplier, Part, PriceObservation, InternalInventory
from matching import extract_core, extract_spec_tag

NAGPUR_SUPPLIERS = [
    ("Vidarbha Bearing House", "+919822010001", "Hingna MIDC", 21.1060, 78.9950, 0.92),
    ("Hingna Industrial Spares", "+919822010002", "Hingna MIDC", 21.1125, 79.0020, 0.87),
    ("Butibori Pneumatics & Seals", "+919822010003", "Butibori", 20.9350, 79.0030, 0.85),
    ("Central India Automation", "+919822010004", "Butibori", 20.9410, 79.0110, 0.90),
    ("Kalmeshwar Mill Stores", "+919822010005", "Kalmeshwar", 21.2360, 78.9180, 0.78),
    ("MIHAN Tech Supplies", "+919822010006", "MIHAN", 21.0570, 79.0510, 0.94),
    ("Orange City Bearings", "+919822010007", "Sitabuldi", 21.1430, 79.0830, 0.89),
    ("Nagpur Belt & Hose Co", "+919822010008", "Sitabuldi", 21.1480, 79.0860, 0.81),
    ("Wadi Engineering Traders", "+919822010009", "Wadi", 21.1500, 79.0010, 0.84),
    ("Dharampeth Electricals", "+919822010010", "Dharampeth", 21.1420, 79.0610, 0.88),
    ("Shree Sai Fleet & DG Spares", "+919822010011", "Hingna MIDC", 21.1010, 78.9880, 0.86),
    ("Mahalaxmi Valve & Fitting", "+919822010012", "Wadi", 21.1540, 79.0120, 0.86),
]

# Tuple: (category, name, part_no, brands, base_price, weight_kg, spec_tag)
CATALOG = [
    # --- Category 1: Industrial Machinery (10 parts) ---
    ("Industrial Machinery", "Deep Groove Ball Bearing 6205", "6205-2RS", ["SKF", "FAG", "NBC", "NTN"], 380, 0.13, "2RS"),
    ("Industrial Machinery", "Deep Groove Ball Bearing 6205 Shielded", "6205-ZZ", ["SKF", "NBC", "NSK"], 355, 0.13, "ZZ"),
    ("Industrial Machinery", "Deep Groove Ball Bearing 6204", "6204-2RS", ["SKF", "FAG", "NBC"], 310, 0.11, "2RS"),
    ("Industrial Machinery", "Deep Groove Ball Bearing 6206", "6206-ZZ", ["SKF", "NSK", "NBC"], 460, 0.20, "ZZ"),
    ("Industrial Machinery", "Deep Groove Ball Bearing 6305", "6305-2RS", ["SKF", "FAG", "NTN"], 590, 0.23, "2RS"),
    ("Industrial Machinery", "Deep Groove Ball Bearing 6306", "6306-2RS", ["SKF", "Timken", "NBC"], 740, 0.35, "2RS"),
    ("Industrial Machinery", "Spherical Roller Bearing 22210", "22210-E", ["SKF", "FAG", "NTN"], 3200, 0.90, "C3"),
    ("Industrial Machinery", "Tapered Roller Bearing 30205", "30205", ["Timken", "SKF", "NBC"], 680, 0.16, ""),
    ("Industrial Machinery", "V-Belt B-52", "B-52", ["Fenner", "Gates", "Optibelt"], 240, 0.28, ""),
    ("Industrial Machinery", "Timing Belt HTD-5M-450", "HTD-5M-450", ["Gates", "Optibelt", "Bando"], 620, 0.18, ""),

    # --- Category 2: Electrical & Automation (9 parts) ---
    ("Electrical & Automation", "Inductive Proximity Sensor M12", "E2E-X5ME1", ["Omron", "Sick", "Pepperl"], 1450, 0.12, "24VDC"),
    ("Electrical & Automation", "Inductive Proximity Sensor M18", "IME18-08BPS", ["Sick", "Omron"], 1680, 0.15, "24VDC"),
    ("Electrical & Automation", "Photoelectric Sensor", "E3Z-T61", ["Omron", "Sick"], 2350, 0.14, "24VDC"),
    ("Electrical & Automation", "Power Contactor 18A 230VAC Coil", "LC1D18M7", ["Schneider", "Siemens", "ABB"], 1320, 0.33, "230VAC"),
    ("Electrical & Automation", "Power Contactor 18A 24VDC Coil", "LC1D18BD", ["Schneider", "Siemens"], 1690, 0.35, "24VDC"),
    ("Electrical & Automation", "Power Contactor 32A 230VAC Coil", "LC1D32M7", ["Schneider", "Siemens", "L&T"], 2150, 0.58, "230VAC"),
    ("Electrical & Automation", "Thermal Overload Relay 12-18A", "LRD21", ["Schneider", "ABB", "L&T"], 1180, 0.14, ""),
    ("Electrical & Automation", "Roller Lever Limit Switch", "XCKN2118P20", ["Telemecanique", "Honeywell", "Omron"], 760, 0.19, ""),
    ("Electrical & Automation", "DIN Rail SMPS 24V 5A", "S8VK-G12024", ["Omron", "Delta", "Siemens"], 2450, 0.52, "24VDC"),

    # --- Category 3: Pneumatics & Hydraulics (8 parts) ---
    ("Pneumatics & Hydraulics", "5/2 Solenoid Valve 1/4\"", "DS215SR61", ["Janatics", "Festo", "SMC"], 1650, 0.32, "24VDC"),
    ("Pneumatics & Hydraulics", "5/2 Solenoid Valve 1/2\"", "VUVG-L14", ["Festo", "SMC"], 2850, 0.45, "24VDC"),
    ("Pneumatics & Hydraulics", "2/2 Solenoid Valve 24V DC", "SY5120-5DZ", ["SMC", "Janatics"], 1950, 0.25, "24VDC"),
    ("Pneumatics & Hydraulics", "Pneumatic Cylinder 50x100", "A12050100", ["Janatics", "Festo"], 3100, 1.85, ""),
    ("Pneumatics & Hydraulics", "Compact Cylinder 32x50", "ADVU-32-50", ["Festo", "SMC"], 2650, 0.85, ""),
    ("Pneumatics & Hydraulics", "Hydraulic Hose SAE 100R2 1/2\"", "R2AT-08", ["Parker", "Eaton", "Gates"], 890, 1.10, ""),
    ("Pneumatics & Hydraulics", "Pneumatic PU Tube 8mm (10m)", "PUN-8X1.25", ["Festo", "SMC", "Janatics"], 650, 0.45, ""),
    ("Pneumatics & Hydraulics", "FRL Filter Regulator Lubricator 1/4\"", "F13041", ["Janatics", "Norgren", "Festo"], 2100, 1.25, ""),

    # --- Category 4: Fleet & Generator (7 parts) ---
    ("Fleet & Generator", "Lube Oil Filter Spin-On", "LF3000", ["Fleetguard", "Donaldson", "Mahle"], 1150, 1.20, ""),
    ("Fleet & Generator", "Diesel Fuel Filter Element", "FF5052", ["Fleetguard", "Bosch", "Mann"], 620, 0.42, ""),
    ("Fleet & Generator", "Heavy Duty Air Filter", "AF25557", ["Fleetguard", "Donaldson", "Purolator"], 1680, 1.90, ""),
    ("Fleet & Generator", "Alternator V-Belt 8PK1250", "8PK1250", ["Gates", "Fenner", "Bosch"], 780, 0.26, ""),
    ("Fleet & Generator", "Commercial Starter Relay 24V", "0332209203", ["Bosch", "Denso", "Delphi"], 540, 0.15, "24VDC"),
    ("Fleet & Generator", "Radiator Upper Hose Silicone", "RH-2410", ["Gates", "Polyhose", "Tata"], 950, 0.65, ""),
    ("Fleet & Generator", "DG Set Coolant Pump Seal", "CPS-412", ["Cummins", "Kirloskar", "SKF"], 1850, 0.38, ""),
]

# Pre-seeded internal store items so proactive Auto-Alerts work immediately
INTERNAL_SEED = [
    ("Ramesh (MIDC Plant 2)", "+919800011111", "Line 2 Extruder", "Industrial Machinery", "Deep Groove Ball Bearing 6205", "6205-2RS", "SKF", 1, 3, 2, 15000.0),
    ("Ramesh (MIDC Plant 2)", "+919800011111", "Packaging Conveyor", "Electrical & Automation", "Power Contactor 18A 230VAC Coil", "LC1D18M7", "Schneider", 0, 2, 2, 12000.0),
    ("Ramesh (MIDC Plant 2)", "+919800011111", "Backup DG Set 250kVA", "Fleet & Generator", "Lube Oil Filter Spin-On", "LF3000", "Fleetguard", 1, 2, 2, 8500.0),
    ("Ramesh (MIDC Plant 2)", "+919800011111", "CNC Press 3", "Pneumatics & Hydraulics", "5/2 Solenoid Valve 1/4\"", "DS215SR61", "Janatics", 4, 2, 1, 18000.0),
    ("Ramesh (MIDC Plant 2)", "+919800011111", "Line 1 Main Motor", "Industrial Machinery", "V-Belt B-52", "B-52", "Fenner", 6, 3, 3, 10000.0),
]


def seed_db(db: Session):
    if db.query(Supplier).count() > 0:
        return

    rng = random.Random(42)
    suppliers = []
    for name, phone, area, lat, lon, rel in NAGPUR_SUPPLIERS:
        s = Supplier(name=name, phone=phone, area=area, lat=lat, lon=lon, reliability=rel)
        db.add(s)
        suppliers.append(s)
    db.flush()

    count = 0
    for category, pname, pno, brands, base_price, weight_kg, spec_tag in CATALOG:
        core = extract_core(pno)
        spec = spec_tag or extract_spec_tag(f"{pno} {pname}")
        chosen = rng.sample(suppliers, k=min(len(suppliers), rng.randint(6, 9)))
        for sup in chosen:
            brand = rng.choice(brands)
            # Slight realistic brand multiplier (premium brands slightly higher)
            premium = 1.12 if brand in ("SKF", "Festo", "Omron", "Schneider", "Bosch", "Fleetguard") else 0.94
            price = round(base_price * premium * rng.uniform(0.90, 1.32), 0)
            qty = rng.randint(2, 24)
            part = Part(
                supplier_id=sup.id,
                category=category,
                name=f"{pname} ({brand})",
                part_no=pno,
                brand=brand,
                core=core,
                spec_tag=spec,
                weight_kg=weight_kg,
                qty=qty,
                price=price,
            )
            db.add(part)
            db.add(PriceObservation(core=core, brand=brand, supplier_id=sup.id, price=price, condition="new"))
            count += 1

    for bname, bphone, machine, cat, pname, pno, brand, qoh, rp, rq, cph in INTERNAL_SEED:
        db.add(InternalInventory(
            buyer_name=bname,
            buyer_phone=bphone,
            machine=machine,
            category=cat,
            part_name=pname,
            part_no=pno,
            core=extract_core(pno),
            brand=brand,
            qty_on_hand=qoh,
            reorder_point=rp,
            reorder_qty=rq,
            cost_per_hr=cph,
        ))

    db.commit()
    print(f"Seeded {len(suppliers)} suppliers, {count} parts across 4 categories ({len(CATALOG)} canonical parts), and {len(INTERNAL_SEED)} internal store items.")
