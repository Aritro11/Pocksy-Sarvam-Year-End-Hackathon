"""Ask Pocksy — Shared text & voice Q&A with code-built answers and opt-in Bulbul audio playback."""

from __future__ import annotations

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.db import consume_sarvam_quota, get_active_display_lang, get_conn
from app.i18n import get_lang_spec, get_ui_strings
from app.routes.common import MAX_UPLOAD_BYTES, client_ip, get_session_profile, sarvam_configured, topbar, user_avatar_link
from app.sarvam_client import synthesize_speech_bulbul
from app.services import ask_pocksy, ask_pocksy_voice
from app.ui import SPEAKER_SVG, SPARKLE_SVG, e, render_page, render_sarvam_engine_strip

router = APIRouter()


def _render_ask_shell(
    profile,
    lang: str,
    ui: dict[str, str],
    *,
    question: str = "",
    answer: str = "",
    error: str = "",
    tools_used: list[str] | None = None,
) -> HTMLResponse:
    spec = get_lang_spec(lang)
    result_html = ""
    if error:
        result_html = f'<div class="warn-callout">{e(error)}</div>'
    elif answer:
        chips = "".join(f'<span class="pill ok">{e(t)}</span>' for t in (tools_used or []))
        tools_row = f'<div class="chip-row" style="margin-top:10px;">{chips}</div>' if chips else ""
        play_btn = (
            f'<div style="margin-top:10px;"><button type="button" id="askPlayBtn" class="btn-quiet">{SPEAKER_SVG}<span>Play answer</span></button>'
            '<div id="askAudioStatus" class="micro" style="margin-top:4px;"></div>'
            '<audio id="askAudioPlayer" style="display:none;width:100%;margin-top:6px;" controls></audio></div>'
            if spec.bulbul_supported
            else f'<div class="micro" style="margin-top:8px;">Audio reply is unavailable for {e(spec.name)}.</div>'
        )
        result_html = f"""
        <div class="chat-thread" id="askAnswerBox">
          <div class="bubble-user">{e(question)}</div>
          <div class="ask-answer">
            <div class="mono-label" style="color:var(--indigo-700);margin-bottom:6px;display:flex;align-items:center;gap:5px;"><span class="sparkle-ico">{SPARKLE_SVG}</span>Pocksy ledger reply</div>
            <div id="askAnswerText">{e(answer)}</div>
            {play_btn}
            {tools_row}
            <div class="micro" style="margin-top:8px;">Answer built from your ledger figures.</div>
          </div>
        </div>"""

    key_note = "" if sarvam_configured() else '<div class="warn-callout">Add SARVAM_API_KEY in .env.local to ask questions live.</div>'
    mic_svg = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="22"/></svg>'

    body = f"""
    {topbar(user_avatar_link(str(profile['user_name'])), display_lang=lang, next_url="/ask")}
    <div class="page-head">
      <h1>{e(ui['ask_title'])}</h1>
      <span class="pill">Read-only</span>
    </div>
    <div class="guide-line">{e(ui['ask_guide'])}</div>
    {key_note}

    <div class="ask-stage">
      <form action="/ask" method="post">
        <label for="askInput" class="mono-label" style="margin-bottom:6px;">Ask in any of 11 supported languages</label>
        <input id="askInput" type="text" name="question" value="{e(question)}" placeholder="{e(ui['ask_placeholder'])}" required>
        <div style="display:flex;gap:8px;margin-top:12px;">
          <button type="submit" class="btn-primary" style="flex:1;">{e(ui['ask_btn'])}</button>
          <button type="button" id="askMicBtn" class="btn-secondary" style="width:auto;padding:0 18px;" aria-label="Ask by voice">{mic_svg}<span id="askMicLabel">Voice</span></button>
        </div>
        <div id="askVoiceStatus" class="micro" style="margin-top:7px;"></div>
      </form>
    </div>

    <div id="askVoiceResult"></div>
    {result_html}

    <div class="section-head">
      <div class="section-title-wrap">
        <span class="section-index">01</span>
        <h2 class="section-title">Quick questions</h2>
      </div>
    </div>
    <div class="prompt-deck">
      <button type="button" class="prompt-card" data-q="How much is Safe today and why?">
        <span class="prompt-card-sub">Daily limit</span>
        <span class="prompt-card-title">Safe today breakdown</span>
      </button>
      <button type="button" class="prompt-card" data-q="Is mahine food pe kitna gaya?">
        <span class="prompt-card-sub">Hinglish</span>
        <span class="prompt-card-title">Is mahine food pe kitna gaya?</span>
      </button>
      <button type="button" class="prompt-card" data-q="What did I mark not worth it?">
        <span class="prompt-card-sub">Leaks</span>
        <span class="prompt-card-title">Not worth it summary</span>
      </button>
      <button type="button" class="prompt-card" data-q="2000 ke shoes le sakta hoon?">
        <span class="prompt-card-sub">Simulate</span>
        <span class="prompt-card-title">Impact of ₹2,000 shoes</span>
      </button>
      <button type="button" class="prompt-card span-2" data-q="List recurring spends and upcoming bills">
        <span class="prompt-card-sub">Bills &amp; recurring</span>
        <span class="prompt-card-title">Recurring spends and upcoming bills</span>
      </button>
    </div>

    {render_sarvam_engine_strip()}
    <div class="foot-note">Read-only answers filled from exact Python ledger tools.</div>
    """
    ask_js = """
    <script>
      document.querySelectorAll('[data-q]').forEach(btn => {
        btn.addEventListener('click', () => {
          const inp = document.getElementById('askInput');
          if (inp) { inp.value = btn.getAttribute('data-q'); inp.focus(); }
        });
      });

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

      const micBtn = document.getElementById('askMicBtn');
      const micLbl = document.getElementById('askMicLabel');
      const vStatus = document.getElementById('askVoiceStatus');
      const vRes = document.getElementById('askVoiceResult');
      if (micBtn && navigator.mediaDevices && window.MediaRecorder) {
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
                if (vStatus) vStatus.textContent = 'Checking your question...';
                const cleanType = (rec.mimeType || 'audio/webm').split(';')[0].trim() || 'audio/webm';
                const ext = cleanType.includes('mp4') ? 'm4a' : (cleanType.includes('ogg') ? 'ogg' : 'webm');
                const fd = new FormData();
                fd.append('audio', new Blob(chunks, { type: cleanType }), 'ask.' + ext);
                try {
                  const resp = await fetch('/ask/voice', { method: 'POST', body: fd });
                  const data = await resp.json();
                  if (!resp.ok || !data.ok) {
                    if (vStatus) vStatus.textContent = data.error || 'Voice question failed.';
                    return;
                  }
                  if (vStatus) vStatus.textContent = '';
                  const thread = document.createElement('div');
                  thread.className = 'chat-thread';
                  const qDiv = document.createElement('div');
                  qDiv.className = 'bubble-user';
                  qDiv.textContent = data.transcript || '';
                  const box = document.createElement('div');
                  box.className = 'ask-answer';
                  const aDiv = document.createElement('div');
                  aDiv.id = 'voiceAnswerText';
                  aDiv.textContent = data.answer || '';
                  box.appendChild(aDiv);
                  if (data.audio_supported) {
                    const wrap = document.createElement('div');
                    wrap.style.marginTop = '10px';
                    wrap.innerHTML = '<button type="button" id="voicePlayBtn" class="btn-quiet"><span>Play answer</span></button><div id="voiceAudioStatus" class="micro" style="margin-top:4px;"></div><audio id="voiceAudioPlayer" style="display:none;width:100%;margin-top:6px;" controls></audio>';
                    box.appendChild(wrap);
                  }
                  thread.appendChild(qDiv);
                  thread.appendChild(box);
                  vRes.innerHTML = '';
                  vRes.appendChild(thread);
                  bindPlayButton('voicePlayBtn', 'voiceAnswerText', 'voiceAudioStatus', 'voiceAudioPlayer');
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
        "Pocksy: Ask",
        body,
        active_tab="ask",
        page_class="ask",
        show_watermark=True,
        is_demo=bool(profile["is_demo"]),
        display_lang=lang,
        ui=ui,
        extra_script=ask_js,
    )


@router.get("/ask", response_class=HTMLResponse)
async def ask_page(request: Request) -> HTMLResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
    return _render_ask_shell(profile, lang, ui)


@router.post("/ask", response_class=HTMLResponse)
async def ask_submit(request: Request, question: str = Form(...)) -> HTMLResponse:
    with get_conn() as conn:
        token, profile = get_session_profile(conn, request)
        if profile is None:
            return RedirectResponse(url="/onboarding", status_code=303)
        lang = get_active_display_lang(conn, profile, session_token=token)
        ui = get_ui_strings(conn, lang)
        if not sarvam_configured():
            return _render_ask_shell(profile, lang, ui, question=question, error="SARVAM_API_KEY is not configured.")
        allowed, quota_err = consume_sarvam_quota(conn, client_ip(request), units=1)
        if not allowed:
            return _render_ask_shell(profile, lang, ui, question=question, error=quota_err)
        res = await ask_pocksy(conn, profile, question, display_lang=lang)
    if not res.get("ok"):
        return _render_ask_shell(profile, lang, ui, question=question, error=str(res.get("error") or "Could not answer."))
    return _render_ask_shell(
        profile,
        lang,
        ui,
        question=str(res.get("transcript") or question),
        answer=str(res.get("answer") or ""),
        tools_used=list(res.get("tools_used") or []),
    )


@router.post("/ask/voice")
async def ask_voice_submit(
    request: Request,
    audio: UploadFile = File(...),
    spoken_lang: str = Form(default="unknown"),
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
        res = await ask_pocksy_voice(
            conn,
            profile,
            audio_bytes,
            audio.filename or "ask.webm",
            audio.content_type or "audio/webm",
            display_lang=lang,
            spoken_lang=spoken_lang,
        )
    if not res.get("ok"):
        return JSONResponse({"ok": False, "error": str(res.get("error") or "Voice question failed.")}, status_code=502)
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
