"""AI assistant (Gemini) with conversation memory."""
from fastapi import APIRouter, HTTPException, Header
import logging
import base64
from typing import List, Optional
from datetime import timedelta
from farmhand import config as cfg
from farmhand import core
from farmhand.core import (now_utc, uid, rate_limit, daily_quota, get_current_user, strip_data_url)
from farmhand.models import ChatIn
from farmhand.currency import (CURRENCY_SYMBOLS, convert_amount)

router = APIRouter()

SYSTEM_PROMPT = (
    "You are Farm Hand AI — an expert agriculture assistant for smallholder and commercial farmers. "
    "You help with: crop planning, disease detection from photos, prevention & treatment tips, "
    "profit/investment analysis, market suggestions, product/input recommendations, and general "
    "farm-friend community advice. Be concise, actionable, and grounded. If a photo of a plant, leaf, "
    "produce, or soil is shared, identify likely issues (disease, pest, deficiency), confidence, "
    "prevention, and treatment. If farm data (revenue, investment, produce) is shared, analyze "
    "profitability and give clear next steps. Use short paragraphs and bullet lists."
)


def image_mime(b64: str) -> str:
    if b64.startswith('data:') and ';' in b64:
        return b64[5:b64.index(';')]
    head = base64.b64decode(strip_data_url(b64)[:16] + '==', validate=False)[:4]
    if head.startswith(b'\x89PNG'):
        return 'image/png'
    if head.startswith(b'RIFF'):
        return 'image/webp'
    return 'image/jpeg'

CHAT_HISTORY_TURNS = 20  # messages of earlier conversation sent back to the model

async def llm_reply(system: str, history: List[dict], text: str, image_b64: Optional[str]) -> str:
    """Send the conversation to Gemini and return the reply text.
    history: earlier messages [{role: 'user'|'assistant', content: str}], oldest first."""
    if cfg.GEMINI_API_KEY:
        from google import genai
        from google.genai import types
        global _genai_client
        if _genai_client is None:
            _genai_client = genai.Client(api_key=cfg.GEMINI_API_KEY)
        contents = [
            types.Content(role='model' if m['role'] == 'assistant' else 'user',
                          parts=[types.Part.from_text(text=m['content'])])
            for m in history
        ]
        parts = [types.Part.from_text(text=text)]
        if image_b64:
            parts.insert(0, types.Part.from_bytes(data=base64.b64decode(strip_data_url(image_b64)),
                                                  mime_type=image_mime(image_b64)))
        contents.append(types.Content(role='user', parts=parts))
        resp = await _genai_client.aio.models.generate_content(
            model=cfg.GEMINI_MODEL, contents=contents,
            config=types.GenerateContentConfig(system_instruction=system, max_output_tokens=2048),
        )
        return (resp.text or '').strip()
    if cfg.EMERGENT_LLM_KEY:
        # Legacy path: Emergent's LlmChat keeps history only in-process, so we replay it ourselves.
        from emergentintegrations.llm.chat import LlmChat, UserMessage, ImageContent
        chat = LlmChat(api_key=cfg.EMERGENT_LLM_KEY, session_id=uid('chat'), system_message=system
                       ).with_model("gemini", cfg.GEMINI_MODEL)
        transcript = "\n".join(f"{'Farmer' if m['role'] == 'user' else 'You'}: {m['content']}" for m in history)
        full = (f"Earlier in this conversation:\n{transcript}\n\n" if transcript else '') + text
        files = [ImageContent(image_base64=strip_data_url(image_b64))] if image_b64 else None
        msg = UserMessage(text=full, file_contents=files) if files else UserMessage(text=full)
        return str(await chat.send_message(msg))
    raise RuntimeError('No LLM key configured')

_genai_client = None

async def farm_context(user: dict) -> str:
    owner = user['user_id']
    farms = await core.db.farms.find({"owner_id": owner}, {"_id": 0}).to_list(20)
    produce = await core.db.produce.find({"owner_id": owner}, {"_id": 0}).to_list(50)
    recent_sales = await core.db.sales.find({"owner_id": owner, "voided": {"$ne": True}}, {"_id": 0}).sort("sold_at", -1).to_list(10)
    recent_invest = await core.db.investments.find({"owner_id": owner}, {"_id": 0}).sort("invested_at", -1).to_list(10)
    target = user.get('primary_currency', 'USD')
    sym = CURRENCY_SYMBOLS.get(target, target + ' ')
    rev = sum(convert_amount(s.get('total', 0), s.get('currency', 'USD'), target) for s in recent_sales)
    inv = sum(convert_amount(i.get('amount', 0), i.get('currency', 'USD'), target) for i in recent_invest)
    stock = ", ".join(f"{p.get('name','?')} {p.get('quantity',0):g} {p.get('unit','')}".strip() for p in produce[:20])
    return (
        f"[Farmer: {user.get('name','')}]"
        f"\nFarms ({len(farms)}): " + ", ".join(f"{f.get('name','?')} ({f.get('location') or 'location unknown'})" for f in farms) +
        f"\nProduce in stock ({len(produce)}): {stock or 'none'}" +
        f"\nRecent sales revenue (last 10 sales): {sym}{rev:.2f}" +
        f"\nRecent investments (last 10): {sym}{inv:.2f}"
    )

@router.post('/assistant/chat')
async def assistant_chat(body: ChatIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    if not (cfg.GEMINI_API_KEY or cfg.EMERGENT_LLM_KEY):
        raise HTTPException(503, 'The AI assistant is not configured yet.')

    # Rate limit: 10 messages / minute, 100 / day
    await rate_limit(f"chat:{user['user_id']}", max_calls=10, window_seconds=60)
    await daily_quota(user['user_id'], 'assistant_chat', 100)

    session_id = body.session_id or uid('chat')
    earlier = await core.db.chat_messages.find(
        {"session_id": session_id, "user_id": user['user_id']}, {"_id": 0, "role": 1, "content": 1}
    ).sort("created_at", -1).to_list(CHAT_HISTORY_TURNS)
    earlier.reverse()

    try:
        system = SYSTEM_PROMPT + "\n\nCurrent farm data for this farmer:\n" + await farm_context(user)
        reply_text = None
        last_err: Optional[Exception] = None
        for _attempt in range(2):  # single retry for transient LLM errors
            try:
                reply_text = await llm_reply(system, earlier, body.message, body.image_base64)
                if reply_text:
                    break
            except Exception as inner:
                last_err = inner
        if not reply_text:
            raise last_err or RuntimeError('Empty LLM reply')
    except Exception:
        logging.exception('assistant error')
        raise HTTPException(502, 'The AI assistant is unavailable right now. Please try again.')

    # Save both turns only after success, so a failed call leaves no dangling message.
    t = now_utc()
    await core.db.chat_messages.insert_many([
        {"session_id": session_id, "user_id": user['user_id'], "role": "user", "content": body.message,
         "has_image": bool(body.image_base64), "created_at": t},
        {"session_id": session_id, "user_id": user['user_id'], "role": "assistant", "content": reply_text,
         "has_image": False, "created_at": t + timedelta(milliseconds=1)},
    ])
    return {"session_id": session_id, "reply": reply_text}

@router.get('/assistant/history')
async def assistant_history(session_id: str, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    msgs = await core.db.chat_messages.find(
        {"session_id": session_id, "user_id": user['user_id']}, {"_id": 0}
    ).sort("created_at", 1).to_list(200)
    return msgs

@router.get('/assistant/sessions')
async def assistant_sessions(authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    pipeline = [
        {"$match": {"user_id": user['user_id']}},
        {"$sort": {"created_at": -1}},
        {"$group": {
            "_id": "$session_id",
            "last": {"$first": "$content"},
            "last_at": {"$first": "$created_at"},
        }},
        {"$sort": {"last_at": -1}},
        {"$limit": 30},
    ]
    out = []
    async for row in core.db.chat_messages.aggregate(pipeline):
        out.append({"session_id": row["_id"], "last": row.get("last", "")[:120], "last_at": row.get("last_at")})
    return out
