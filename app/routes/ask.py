"""Pip — Autonomous cashflow & savings coach (replaces/upgrades /ask).

Provides:
- Persistent chat thread with Sarvam 105B multi-step tool calling & Saaras v4 voice input
- Opt-in Bulbul v4 TTS playback per reply
- Human-in-the-loop approval cards: Allow this time / Always allow / Dismiss
- Pip Controls (/ask/settings): Master enable toggle + 4 capability rows (Off / Read / Ask / Auto)
- Persistent Memory viewer/editor
- Dual Activity Logger (/ask/activity?view=simple|detailed and /ask/activity.json)
"""

from __future__ import annotations

import json
import re
import uuid

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from app.db import (
    _now_iso,
    consume_sarvam_quota,
    create_agent_thread,
    ensure_default_thread,
    get_active_display_lang,
    get_agent_activity,
    get_agent_memories,
    get_agent_messages,
    get_agent_settings,
    get_conn,
    get_pending_agent_actions,
    list_agent_threads,
    log_agent_activity,
    update_agent_settings,
)
from app.i18n import get_lang_spec, get_ui_strings
from app.pip_agent import (
    CAPABILITY_LABELS,
    TOOL_LABELS,
    _summarize_proposed_action,
    approve_pending_action,
    dismiss_pending_action,
    run_pip_turn,
    run_pip_voice_turn,
)
from app.routes.common import (
    MAX_UPLOAD_BYTES,
    back_topbar,
    client_ip,
    get_session_profile,
    is_https_request,
    sarvam_configured,
    topbar,
    user_avatar_link,
)
from app.sarvam_client import synthesize_speech_bulbul
from app.ui import SPEAKER_SVG, SPARKLE_SVG, e, render_page

router = APIRouter()


def _format_pip_reply_html(raw: str) -> str:
    """Safely format Pip's plain text / light markdown into clean HTML (escape first -> zero XSS)."""
    text = (raw or "").strip()
    if not text:
        return ""
    # Split inline numbered lists like "1. Foo 2. Bar" onto separate lines (never break years like "2027.")
    text = re.sub(r"\s+(?=(?:[1-9]|1[0-9])\.\s+(?:[A-Z]|\*\*))", "\n", text)

    def _inline(s: str) -> str:
        esc = e(s)
        return re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", esc)

    blocks = [b.strip() for b in re.split(r"\n{2,}", text) if b.strip()]
    out: list[str] = []
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if all(re.match(r"^[-•]\s+", ln) for ln in lines):
            items = "".join(f"<li>{_inline(re.sub(r'^[-•]\s+', '', ln))}</li>" for ln in lines)
            out.append(f'<ul class="pip-list">{items}</ul>')
        elif all(re.match(r"^\d+\.\s+", ln) for ln in lines):
            items = "".join(f"<li>{_inline(re.sub(r'^\d+\.\s+', '', ln))}</li>" for ln in lines)
            out.append(f'<ol class="pip-list">{items}</ol>')
        else:
            # Handle mixed intro + bullet lines inside the same block
            buf_p: list[str] = []
            buf_li: list[str] = []
            buf_tag = "ul"
            for ln in lines:
                if re.match(r"^[-•]\s+", ln):
                    if buf_p:
                        out.append(f"<p>{'<br>'.join(_inline(x) for x in buf_p)}</p>")
                        buf_p = []
                    buf_tag = "ul"
                    buf_li.append(f"<li>{_inline(re.sub(r'^[-•]\s+', '', ln))}</li>")
                elif re.match(r"^\d+\.\s+", ln):
                    if buf_p:
                        out.append(f"<p>{'<br>'.join(_inline(x) for x in buf_p)}</p>")
                        buf_p = []
                    buf_tag = "ol"
                    buf_li.append(f"<li>{_inline(re.sub(r'^\d+\.\s+', '', ln))}</li>")
                else:
                    if buf_li:
                        out.append(f'<{buf_tag} class="pip-list">{"".join(buf_li)}</{buf_tag}>')
                        buf_li = []
                    buf_p.append(ln)
            if buf_li:
                out.append(f'<{buf_tag} class="pip-list">{"".join(buf_li)}</{buf_tag}>')
            if buf_p:
                out.append(f"<p>{'<br>'.join(_inline(x) for x in buf_p)}</p>")
    return "".join(out)


def _render_pending_cards(conn, profile_id: str, pending_rows: list) -> str:
    if not pending_rows:
        return ""
    cards = []
    for p in pending_rows:
        cap = str(p["capability"])
        cap_lbl = CAPABILITY_LABELS.get(cap, cap)
        aid = str(p["id"])
        # Always render card summary directly from payload_json in code (never trust stored/model text)
        try:
            payload = json.loads(str(p["payload_json"]))
            card_summary = _summarize_proposed_action(conn, profile_id, str(p["action_type"]), payload) if isinstance(payload, dict) else str(p["summary_text"])
        except (ValueError, TypeError):
            card_summary = str(p["summary_text"])
        cards.append(
            f"""<div class="pip-approval-card">
              <div class="pip-approval-meta">Needs your OK · {e(cap_lbl)}</div>
              <div class="pip-approval-text">{e(card_summary)}</div>
              <div class="chip-row" style="gap:8px;">
                <form class="inline" action="/ask/actions/{e(aid)}/approve" method="post">
                  <input type="hidden" name="mode" value="once">
                  <button type="submit" class="btn-chip primary">Allow</button>
                </form>
                <form class="inline" action="/ask/actions/{e(aid)}/approve" method="post">
                  <input type="hidden" name="mode" value="always">
                  <button type="submit" class="btn-chip">Always allow</button>
                </form>
                <form class="inline" action="/ask/actions/{e(aid)}/dismiss" method="post">
                  <button type="submit" class="pip-text-btn">Skip</button>
                </form>
              </div>
            </div>"""
        )
    return "".join(cards)


def _render_pip_workspace(
    conn,
    profile,
    lang: str,
    ui: dict[str, str],
    *,
    error: str = "",
    notice: str = "",
    prefill: str = "",
    thread_id: str | None = None,
) -> HTMLResponse:
    pid = str(profile["id"])
    spec = get_lang_spec(lang)
    settings = get_agent_settings(conn, pid)
    active_thread_id = thread_id.strip() if thread_id else ""
    if active_thread_id:
        t_row = conn.execute(
            "SELECT id FROM agent_threads WHERE id = ? AND profile_id = ?",
            (active_thread_id, pid),
        ).fetchone()
        if t_row is None:
            active_thread_id = ensure_default_thread(conn, pid)
    else:
        active_thread_id = ensure_default_thread(conn, pid)
    threads = list_agent_threads(conn, pid, limit=15)
    messages = get_agent_messages(conn, pid, limit=24, thread_id=active_thread_id)
    pending = get_pending_agent_actions(conn, pid)

    notice_html = f'<div class="toast"><span>{e(notice)}</span></div>' if notice else ""
    error_html = f'<div class="warn-callout">{e(error)}</div>' if error else ""
    disabled_html = (
        '<div class="warn-callout" style="margin-bottom:12px;">Pip is turned off. '
        '<a href="/ask/settings" class="link-subtle">Turn Pip on in Controls</a> to chat.</div>'
        if not settings["enabled"]
        else ""
    )
    key_note = "" if sarvam_configured() else '<div class="warn-callout">Add SARVAM_API_KEY in .env.local to chat with Pip live.</div>'

    is_latest_thread = bool(threads) and str(threads[0]["id"]) == active_thread_id
    pending_by_msg: dict[str, list] = {}
    orphan_pending: list = []
    msg_ids = {str(m["id"]) for m in messages}
    for p in pending:
        mid = str(p["message_id"] or "")
        if mid and mid in msg_ids:
            pending_by_msg.setdefault(mid, []).append(p)
        elif not mid and is_latest_thread:
            orphan_pending.append(p)

    thread_parts: list[str] = []
    last_asst_idx = max((i for i, m in enumerate(messages) if str(m["role"]) == "assistant"), default=-1)
    for idx, m in enumerate(messages):
        if str(m["role"]) == "user":
            thread_parts.append(f'<div class="bubble-user">{e(m["content"])}</div>')
        else:
            mid = str(m["id"])
            try:
                tools = json.loads(str(m["tools_json"] or "[]"))
            except json.JSONDecodeError:
                tools = []
            chips = "".join(f'<span class="pill ok">{e(TOOL_LABELS.get(str(t), str(t).replace("_", " ").capitalize()))}</span>' for t in list(dict.fromkeys(str(x) for x in tools))[:5])
            tools_row = f'<div class="chip-row" style="margin-top:8px;">{chips}</div>' if chips else ""
            is_latest = idx == last_asst_idx
            play_html = ""
            if spec.bulbul_supported and is_latest:
                play_html = (
                    f'<div style="margin-top:10px;"><button type="button" id="askPlayBtn" class="btn-quiet">{SPEAKER_SVG}<span>Play answer</span></button>'
                    '<div id="askAudioStatus" class="micro" style="margin-top:4px;"></div>'
                    '<audio id="askAudioPlayer" style="display:none;width:100%;margin-top:6px;" controls></audio></div>'
                )
            text_id_attr = ' id="askAnswerText"' if is_latest else ""
            thread_parts.append(
                f"""<div class="ask-answer">
                  <div class="pip-reply-body"{text_id_attr}>{_format_pip_reply_html(str(m['content']))}</div>
                  {play_html}
                  {tools_row}
                </div>
                {_render_pending_cards(conn, pid, pending_by_msg.get(mid, []))}"""
            )
    if orphan_pending:
        thread_parts.append(_render_pending_cards(conn, pid, orphan_pending))

    # Show only non-default permission overrides to keep the chat header uncluttered
    override_chips = "".join(
        f'<span class="pill{" ok" if settings[f"cap_{k}"] == "auto" else (" warn" if settings[f"cap_{k}"] == "off" else "")}">'
        f'{e(lbl.split(" ")[0])}: {e("Always" if settings[f"cap_{k}"] == "auto" else settings[f"cap_{k}"].capitalize())}</span>'
        for k, lbl in CAPABILITY_LABELS.items()
        if settings[f"cap_{k}"] != "ask"
    )

    mic_svg = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="22"/></svg>'
    plus_svg = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>'
    clear_btn = (
        f'<form class="inline" action="/ask/clear" method="post" onsubmit="return confirm(\'Clear this chat? Other chats, ledger, and memories stay intact.\');">'
        f'<input type="hidden" name="thread_id" value="{e(active_thread_id)}">'
        f'<button type="submit" class="pip-head-btn">Clear</button></form>'
        if messages
        else ""
    )
    thread_items_html = "".join(
        f'<a href="/ask?thread={e(t["id"])}" class="pip-chat-item{" active" if str(t["id"]) == active_thread_id else ""}">{e(str(t["title"]) or "New chat")}</a>'
        for t in threads
    )
    chats_menu_html = (
        f'<details class="pip-chats-menu">'
        f'<summary class="pip-head-btn">Chats ({len(threads)})</summary>'
        f'<div class="pip-chats-pop">{thread_items_html}</div>'
        f'</details>'
        if len(threads) > 1
        else ""
    )

    dis_attr = " disabled" if not settings["enabled"] else ""
    prompts_empty_html = f"""
      <div class="pip-prompts">
        <button type="button" class="prompt-card" data-q="How is my Safe today, limit, and goal pace looking?"{dis_attr}>
          <span class="prompt-card-title">Today &amp; goal pace</span>
        </button>
        <button type="button" class="prompt-card" data-q="Can I buy ₹1,500 headphones today without hurting my goal?"{dis_attr}>
          <span class="prompt-card-title">Test ₹1,500 buy</span>
        </button>
        <button type="button" class="prompt-card" data-q="Log ₹40 chai in Food today"{dis_attr}>
          <span class="prompt-card-title">Add ₹40 chai</span>
        </button>
        <button type="button" class="prompt-card" data-q="Check my unpaid bills, leaks, and active promise"{dis_attr}>
          <span class="prompt-card-title">Bills &amp; promise</span>
        </button>
      </div>"""

    dynamic_suggestions: list[str] = []
    if last_asst_idx >= 0:
        last_m = messages[last_asst_idx]
        if "suggestions_json" in last_m.keys() and last_m["suggestions_json"]:
            try:
                parsed_s = json.loads(str(last_m["suggestions_json"]))
                if isinstance(parsed_s, list):
                    dynamic_suggestions = [str(s).strip()[:48] for s in parsed_s if str(s).strip()][:3]
            except (json.JSONDecodeError, TypeError):
                dynamic_suggestions = []

    if dynamic_suggestions:
        dyn_btns = "".join(
            f'<button type="button" class="prompt-card" data-q="{e(s)}"{dis_attr}><span class="prompt-card-title">{e(s)}</span></button>'
            for s in dynamic_suggestions
        )
        prompts_strip_html = f'<div class="pip-prompts inline-strip">{dyn_btns}</div>'
    else:
        prompts_strip_html = f"""
      <div class="pip-prompts inline-strip">
        <button type="button" class="prompt-card" data-q="What patterns do you see in my spending?"{dis_attr}>
          <span class="prompt-card-title">Spending patterns</span>
        </button>
        <button type="button" class="prompt-card" data-q="Can I buy ₹1,500 headphones today?"{dis_attr}>
          <span class="prompt-card-title">Test ₹1,500 buy</span>
        </button>
        <button type="button" class="prompt-card" data-q="Log ₹40 chai in Food today"{dis_attr}>
          <span class="prompt-card-title">Log ₹40 chai</span>
        </button>
        <button type="button" class="prompt-card" data-q="Check my accounts, dues, and upcoming bills"{dis_attr}>
          <span class="prompt-card-title">Accounts &amp; dues</span>
        </button>
      </div>"""

    thread_html = (
        f'<div class="chat-thread" id="askAnswerBox">{"".join(thread_parts)}</div>'
        if thread_parts
        else (
            f'<div class="pip-empty">'
            f'<div class="pip-empty-title">What do you want to check?</div>'
            f'<div class="pip-empty-sub">Check today’s budget, test a buy, or log a spend.</div>'
            f'{prompts_empty_html}'
            f'</div>'
        )
    )

    send_svg = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>'

    body = f"""
    {topbar(user_avatar_link(str(profile['user_name'])), display_lang=lang, next_url=f"/ask?thread={active_thread_id}")}
    <div class="pip-bar">
      <div class="pip-bar-left">
        <h1 class="pip-bar-title">{e(ui['ask_title'])}</h1>
        {chats_menu_html}
      </div>
      <div class="pip-bar-right">
        <form class="inline" action="/ask/new" method="post">
          <button type="submit" class="pip-new-btn" aria-label="New chat" title="New chat">{plus_svg}</button>
        </form>
        {clear_btn}
        <a href="/ask/activity" class="pip-head-link">Activity</a>
        <a href="/ask/settings" class="pip-head-link">Controls</a>
      </div>
    </div>
    {f'<div class="chip-row" style="margin-bottom:6px;">{override_chips}</div>' if override_chips else ''}
    {notice_html}
    {disabled_html}
    {key_note}
    {error_html}

    <div class="pip-chat-body">
      <div id="askVoiceResult"></div>
      {thread_html}
    </div>

    <div class="pip-composer-wrap">
      <div style="width:100%;max-width:calc(var(--shell-w) - 24px);">
        {prompts_strip_html if thread_parts else ''}
        <div id="askVoiceStatus" class="micro" style="text-align:center;margin-bottom:4px;"></div>
      </div>
      <form action="/ask" method="post" class="pip-composer">
        <input type="hidden" name="thread_id" value="{e(active_thread_id)}">
        <input id="askInput" type="text" name="question" value="{e(prefill)}" placeholder="{e(ui['ask_placeholder'])}" {'disabled' if not settings['enabled'] else ''} autocomplete="off" required>
        <button type="button" id="askMicBtn" class="pip-icon-btn pip-dictate-btn" aria-label="Dictate message" title="Dictate into message box" {'disabled' if not settings['enabled'] else ''}>{mic_svg}<span id="askMicLabel" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0);">Dictate</span></button>
        <button type="submit" class="pip-icon-btn send" aria-label="{e(ui['ask_btn'])}" {'disabled' if not settings['enabled'] else ''}>{send_svg}</button>
      </form>
    </div>
    """

    ask_js = """
    <script>
      document.querySelectorAll('[data-q]').forEach(btn => {
        btn.addEventListener('click', () => {
          const inp = document.getElementById('askInput');
          if (inp && !inp.disabled) { inp.value = btn.getAttribute('data-q'); inp.focus(); }
        });
      });
      const pipForm = document.querySelector('.pip-composer');
      if (pipForm) {
        pipForm.addEventListener('submit', () => {
          const inp = document.getElementById('askInput');
          const txt = inp ? inp.value.trim() : '';
          if (!txt) return;
          const body = document.querySelector('.pip-chat-body');
          const empty = body ? body.querySelector('.pip-empty') : null;
          if (empty) empty.remove();
          let thread = document.getElementById('askAnswerBox');
          if (!thread && body) {
            thread = document.createElement('div');
            thread.className = 'chat-thread';
            thread.id = 'askAnswerBox';
            body.appendChild(thread);
          }
          if (thread) {
            const ub = document.createElement('div');
            ub.className = 'bubble-user';
            ub.textContent = txt;
            const tp = document.createElement('div');
            tp.className = 'pip-typing';
            tp.setAttribute('aria-label', 'Pip is thinking');
            tp.innerHTML = '<span></span><span></span><span></span>';
            thread.appendChild(ub);
            thread.appendChild(tp);
            setTimeout(() => tp.scrollIntoView({ behavior: 'smooth', block: 'end' }), 40);
          }
          const sendBtn = pipForm.querySelector('.send');
          if (sendBtn) sendBtn.disabled = true;
        });
      }

      function bindPlayButton(btnId, textId, statusId, audioId) {
        const btn = document.getElementById(btnId);
        const txtEl = document.getElementById(textId);
        const st = document.getElementById(statusId);
        const player = document.getElementById(audioId);
        if (!btn || !txtEl || !player) return;
        btn.addEventListener('click', async () => {
          btn.disabled = true;
          st.textContent = 'Preparing audio...';
          try {
            const fd = new FormData();
            fd.append('text', txtEl.textContent || '');
            const resp = await fetch('/ask/audio', { method: 'POST', body: fd });
            const data = await resp.json();
            if (!resp.ok || !data.ok) {
              st.textContent = data.error || 'Audio unavailable.';
              btn.disabled = false;
              return;
            }
            player.src = 'data:' + (data.mime || 'audio/wav') + ';base64,' + data.audio_base64;
            player.style.display = 'block';
            player.play().catch(() => {});
            st.textContent = '';
          } catch (err) {
            st.textContent = 'Could not load audio.';
          }
          btn.disabled = false;
        });
      }
      bindPlayButton('askPlayBtn', 'askAnswerText', 'askAudioStatus', 'askAudioPlayer');
      const latestAns = document.getElementById('askAnswerText');
      if (latestAns && window.location.pathname === '/ask') {
        setTimeout(() => latestAns.scrollIntoView({ behavior: 'smooth', block: 'center' }), 80);
      }

      const micBtn = document.getElementById('askMicBtn');
      const micLbl = document.getElementById('askMicLabel');
      const vStatus = document.getElementById('askVoiceStatus');
      if (micBtn && !micBtn.disabled && navigator.mediaDevices && window.MediaRecorder) {
        let rec = null, chunks = [], recording = false, timer = null, left = 30;
        function stopVoice() {
          if (!recording) return;
          recording = false;
          if (timer) { clearInterval(timer); timer = null; }
          if (micLbl) micLbl.textContent = 'Voice';
          if (rec && rec.state !== 'inactive') rec.stop();
        }
        micBtn.addEventListener('click', async () => {
          if (!recording) {
            try {
              const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
              rec = new MediaRecorder(stream);
              chunks = [];
              rec.ondataavailable = (ev) => { if (ev.data.size > 0) chunks.push(ev.data); };
              rec.onstop = async () => {
                stream.getTracks().forEach(t => t.stop());
                if (vStatus) vStatus.textContent = 'Sending voice message to Pip...';
                const cleanType = (rec.mimeType || 'audio/webm').split(';')[0].trim() || 'audio/webm';
                const ext = cleanType.includes('mp4') ? 'm4a' : (cleanType.includes('ogg') ? 'ogg' : 'webm');
                const fd = new FormData();
                fd.append('audio', new Blob(chunks, { type: cleanType }), 'pip.' + ext);
                const thrInp = document.querySelector('.pip-composer input[name="thread_id"]');
                const activeThr = thrInp ? thrInp.value : '';
                if (activeThr) fd.append('thread_id', activeThr);
                try {
                  const resp = await fetch('/ask/voice', { method: 'POST', body: fd });
                  const data = await resp.json();
                  if (!resp.ok || !data.ok) {
                    if (vStatus) vStatus.textContent = data.error || 'Voice message failed.';
                    return;
                  }
                  window.location.href = activeThr ? ('/ask?thread=' + encodeURIComponent(activeThr)) : '/ask';
                } catch (err) {
                  if (vStatus) vStatus.textContent = 'Upload failed. Check connection.';
                }
              };
              rec.start();
              recording = true;
              left = 30;
              if (micLbl) micLbl.textContent = 'Stop (0:30)';
              if (vStatus) vStatus.textContent = 'Listening: 0:30 left';
              timer = setInterval(() => {
                left -= 1;
                if (left <= 0) stopVoice();
                else {
                  if (micLbl) micLbl.textContent = 'Stop (0:' + String(left).padStart(2, '0') + ')';
                  if (vStatus) vStatus.textContent = 'Listening: 0:' + String(left).padStart(2, '0') + ' left';
                }
              }, 1000);
            } catch (err) {
              if (vStatus) vStatus.textContent = 'Microphone blocked in browser.';
            }
          } else {
            stopVoice();
          }
        });
      }
    </script>"""
    return render_page(
        "Pocksy: Pip",
        body,
        active_tab="ask",
        page_class="ask",
        show_watermark=False,
        is_demo=bool(profile["is_demo"]),
        display_lang=lang,
        ui=ui,
        extra_script=ask_js,
    )


def _set_flash_cookie(resp: RedirectResponse, text: str, request: Request | None = None) -> RedirectResponse:
    from urllib.parse import quote as _quote

    resp.set_cookie(
        "pocksy_pip_flash",
        _quote(text[:200]),
        max_age=30,
        httponly=True,
        secure=is_https_request(request) if request is not None else False,
        samesite="lax",
        path="/ask",
    )
    return resp


@router.get("/ask", response_class=HTMLResponse)
async def ask_page(request: Request, thread: str = "", q: str = "") -> HTMLResponse:
    from urllib.parse import unquote as _unquote

    raw_flash = request.cookies.get("pocksy_pip_flash", "")
    notice = _unquote(raw_flash) if raw_flash else ""
    prefill = q.strip()[:300]
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        resp = _render_pip_workspace(conn, profile, lang, ui, notice=notice, prefill=prefill, thread_id=thread or None)
    if raw_flash:
        resp.delete_cookie("pocksy_pip_flash", path="/ask")
    return resp


@router.post("/ask/new")
async def ask_new_thread(request: Request) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        tid = create_agent_thread(conn, str(profile["id"]), title="New chat")
        conn.commit()
    return RedirectResponse(url=f"/ask?thread={tid}", status_code=303)


@router.post("/ask", response_class=HTMLResponse)
async def ask_submit(request: Request, question: str = Form(...), thread_id: str = Form(default="")) -> HTMLResponse:
    question = question.strip()[:2000]
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        if not sarvam_configured():
            return _render_pip_workspace(conn, profile, lang, ui, error="SARVAM_API_KEY is not configured.", prefill=question, thread_id=thread_id or None)
        allowed, quota_err = consume_sarvam_quota(conn, client_ip(request), units=1)
        if not allowed:
            return _render_pip_workspace(conn, profile, lang, ui, error=quota_err, prefill=question, thread_id=thread_id or None)
        res = await run_pip_turn(conn, profile, question, display_lang=lang, thread_id=thread_id or None)
        if not res.get("ok"):
            return _render_pip_workspace(conn, profile, lang, ui, error=str(res.get("error") or "Could not reply."), prefill=question, thread_id=thread_id or None)
    dest = f"/ask?thread={thread_id.strip()}" if thread_id.strip() else "/ask"
    return RedirectResponse(url=dest, status_code=303)


@router.post("/ask/voice")
async def ask_voice_submit(
    request: Request,
    audio: UploadFile = File(...),
    spoken_lang: str = Form(default="unknown"),
    thread_id: str = Form(default=""),
) -> JSONResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return JSONResponse({"ok": False, "error": "Complete setup first."}, status_code=400)
        lang = get_active_display_lang(conn, profile, session_token=token)
        spec = get_lang_spec(lang)
        if not sarvam_configured():
            return JSONResponse({"ok": False, "error": "Add SARVAM_API_KEY in .env.local."}, status_code=400)
        allowed, quota_err = consume_sarvam_quota(conn, client_ip(request), units=2)
        if not allowed:
            return JSONResponse({"ok": False, "error": quota_err}, status_code=429)
        audio_bytes = await audio.read(MAX_UPLOAD_BYTES + 1)
        if len(audio_bytes) > MAX_UPLOAD_BYTES:
            return JSONResponse({"ok": False, "error": "Audio exceeds 10 MB limit."}, status_code=413)
        res = await run_pip_voice_turn(
            conn,
            profile,
            audio_bytes,
            audio.filename or "pip.webm",
            audio.content_type or "audio/webm",
            display_lang=lang,
            spoken_lang=spoken_lang,
            thread_id=thread_id or None,
        )
    if not res.get("ok"):
        return JSONResponse({"ok": False, "error": str(res.get("error") or "Voice message failed.")}, status_code=502)
    return JSONResponse({**res, "audio_supported": spec.bulbul_supported})


@router.post("/ask/audio")
async def ask_audio_reply(request: Request, text: str = Form(...)) -> JSONResponse:
    clean = text.strip()[:1200]
    if not clean:
        return JSONResponse({"ok": False, "error": "No answer text to speak."}, status_code=400)
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return JSONResponse({"ok": False, "error": "Complete setup first."}, status_code=400)
        lang = get_active_display_lang(conn, profile, session_token=token)
        spec = get_lang_spec(lang)
        if not spec.bulbul_supported:
            return JSONResponse({"ok": False, "error": f"Audio reply is unavailable for {spec.name}."}, status_code=400)
        if not sarvam_configured():
            return JSONResponse({"ok": False, "error": "Add SARVAM_API_KEY in .env.local."}, status_code=400)
        allowed, quota_err = consume_sarvam_quota(conn, client_ip(request), units=1)
        if not allowed:
            return JSONResponse({"ok": False, "error": quota_err}, status_code=429)
    res = await synthesize_speech_bulbul(clean, language_code=lang)
    if not res.get("ok"):
        return JSONResponse(res, status_code=502)
    return JSONResponse(res)


@router.post("/ask/actions/{action_id}/approve")
async def approve_action_route(request: Request, action_id: str, mode: str = Form(default="once")) -> RedirectResponse:
    always = mode == "always"
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        res = approve_pending_action(conn, profile, action_id, always_allow=always)
    if not res.get("ok"):
        return _set_flash_cookie(RedirectResponse(url="/ask", status_code=303), str(res.get("error") or "Could not approve"), request)
    suffix = " (Always allow enabled)" if always else ""
    return _set_flash_cookie(RedirectResponse(url="/ask", status_code=303), f"{res['summary']}{suffix}", request)


@router.post("/ask/actions/{action_id}/dismiss")
async def dismiss_action_route(request: Request, action_id: str) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        dismiss_pending_action(conn, profile, action_id)
    return _set_flash_cookie(RedirectResponse(url="/ask", status_code=303), "Action dismissed", request)


@router.post("/ask/clear")
async def clear_chat_route(request: Request, thread_id: str = Form(default="")) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        pid = str(profile["id"])
        if thread_id.strip():
            conn.execute("DELETE FROM agent_messages WHERE profile_id = ? AND thread_id = ?", (pid, thread_id.strip()))
            conn.execute("UPDATE agent_threads SET title = 'New chat', updated_at = ? WHERE id = ? AND profile_id = ?", (_now_iso(), thread_id.strip(), pid))
            conn.commit()
            return _set_flash_cookie(RedirectResponse(url=f"/ask?thread={thread_id.strip()}", status_code=303), "Chat cleared", request)
        conn.execute("DELETE FROM agent_messages WHERE profile_id = ?", (pid,))
        conn.commit()
        return _set_flash_cookie(RedirectResponse(url="/ask", status_code=303), "Chat cleared", request)


@router.get("/ask/settings", response_class=HTMLResponse)
async def pip_settings_page(request: Request, msg: str = "") -> HTMLResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        pid = str(profile["id"])
        settings = get_agent_settings(conn, pid)
        memories = get_agent_memories(conn, pid, active_only=True)

    notice = f'<div class="toast"><span>{e(msg)}</span></div>' if msg else ""

    def _cap_select(key: str, label: str, desc: str) -> str:
        cur = str(settings[f"cap_{key}"])
        opts = "".join(
            f'<option value="{v}"{" selected" if cur == v else ""}>{lbl}</option>'
            for v, lbl in (
                ("off", "Off"),
                ("read", "Read only"),
                ("ask", "Ask first"),
                ("auto", "Always allow"),
            )
        )
        return f"""<div class="open-row">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;">
            <div style="min-width:0;flex:1;">
              <strong>{e(label)}</strong>
              <div class="micro">{e(desc)}</div>
            </div>
            <select name="cap_{key}" aria-label="{e(label)} permission" style="width:auto;min-width:130px;">{opts}</select>
          </div>
        </div>"""

    mem_rows = "".join(
        f"""<div class="open-row">
          <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;">
            <div style="min-width:0;flex:1;">
              <span class="pill">{e(m['category'])}</span>
              <div style="font-size:13.5px;margin-top:4px;">{e(m['content'])}</div>
            </div>
            <form class="inline" action="/ask/memories/{e(m['id'])}/delete" method="post">
              <button type="submit" class="btn-chip">Forget</button>
            </form>
          </div>
        </div>"""
        for m in memories
    ) or '<div class="micro" style="padding:8px 14px;">No saved memories yet.</div>'

    body = f"""
    {back_topbar("/ask", "Pip", display_lang=lang, next_url="/ask/settings")}
    <div class="page-head">
      <h1>Pip Controls</h1>
      <a href="/ask/activity" class="btn-chip" style="text-decoration:none;">Activity log</a>
    </div>
    {notice}

    <form action="/ask/settings" method="post" class="group-card">
      <div class="open-row">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;">
          <div>
            <strong>Enable Pip</strong>
            <div class="micro">Turn off to use Pocksy purely manually without the AI coach.</div>
          </div>
          <label class="toggle-switch">
            <input type="checkbox" name="enabled" value="1" {'checked' if settings['enabled'] else ''} aria-label="Enable Pip">
            <span class="toggle-track" aria-hidden="true"></span>
          </label>
        </div>
      </div>
      <div class="open-row">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;">
          <div>
            <strong>Home reminders</strong>
            <div class="micro">Tips for bills, limits, and goals.</div>
          </div>
          <label class="toggle-switch">
            <input type="checkbox" name="proactive_enabled" value="1" {'checked' if settings.get('proactive_enabled', True) else ''} aria-label="Home reminders">
            <span class="toggle-track" aria-hidden="true"></span>
          </label>
        </div>
      </div>
      {_cap_select("ledger", "Spending & Balances", "View, add, edit, or delete single entries.")}
      {_cap_select("bills_promises", "Bills & Promises", "View, add, or pay bills and update promises.")}
      {_cap_select("budget_goals", "Budget & Goals", "Test buys and update limits or goals.")}
      {_cap_select("memory", "Memory", "Save notes across chats.")}
      <div class="pad" style="padding:12px 14px 16px;">
        <button type="submit" class="btn-primary">Save permissions</button>
      </div>
    </form>

    <div class="section-head">
      <h2 class="section-title">Saved memories</h2>
      <span class="micro">{len(memories)} active</span>
    </div>
    <div class="group-card">{mem_rows}</div>
    <form action="/ask/memories" method="post" class="group-card pad" style="margin-top:10px;">
      <div class="field" style="margin-top:0;">
        <label for="mem_cat">Add memory</label>
        <select id="mem_cat" name="category">
          <option value="preference">Preference</option>
          <option value="commitment">Commitment</option>
          <option value="constraint">Rule</option>
          <option value="habit">Habit</option>
          <option value="context">Note</option>
        </select>
      </div>
      <div class="field">
        <label for="mem_content">Note</label>
        <input id="mem_content" name="content" type="text" placeholder="e.g., Prefers cash for groceries" required>
      </div>
      <button type="submit" class="btn-secondary" style="margin-top:10px;">Save memory</button>
    </form>
    """
    return render_page(
        "Pocksy: Pip Controls",
        body,
        active_tab="ask",
        is_demo=bool(profile["is_demo"]),
        display_lang=lang,
        ui=ui,
    )


@router.post("/ask/settings")
async def save_pip_settings(
    request: Request,
    enabled: str = Form(default="0"),
    proactive_enabled: str = Form(default="0"),
    cap_ledger: str = Form(default="ask"),
    cap_bills_promises: str = Form(default="ask"),
    cap_budget_goals: str = Form(default="ask"),
    cap_memory: str = Form(default="ask"),
) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        pid = str(profile["id"])
        is_on = enabled == "1"
        pro_on = proactive_enabled == "1"
        updated = update_agent_settings(
            conn,
            pid,
            enabled=is_on,
            proactive_enabled=pro_on,
            cap_ledger=cap_ledger,
            cap_bills_promises=cap_bills_promises,
            cap_budget_goals=cap_budget_goals,
            cap_memory=cap_memory,
        )
        log_agent_activity(
            conn,
            pid,
            actor="user",
            event_type="permission_changed",
            capability="system",
            tool_name="update_agent_settings",
            user_summary=f"Updated Pip permissions (enabled={'on' if is_on else 'off'})",
            detail=updated,
            status="ok",
        )
        conn.commit()
    return RedirectResponse(url="/ask/settings?msg=Permissions+saved", status_code=303)


@router.post("/ask/memories")
async def add_memory_route(request: Request, content: str = Form(...), category: str = Form(default="preference")) -> RedirectResponse:
    clean = content.strip()[:240]
    cat = category if category in {"preference", "commitment", "constraint", "habit", "context"} else "preference"
    if not clean:
        return RedirectResponse(url="/ask/settings?msg=Enter+a+memory+note", status_code=303)
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        pid = str(profile["id"])
        mid = "mem-" + uuid.uuid4().hex[:8]
        conn.execute(
            "INSERT INTO agent_memories(id, profile_id, category, content, source, active, created_at) VALUES (?, ?, ?, ?, 'user', 1, ?)",
            (mid, pid, cat, clean, _now_iso()),
        )
        log_agent_activity(
            conn,
            pid,
            actor="user",
            event_type="memory_changed",
            capability="memory",
            tool_name="add_memory",
            user_summary=f"Added memory: {clean[:80]}",
            detail={"memory_id": mid, "category": cat},
            status="ok",
        )
        conn.commit()
    return RedirectResponse(url="/ask/settings?msg=Memory+saved", status_code=303)


@router.post("/ask/memories/{mem_id}/delete")
async def delete_memory_route(request: Request, mem_id: str) -> RedirectResponse:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        pid = str(profile["id"])
        cur = conn.execute("UPDATE agent_memories SET active = 0 WHERE id = ? AND profile_id = ?", (mem_id, pid))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Memory not found")
        log_agent_activity(
            conn,
            pid,
            actor="user",
            event_type="memory_changed",
            capability="memory",
            tool_name="delete_memory",
            user_summary=f"Forgot memory {mem_id}",
            detail={"memory_id": mem_id},
            status="ok",
        )
        conn.commit()
    return RedirectResponse(url="/ask/settings?msg=Memory+forgotten", status_code=303)


@router.get("/ask/activity", response_class=HTMLResponse)
async def pip_activity_page(request: Request, view: str = "simple") -> HTMLResponse:
    is_detailed = view == "detailed"
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        rows = get_agent_activity(conn, str(profile["id"]), limit=100)

    items_html = []
    for r in rows:
        st = str(r["status"])
        st_cls = "ok" if st == "ok" else ("warn" if st == "pending" else "err")
        st_lbl = st if is_detailed else {"ok": "Done", "pending": "Waiting", "blocked": "Blocked", "error": "Error"}.get(st, st)
        ts = str(r["created_at"])[:16].replace("T", " ")
        cap_lbl = CAPABILITY_LABELS.get(str(r["capability"]), str(r["capability"]))
        extra = ""
        if is_detailed:
            extra = (
                f'<div class="micro" style="margin-top:4px;font-family:var(--font-mono);">'
                f'actor={e(r["actor"])} · event={e(r["event_type"])} · tool={e(r["tool_name"])}</div>'
                f'<details style="margin-top:4px;"><summary class="micro">Detail JSON</summary>'
                f'<pre style="white-space:pre-wrap;font-size:11px;">{e(r["detail_json"])}</pre></details>'
            )
        items_html.append(
            f"""<div class="open-row">
              <div class="open-row-top">
                <strong style="font-size:13.5px;">{e(r['user_summary'])}</strong>
                <span class="pill {st_cls}">{e(st_lbl)}</span>
              </div>
              <div class="micro">{e(cap_lbl)} · {e(ts)}</div>
              {extra}
            </div>"""
        )

    body = f"""
    {back_topbar("/ask", "Pip", display_lang=lang, next_url="/ask/activity")}
    <div class="page-head">
      <h1>Pip Activity</h1>
    </div>
    <div class="tabs-shell" style="margin-bottom:12px;">
      <div class="underline-tabs" role="tablist">
        <a href="/ask/activity?view=simple" role="tab" aria-selected="{'true' if not is_detailed else 'false'}" class="utab{' active' if not is_detailed else ''}" style="text-decoration:none;display:grid;place-items:center;">Simple</a>
        <a href="/ask/activity?view=detailed" role="tab" aria-selected="{'true' if is_detailed else 'false'}" class="utab{' active' if is_detailed else ''}" style="text-decoration:none;display:grid;place-items:center;">Detailed</a>
      </div>
    </div>
    {f'<div class="group-card">{"".join(items_html)}</div>' if items_html else '<div class="empty">No Pip activity recorded yet. <a href="/ask" class="link-subtle">Start a chat</a></div>'}
    {f'<div style="text-align:center;margin-top:16px;"><a href="/ask/activity.json" class="link-subtle">Download raw log (JSON)</a></div>' if items_html else ''}
    """
    return render_page(
        "Pocksy: Pip Activity",
        body,
        active_tab="ask",
        is_demo=bool(profile["is_demo"]),
        display_lang=lang,
        ui=ui,
    )


@router.get("/ask/activity.json")
async def pip_activity_json(request: Request) -> Response:
    with get_conn() as conn:
        _, profile = get_session_profile(conn, request)
        if profile is None:
            return JSONResponse({"ok": False, "error": "Not signed in"}, status_code=401)
        rows = get_agent_activity(conn, str(profile["id"]), limit=200)
    data = [
        {
            "id": str(r["id"]),
            "created_at": str(r["created_at"]),
            "actor": str(r["actor"]),
            "event_type": str(r["event_type"]),
            "capability": str(r["capability"]),
            "tool_name": str(r["tool_name"]),
            "user_summary": str(r["user_summary"]),
            "detail": json.loads(str(r["detail_json"] or "{}")),
            "status": str(r["status"]),
        }
        for r in rows
    ]
    return JSONResponse({"ok": True, "count": len(data), "activity": data})
