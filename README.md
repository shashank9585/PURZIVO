# Purzivo v2 — AI Spare Part Sourcing & Instant Dispatch

Proactive spare-part sourcing across **4 categories** (Industrial Machinery, Electrical & Automation, Pneumatics & Hydraulics, Fleet & Generator) with **34 canonical parts** across 12 Nagpur suppliers.

## What's New in v2
- **Proactive Auto-Alerts**: Scans internal store stock (`POST /api/inventory/scan`), pre-sources nearby suppliers over WhatsApp, and pushes a 1-tap YES/NO decision card before an employee even checks.
- **Learning Memory (`NO` → Reason)**: Captures rejection reasons (`too_expensive`, `brand_spec`, `wrong_qty`, `have_stock`, `not_urgent`, `trust_supplier`) and updates `buyer_preferences` so future alerts respect price caps, brand rules, and snoozes.
- **Smart Compatibility Check**: Separates brand from part number and flags **Drop-in Fit** vs. **Check Before Fit** vs. **Do Not Substitute** (e.g. blocks swapping `230VAC` for `24VDC` coils).
- **Instant PO & Delivery Economics**: Approving with **YES** creates a PO (`PZ-YYYY-XXXX`), decrements supplier stock, selects vehicle class (`2-wheeler`, `3-wheeler`, `mini-truck`), calculates distance-based fee + ETA breakdown, and tracks `po_sent → supplier_packed → picked_up → in_transit → delivered`.
- **Groq + Claude Vision Support**: Prefers `GROQ_API_KEY` (fast, OpenAI-compatible) if set, falls back to `ANTHROPIC_API_KEY`, then deterministic regex/demo fallback.

## Run Locally
```bash
pip install -r requirements.txt
uvicorn app:app --reload
```
Open `http://localhost:8000`.

## Environment Variables
| Variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | `sqlite:///./purzivo.db` | SQLite locally, Postgres on Render |
| `DEMO_MODE` | `1` | Keeps `/api/outbox` enabled and redirects to `DEMO_PHONE` |
| `PUBLIC_BASE_URL` | `http://localhost:8000` | Base URL for `/r/{token}` WhatsApp links |
| `WAVE_GAP_SECONDS` | `120` | Delay between Wave 1, Wave 2, and Ops escalation |
| `OPS_PHONE` | `+919999900000` | Ops desk escalation phone |
| `BASELINE_HOURS` | `48` | Baseline downtime assumption for ₹ saved |
| `GROQ_API_KEY` | `""` | Primary AI key (vision + register extraction) |
| `GROQ_MODEL` | `llama-3.3-70b-versatile` | Text extraction / comparison model |
| `GROQ_VISION_MODEL` | `meta-llama/llama-4-scout-17b-16e-instruct` | Photo identification & register OCR |
| `ANTHROPIC_API_KEY` | `""` | Optional secondary AI provider |
| `CLAUDE_MODEL` | `claude-sonnet-4-20250514` | Claude model if `ANTHROPIC_API_KEY` is set |
| `TWILIO_SID` / `TWILIO_TOKEN` / `TWILIO_FROM` | `""` | Optional Twilio WhatsApp delivery |
| `DEMO_PHONE` | `""` | Sends all demo WhatsApp messages to one phone |

## 3-Minute Demo Script
1. **Auto-Alerts tab**: Click **Scan & auto-source now**. Show Purzivo already found suppliers for low-stock items across Nagpur with **Drop-in Fit** alternatives and **Money value why** ROI.
2. **Teach the AI (`NO`)**: Reject one card with `Too expensive`. Switch to **Memory & impact** and show the new saved price cap.
3. **Find part + `YES` Order**: Go to **Find part**, pick `SKF 6205-2RS` (or upload a photo), see **Exact** vs **Equivalent** brands and price vs `(core, brand)` median. Click **YES — Place order**.
4. **Live Delivery**: Open **Orders & catalog**, step the PO through `supplier_packed → picked_up → delivered`, and filter all **4 categories / 34 parts**.
5. **Stock Ingestion**: Open **Supplier stock**, paste a row matching a `wanted` request, and watch it auto-reopen with Wave 1 pings.

## Run Tests
```bash
pytest -q
```
