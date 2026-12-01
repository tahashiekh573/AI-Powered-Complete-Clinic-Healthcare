"""Taha AI Assistant endpoints: chat, conversation history and status."""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.deps import CurrentUser, require
from app.core.ratelimit import rate_limit
from app.models import AIConversation, AIMessage
from app.services.ai_assistant import run_chat
from app.services.tts import synthesize, tts_available
from app.services.ai_knowledge import page_context
from app.services.audit import audit
from app.services.clinic import clinic_settings

router = APIRouter(prefix="/ai", tags=["AI Assistant"])


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: int | None = None
    page: str | None = Field(default=None, max_length=200)
    last_error: str | None = Field(default=None, max_length=500)


class SpeakIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class ActionResultIn(BaseModel):
    action_id: str = Field(max_length=100)
    summary: str = Field(max_length=500)
    success: bool
    detail: str = Field(default="", max_length=500)


def msg_out(m: AIMessage) -> dict:
    return {"id": m.id, "role": m.role, "content": m.content, "payload": m.payload or {}, "created_at": m.created_at}


def _conv(db: Session, cu: CurrentUser, conv_id: int) -> AIConversation:
    c = db.get(AIConversation, conv_id)
    if not c or c.user_id != cu.id or c.clinic_id != cu.clinic_id:
        raise HTTPException(404, "Conversation not found.")
    return c


@router.get("/status")
def status(page: str | None = None, cu: CurrentUser = Depends(require("ai.use"))):
    _, suggestions = page_context(page)
    enabled = clinic_settings(cu.clinic)["ai"].get("enabled", True)
    return {"configured": settings.ai_configured, "enabled": enabled, "model": settings.ai_model if settings.ai_configured else None, "provider": settings.ai_provider_label,
            "suggestions": suggestions, "natural_voice": tts_available(),
            "setup_message": None if settings.ai_configured else
            f"Taha AI Assistant needs a {settings.ai_provider_label} API key. Ask your administrator to set {settings.ai_key_var} in backend/.env and restart the API."}


@router.get("/conversations")
def conversations(cu: CurrentUser = Depends(require("ai.use")), db: Session = Depends(get_db)):
    rows = db.execute(select(AIConversation).where(AIConversation.user_id == cu.id, AIConversation.clinic_id == cu.clinic_id)
                      .order_by(AIConversation.updated_at.desc()).limit(50)).scalars()
    return [{"id": c.id, "title": c.title, "updated_at": c.updated_at, "created_at": c.created_at} for c in rows]


@router.get("/conversations/{conv_id}")
def conversation(conv_id: int, cu: CurrentUser = Depends(require("ai.use")), db: Session = Depends(get_db)):
    c = _conv(db, cu, conv_id)
    return {"id": c.id, "title": c.title, "messages": [msg_out(m) for m in c.messages]}


@router.delete("/conversations/{conv_id}")
def delete_conversation(conv_id: int, cu: CurrentUser = Depends(require("ai.use")), db: Session = Depends(get_db)):
    db.delete(_conv(db, cu, conv_id))
    db.commit()
    return {"message": "Conversation deleted."}


@router.delete("/conversations")
def clear_conversations(cu: CurrentUser = Depends(require("ai.use")), db: Session = Depends(get_db)):
    for c in db.execute(select(AIConversation).where(AIConversation.user_id == cu.id, AIConversation.clinic_id == cu.clinic_id)).scalars():
        db.delete(c)
    db.commit()
    return {"message": "All conversations cleared."}


@router.post("/chat", dependencies=[Depends(rate_limit("ai", 20, 60))])
def chat(data: ChatIn, cu: CurrentUser = Depends(require("ai.use")), db: Session = Depends(get_db)):
    conv = _conv(db, cu, data.conversation_id) if data.conversation_id else None
    history: list[dict] = []
    if conv:
        history = [{"role": m.role, "content": m.content} for m in conv.messages if m.role in ("user", "assistant")]
    # Calls OpenAI; raises a clear HTTP error (e.g. 503 not configured) without saving anything on failure.
    result = run_chat(db, cu, history, data.message.strip(), data.page, data.last_error)
    if not conv:
        conv = AIConversation(clinic_id=cu.clinic_id, user_id=cu.id, title=data.message.strip()[:80])
        db.add(conv)
        db.flush()
    db.add(AIMessage(conversation_id=conv.id, role="user", content=data.message.strip(), payload={"page": data.page}))
    reply = AIMessage(conversation_id=conv.id, role="assistant", content=result["content"],
                      payload={"cards": result["cards"], "actions": result["actions"], "links": result["links"], "tools_used": result["tools_used"]})
    db.add(reply)
    conv.title = conv.title or data.message[:80]
    from app.models.base import utcnow
    conv.updated_at = utcnow()
    if result["tools_used"]:
        audit(db, cu, "ai.tools_used", "ai_conversation", conv.id, {"tools": result["tools_used"]})
    db.commit()
    db.refresh(reply)
    return {"conversation_id": conv.id, "message": msg_out(reply)}


@router.post("/conversations/{conv_id}/action-result")
def action_result(conv_id: int, data: ActionResultIn, cu: CurrentUser = Depends(require("ai.use")), db: Session = Depends(get_db)):
    """Record the outcome of a user-confirmed action (executed through the normal API) in the chat history."""
    c = _conv(db, cu, conv_id)
    text = (f"✅ Done — {data.summary}." if data.success else f"❌ The action could not be completed: {data.detail or 'unknown error'}")
    m = AIMessage(conversation_id=c.id, role="assistant", content=text,
                  payload={"action_result": {"action_id": data.action_id, "success": data.success}})
    db.add(m)
    db.commit()
    db.refresh(m)
    return msg_out(m)


@router.post("/speak", dependencies=[Depends(rate_limit("tts", 40, 60))])
def speak(data: SpeakIn, _: CurrentUser = Depends(require("ai.use"))):
    """Natural voice (WAV) for Taha Bot's replies. The client falls back to the browser voice on any error."""
    return Response(synthesize(data.text), media_type="audio/wav", headers={"Cache-Control": "private, max-age=600"})
