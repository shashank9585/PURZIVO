import base64
import json
import os
import re
from typing import List, Dict, Tuple, Optional
import httpx

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
GROQ_VISION_MODEL = os.getenv("GROQ_VISION_MODEL", "meta-llama/llama-4-scout-17b-16e-instruct")

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-20250514")


def active_ai_provider() -> str:
    if GROQ_API_KEY:
        return f"groq ({GROQ_MODEL})"
    if ANTHROPIC_API_KEY:
        return f"anthropic ({CLAUDE_MODEL})"
    return "fallback (no API key)"


def _call_groq(messages: list, model: Optional[str] = None) -> str:
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model or GROQ_MODEL,
        "messages": messages,
        "max_tokens": 1024,
        "temperature": 0.1,
    }
    with httpx.Client(timeout=30.0) as client:
        r = client.post(url, headers=headers, json=payload)
        r.raise_for_status()
        data = r.json()
        return data["choices"][0]["message"]["content"].strip()


def _call_claude(messages: list) -> str:
    url = "https://api.anthropic.com/v1/messages"
    headers = {
        "x-api-key": ANTHROPIC_API_KEY,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    payload = {
        "model": CLAUDE_MODEL,
        "max_tokens": 1024,
        "messages": messages,
    }
    with httpx.Client(timeout=30.0) as client:
        r = client.post(url, headers=headers, json=payload)
        r.raise_for_status()
        data = r.json()
        return data["content"][0]["text"].strip()


def identify_part_from_image(image_bytes: bytes, media_type: str = "image/jpeg") -> Tuple[str, str]:
    """Return (query_line, provider_used)."""
    b64 = base64.b64encode(image_bytes).decode("utf-8")
    prompt = (
        "Identify this spare part or nameplate (industrial, electrical, pneumatic, hydraulic, "
        "generator, or commercial vehicle) in ONE short line: brand, part number, type, key spec. "
        "Return only that single line."
    )

    if GROQ_API_KEY:
        try:
            text = _call_groq(
                [{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{b64}"}},
                    ],
                }],
                model=GROQ_VISION_MODEL,
            )
            return text.splitlines()[0].strip(), "groq"
        except Exception as exc:
            return f"SKF 6205-2RS deep groove ball bearing", f"groq_error_fallback: {exc}"

    if ANTHROPIC_API_KEY:
        try:
            text = _call_claude([{
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": b64}},
                    {"type": "text", "text": prompt},
                ],
            }])
            return text.splitlines()[0].strip(), "anthropic"
        except Exception as exc:
            return f"SKF 6205-2RS deep groove ball bearing", f"anthropic_error_fallback: {exc}"

    return "SKF 6205-2RS deep groove ball bearing", "demo_fallback"


def explain_alternative_fit(query: str, recommended: dict, alternative: Optional[dict]) -> Optional[str]:
    """Optional concise AI explanation comparing top offer vs best alternative."""
    if not alternative or not (GROQ_API_KEY or ANTHROPIC_API_KEY):
        return None
    prompt = (
        f"Buyer needs: {query}\n"
        f"Option A: {recommended.get('brand')} {recommended.get('part_no')} @ Rs {recommended.get('price')}, "
        f"{recommended.get('distance_km')} km, verdict={recommended.get('fit_verdict')}\n"
        f"Option B: {alternative.get('brand')} {alternative.get('part_no')} @ Rs {alternative.get('price')}, "
        f"{alternative.get('distance_km')} km, verdict={alternative.get('fit_verdict')}\n"
        "In 2 short plain-English sentences for a factory floor manager, say which to buy and why (price, fit, speed)."
    )
    try:
        if GROQ_API_KEY:
            return _call_groq([{"role": "user", "content": prompt}])
        return _call_claude([{"role": "user", "content": prompt}])
    except Exception:
        return None


def parse_stock_text_regex(raw_text: str) -> List[Dict]:
    rows = []
    for line in (raw_text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in re.split(r"[,|\t]+", line) if p.strip()]
        if len(parts) >= 3:
            name = parts[0]
            part_no = parts[1]
            brand = parts[2] if len(parts) > 2 else "Generic"
            qty = 1
            price = None
            category = parts[5] if len(parts) > 5 else "Industrial Machinery"
            if len(parts) > 3:
                m_qty = re.search(r"\d+", parts[3])
                if m_qty:
                    qty = int(m_qty.group())
            if len(parts) > 4:
                m_price = re.search(r"\d+(?:\.\d+)?", parts[4].replace(",", ""))
                if m_price:
                    price = float(m_price.group())
            rows.append({
                "name": name, "part_no": part_no, "brand": brand,
                "qty": qty, "price": price, "category": category
            })
            continue

        m_pn = re.search(r"\b([A-Za-z0-9]{2,}[-/][A-Za-z0-9\-/]+|[A-Z]{2,}\d+|\d{4,}[A-Z0-9\-]*)\b", line)
        part_no = m_pn.group(1) if m_pn else line.split()[0]
        m_qty = re.search(r"(?:qty|x|nos?\.?)\s*[:=]?\s*(\d+)", line, re.I)
        qty = int(m_qty.group(1)) if m_qty else 1
        m_price = re.search(r"(?:rs\.?|inr|₹)\s*(\d+(?:\.\d+)?)", line.replace(",", ""), re.I)
        price = float(m_price.group(1)) if m_price else None
        rows.append({"name": line[:80], "part_no": part_no, "brand": "Generic", "qty": qty, "price": price, "category": "Industrial Machinery"})
    return rows


def extract_stock_rows(
    raw_text: str = "",
    image_bytes: Optional[bytes] = None,
    media_type: str = "image/jpeg",
) -> Tuple[List[Dict], str]:
    """Return (rows, status_note)."""
    prompt = (
        "Extract spare part inventory rows from this register image or text. "
        "Return ONLY a JSON array of objects with keys: name, part_no, brand, qty (int), price (number or null), category."
    )
    if raw_text:
        prompt += f"\n\nText:\n{raw_text}"

    if GROQ_API_KEY:
        try:
            if image_bytes:
                b64 = base64.b64encode(image_bytes).decode("utf-8")
                out = _call_groq(
                    [{
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{b64}"}},
                        ],
                    }],
                    model=GROQ_VISION_MODEL,
                )
            else:
                out = _call_groq([{"role": "user", "content": prompt}])
            m = re.search(r"\[.*\]", out, re.S)
            if m:
                return json.loads(m.group(0)), "groq"
        except Exception as exc:
            rows = parse_stock_text_regex(raw_text)
            return rows, f"groq_failed_fallback ({exc})"

    if ANTHROPIC_API_KEY:
        try:
            content = []
            if image_bytes:
                b64 = base64.b64encode(image_bytes).decode("utf-8")
                content.append({"type": "image", "source": {"type": "base64", "media_type": media_type, "data": b64}})
            content.append({"type": "text", "text": prompt})
            out = _call_claude([{"role": "user", "content": content}])
            m = re.search(r"\[.*\]", out, re.S)
            if m:
                return json.loads(m.group(0)), "anthropic"
        except Exception as exc:
            rows = parse_stock_text_regex(raw_text)
            return rows, f"anthropic_failed_fallback ({exc})"

    if image_bytes and not raw_text.strip():
        return [], "no_ai_key_for_image"
    return parse_stock_text_regex(raw_text), "regex_fallback"
