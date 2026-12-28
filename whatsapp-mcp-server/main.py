import os
from typing import List, Dict, Any, Optional
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from whatsapp import (
    search_contacts as whatsapp_search_contacts,
    list_messages as whatsapp_list_messages,
    list_chats as whatsapp_list_chats,
    get_chat as whatsapp_get_chat,
    get_direct_chat_by_contact as whatsapp_get_direct_chat_by_contact,
    get_contact_chats as whatsapp_get_contact_chats,
    get_last_interaction as whatsapp_get_last_interaction,
    get_message_context as whatsapp_get_message_context,
    send_message as whatsapp_send_message,
    send_file as whatsapp_send_file,
    send_audio_message as whatsapp_audio_voice_message,
    download_media as whatsapp_download_media
)
from service_client import (
    NOT_AVAILABLE,
    NOT_AVAILABLE_FILES,
    ServiceError,
    get_service_client,
)
from surreal_cache import get_transcript_cache
from transcribe import transcribe_audio_bytes
from scheduled_messages import (
    ScheduledMessageDispatcher,
    get_schedule_store,
    is_scheduler_enabled,
)

# Initialize FastMCP server (allow LAN/NetBird/cluster Host headers when bound to 0.0.0.0)
_transport_security = (
    TransportSecuritySettings(enable_dns_rebinding_protection=False)
    if os.environ.get("MCP_HOST", "127.0.0.1") == "0.0.0.0"
    else None
)
mcp = FastMCP("whatsapp", transport_security=_transport_security)

@mcp.tool()
def search_contacts(query: str) -> List[Dict[str, Any]]:
    """Search WhatsApp contacts by name or phone number.
    
    Args:
        query: Search term to match against contact names or phone numbers
    """
    svc = get_service_client()
    if svc:
        return svc.search_contacts(query)
    contacts = whatsapp_search_contacts(query)
    return contacts

@mcp.tool()
def list_messages(
    after: Optional[str] = None,
    before: Optional[str] = None,
    sender_phone_number: Optional[str] = None,
    chat_jid: Optional[str] = None,
    query: Optional[str] = None,
    limit: int = 20,
    page: int = 0,
    include_context: bool = True,
    context_before: int = 1,
    context_after: int = 1
) -> Any:
    """Get WhatsApp messages matching specified criteria with optional context.
    
    Args:
        after: Optional ISO-8601 formatted string to only return messages after this date
        before: Optional ISO-8601 formatted string to only return messages before this date
        sender_phone_number: Optional phone number to filter messages by sender
        chat_jid: Optional chat JID to filter messages by chat
        query: Optional search term to filter messages by content
        limit: Maximum number of messages to return (default 20)
        page: Page number for pagination (default 0)
        include_context: Whether to include messages before and after matches (default True)
        context_before: Number of messages to include before each match (default 1)
        context_after: Number of messages to include after each match (default 1)

    In service mode only chat_jid, before, query and limit are applied (without chat_jid, query
    searches all chats).
    """
    svc = get_service_client()
    if svc:
        return svc.list_messages(chat_jid=chat_jid, before=before, query=query, limit=limit)
    messages = whatsapp_list_messages(
        after=after,
        before=before,
        sender_phone_number=sender_phone_number,
        chat_jid=chat_jid,
        query=query,
        limit=limit,
        page=page,
        include_context=include_context,
        context_before=context_before,
        context_after=context_after
    )
    return messages

@mcp.tool()
def list_chats(
    query: Optional[str] = None,
    limit: int = 20,
    page: int = 0,
    include_last_message: bool = True,
    sort_by: str = "last_active"
) -> Any:
    """Get WhatsApp chats matching specified criteria.
    
    Args:
        query: Optional search term to filter chats by name or JID
        limit: Maximum number of chats to return (default 20)
        page: Page number for pagination (default 0)
        include_last_message: Whether to include the last message in each chat (default True)
        sort_by: Field to sort results by, either "last_active" or "name" (default "last_active")

    In service mode only query and limit are applied.
    """
    svc = get_service_client()
    if svc:
        return svc.list_chats(query=query, limit=limit)
    chats = whatsapp_list_chats(
        query=query,
        limit=limit,
        page=page,
        include_last_message=include_last_message,
        sort_by=sort_by
    )
    return chats

@mcp.tool()
def search_messages(query: str, limit: int = 20) -> Any:
    """Search message text across all WhatsApp chats (newest first).

    Args:
        query: Text to search for in message content
        limit: Maximum number of messages to return (default 20, max 100)
    """
    svc = get_service_client()
    if svc:
        return svc.search_messages(query, limit)
    return whatsapp_list_messages(query=query, limit=limit, include_context=False)

def _local_only() -> None:
    """Raise in service mode for tools that need the local database."""
    if get_service_client():
        raise ServiceError(NOT_AVAILABLE)

@mcp.tool()
def get_chat(chat_jid: str, include_last_message: bool = True) -> Dict[str, Any]:
    """Get WhatsApp chat metadata by JID.
    
    Args:
        chat_jid: The JID of the chat to retrieve
        include_last_message: Whether to include the last message (default True)
    """
    _local_only()
    chat = whatsapp_get_chat(chat_jid, include_last_message)
    return chat

@mcp.tool()
def get_direct_chat_by_contact(sender_phone_number: str) -> Dict[str, Any]:
    """Get WhatsApp chat metadata by sender phone number.
    
    Args:
        sender_phone_number: The phone number to search for
    """
    _local_only()
    chat = whatsapp_get_direct_chat_by_contact(sender_phone_number)
    return chat

@mcp.tool()
def get_contact_chats(jid: str, limit: int = 20, page: int = 0) -> List[Dict[str, Any]]:
    """Get all WhatsApp chats involving the contact.
    
    Args:
        jid: The contact's JID to search for
        limit: Maximum number of chats to return (default 20)
        page: Page number for pagination (default 0)
    """
    _local_only()
    chats = whatsapp_get_contact_chats(jid, limit, page)
    return chats

@mcp.tool()
def get_last_interaction(jid: str) -> str:
    """Get most recent WhatsApp message involving the contact.
    
    Args:
        jid: The JID of the contact to search for
    """
    _local_only()
    message = whatsapp_get_last_interaction(jid)
    return message

@mcp.tool()
def get_message_context(
    message_id: str,
    before: int = 5,
    after: int = 5
) -> Dict[str, Any]:
    """Get context around a specific WhatsApp message.
    
    Args:
        message_id: The ID of the message to get context for
        before: Number of messages to include before the target message (default 5)
        after: Number of messages to include after the target message (default 5)
    """
    _local_only()
    context = whatsapp_get_message_context(message_id, before, after)
    return context

@mcp.tool()
def send_message(
    recipient: str,
    message: str
) -> Dict[str, Any]:
    """Send a WhatsApp message to a person or group. For group chats use the JID.

    Args:
        recipient: The recipient - either a phone number with country code but no + or other symbols,
                 or a JID (e.g., "123456789@s.whatsapp.net" or a group JID like "123456789@g.us")
        message: The message text to send
    
    Returns:
        A dictionary containing success status and a status message
    """
    # Validate input
    if not recipient:
        return {
            "success": False,
            "message": "Recipient must be provided"
        }
    
    svc = get_service_client()
    if svc:
        success, status_message = svc.send_message(recipient, message)
        return {"success": success, "message": status_message}

    # Call the whatsapp_send_message function with the unified recipient parameter
    success, status_message = whatsapp_send_message(recipient, message)
    return {
        "success": success,
        "message": status_message
    }

@mcp.tool()
def send_file(recipient: str, media_path: str, caption: str = "") -> Dict[str, Any]:
    """Send a file such as a picture, raw audio, video or document via WhatsApp to the specified recipient. For group messages use the JID.
    
    Args:
        recipient: The recipient - either a phone number with country code but no + or other symbols,
                 or a JID (e.g., "123456789@s.whatsapp.net" or a group JID like "123456789@g.us")
        media_path: The absolute path to the media file to send (image, video, document)
        caption: Optional caption text to accompany the file
    
    Returns:
        A dictionary containing success status and a status message
    """
    svc = get_service_client()
    if svc:
        success, status_message = svc.send_media(recipient, media_path, caption=caption)
        return {"success": success, "message": status_message}

    # Call the whatsapp_send_file function
    success, status_message = whatsapp_send_file(recipient, media_path)
    return {
        "success": success,
        "message": status_message
    }

@mcp.tool()
def send_audio_message(recipient: str, media_path: str) -> Dict[str, Any]:
    """Send any audio file as a WhatsApp audio message to the specified recipient. For group messages use the JID. If it errors due to ffmpeg not being installed, use send_file instead.
    
    Args:
        recipient: The recipient - either a phone number with country code but no + or other symbols,
                 or a JID (e.g., "123456789@s.whatsapp.net" or a group JID like "123456789@g.us")
        media_path: The absolute path to the audio file to send (will be converted to Opus .ogg if it's not a .ogg file)
    
    Returns:
        A dictionary containing success status and a status message
    """
    svc = get_service_client()
    if svc:
        if not os.path.isfile(media_path):
            return {"success": False, "message": f"Audio file not found: {media_path}"}
        temp_ogg = None
        upload_path = media_path
        try:
            if not media_path.lower().endswith(".ogg"):
                import audio as wa_audio
                temp_ogg = wa_audio.convert_to_opus_ogg_temp(media_path)
                upload_path = temp_ogg
            base = os.path.splitext(os.path.basename(media_path))[0] + ".ogg"
            success, status_message = svc.send_media(recipient, upload_path, filename=base)
            return {"success": success, "message": status_message}
        except Exception as exc:
            return {"success": False, "message": f"Failed to prepare audio message: {exc}"}
        finally:
            if temp_ogg and os.path.exists(temp_ogg):
                try:
                    os.remove(temp_ogg)
                except OSError:
                    pass
    success, status_message = whatsapp_audio_voice_message(recipient, media_path)
    return {
        "success": success,
        "message": status_message
    }

@mcp.tool()
def download_media(message_id: str, chat_jid: str) -> Dict[str, Any]:
    """Download media from a WhatsApp message and get the local file path.
    
    Args:
        message_id: The ID of the message containing the media
        chat_jid: The JID of the chat containing the message
    
    Returns:
        A dictionary containing success status, a status message, and the file path if successful
    """
    svc = get_service_client()
    if svc:
        return svc.download_media(message_id, chat_jid)
    file_path = whatsapp_download_media(message_id, chat_jid)
    
    if file_path:
        return {
            "success": True,
            "message": "Media downloaded successfully",
            "file_path": file_path
        }
    else:
        return {
            "success": False,
            "message": "Failed to download media"
        }

@mcp.tool()
def transcribe_audio(
    message_id: str,
    chat_jid: str,
    language: str = "auto",
) -> Dict[str, Any]:
    """Transcribe a WhatsApp voice note / audio message on demand using whisper-cli.

    Checks SurrealDB transcript cache first (when configured). On miss, fetches audio bytes
    from the bridge (without persisting audio on disk), runs whisper-cli, caches the text,
    and returns the transcript.

    Args:
        message_id: The ID of the audio message to transcribe
        chat_jid: The JID of the chat containing the message
        language: Language code (e.g. "es", "en") or "auto" (default)
    """
    cache = get_transcript_cache()
    if cache:
        cached = cache.get(chat_jid, message_id)
        if cached:
            return {
                "success": True,
                "text": cached.get("text", ""),
                "cached": True,
                "sha256": cached.get("sha256", ""),
                "language": cached.get("language", language),
            }

    svc = get_service_client()
    sha256_hex = ""
    if svc:
        try:
            audio_bytes, _content_type, sha256_hex = svc.get_media_bytes(message_id, chat_jid)
        except ServiceError as e:
            return {"success": False, "message": str(e)}
    else:
        file_path = whatsapp_download_media(message_id, chat_jid)
        if not file_path:
            return {"success": False, "message": "Failed to download audio media"}
        with open(file_path, "rb") as f:
            audio_bytes = f.read()

    try:
        text, duration_ms = transcribe_audio_bytes(audio_bytes, language=language)
    except Exception as e:
        return {"success": False, "message": f"Transcription failed: {e}"}

    if cache and text:
        cache.put(
            chat_jid=chat_jid,
            message_id=message_id,
            sha256=sha256_hex,
            text=text,
            language=language,
            duration_ms=duration_ms,
        )

    return {
        "success": True,
        "text": text,
        "cached": False,
        "sha256": sha256_hex,
        "language": language,
        "duration_ms": duration_ms,
    }


@mcp.tool()
def schedule_message(
    recipient: str,
    message: str,
    send_at: str,
    timezone: str,
    not_after: Optional[str] = None,
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Schedule a WhatsApp text message for future delivery via SurrealDB.

    The message is persisted in SurrealDB (`personal/whatsapp`) and dispatched by the
    always-on cluster worker during the allowed window (`send_at` .. `not_after`).
    If the worker is unavailable past `not_after`, the message expires fail-closed and
    is never sent outside the window.

    Args:
        recipient: Phone number with country code (no +) or WhatsApp JID
        message: Exact text message to send
        send_at: ISO-8601 date/time (e.g. "2026-12-23T09:15:00" or with offset)
        timezone: IANA timezone name (e.g. "America/New_York", "America/Caracas", "Europe/Madrid")
        not_after: Optional ISO-8601 expiry cutoff (defaults to send_at + 1 hour)
        idempotency_key: Optional caller key to prevent duplicate scheduling on retry
    """
    store = get_schedule_store()
    if not store:
        return {
            "success": False,
            "message": "SurrealDB scheduler store is not configured (SURREAL_URL/USER/PASS required)",
        }
    try:
        return store.schedule(
            recipient=recipient,
            message=message,
            send_at=send_at,
            tz_name=timezone,
            not_after=not_after,
            idempotency_key=idempotency_key,
        )
    except (ValueError, RuntimeError) as exc:
        return {"success": False, "message": str(exc)}


@mcp.tool()
def list_scheduled_messages(
    status: Optional[str] = None,
    recipient: Optional[str] = None,
    limit: int = 20,
) -> Dict[str, Any]:
    """List scheduled WhatsApp messages stored in SurrealDB.

    Args:
        status: Optional filter: pending, sending, sent, cancelled, expired, or failed
        recipient: Optional substring filter on recipient phone/JID
        limit: Maximum number of records to return (default 20, max 100)
    """
    store = get_schedule_store()
    if not store:
        return {
            "success": False,
            "message": "SurrealDB scheduler store is not configured (SURREAL_URL/USER/PASS required)",
            "messages": [],
        }
    try:
        items = store.list_messages(status=status, recipient=recipient, limit=limit)
        return {"success": True, "count": len(items), "messages": items}
    except (ValueError, RuntimeError) as exc:
        return {"success": False, "message": str(exc), "messages": []}


@mcp.tool()
def cancel_scheduled_message(schedule_id: str) -> Dict[str, Any]:
    """Cancel a pending scheduled WhatsApp message before it is dispatched.

    Args:
        schedule_id: The schedule_id returned by schedule_message (e.g. "sm_...")
    """
    store = get_schedule_store()
    if not store:
        return {
            "success": False,
            "message": "SurrealDB scheduler store is not configured (SURREAL_URL/USER/PASS required)",
        }
    try:
        return store.cancel(schedule_id)
    except (ValueError, RuntimeError) as exc:
        return {"success": False, "message": str(exc)}


def _dispatch_send(recipient: str, message: str) -> tuple[bool, str]:
    svc = get_service_client()
    if svc:
        return svc.send_message(recipient, message)
    return whatsapp_send_message(recipient, message)


if __name__ == "__main__":
    import logging
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if is_scheduler_enabled():
        _store = get_schedule_store()
        if _store:
            _dispatcher = ScheduledMessageDispatcher(
                store=_store,
                send_fn=_dispatch_send,
                poll_seconds=float(os.environ.get("WA_SCHEDULER_POLL_SECONDS", "10")),
                jitter_min_seconds=float(os.environ.get("WA_SCHEDULER_JITTER_MIN_SECONDS", "5")),
                jitter_max_seconds=float(os.environ.get("WA_SCHEDULER_JITTER_MAX_SECONDS", "25")),
                min_gap_seconds=float(os.environ.get("WA_SCHEDULER_MIN_GAP_SECONDS", "60")),
            )
            _dispatcher.start()
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    if transport in ("sse", "streamable-http"):
        mcp.settings.host = os.environ.get("MCP_HOST", "127.0.0.1")
        mcp.settings.port = int(os.environ.get("MCP_PORT", "8765"))
    mcp.run(transport=transport)