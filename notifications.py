import os
import httpx
from sqlalchemy.orm import Session
from models import Outbox

TWILIO_SID = os.getenv("TWILIO_SID", "")
TWILIO_TOKEN = os.getenv("TWILIO_TOKEN", "")
TWILIO_FROM = os.getenv("TWILIO_FROM", "")
DEMO_MODE = os.getenv("DEMO_MODE", "1") == "1"
DEMO_PHONE = os.getenv("DEMO_PHONE", "")


def send_whatsapp(db: Session, to_phone: str, body: str) -> dict:
    target = DEMO_PHONE if (DEMO_MODE and DEMO_PHONE) else to_phone
    # Always write to outbox so demo UI can inspect every message
    msg = Outbox(to=target, body=body)
    db.add(msg)
    db.commit()
    db.refresh(msg)

    if TWILIO_SID and TWILIO_TOKEN and TWILIO_FROM:
        to_addr = target if target.startswith("whatsapp:") else f"whatsapp:{target}"
        from_addr = TWILIO_FROM if TWILIO_FROM.startswith("whatsapp:") else f"whatsapp:{TWILIO_FROM}"
        url = f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_SID}/Messages.json"
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.post(
                    url,
                    data={"From": from_addr, "To": to_addr, "Body": body},
                    auth=(TWILIO_SID, TWILIO_TOKEN),
                )
                return {"sent": resp.status_code < 300, "status": resp.status_code, "outbox_id": msg.id}
        except Exception as exc:
            return {"sent": False, "error": str(exc), "outbox_id": msg.id}

    return {"sent": False, "demo": True, "outbox_id": msg.id}