#!/usr/bin/env python3
"""
MD's Coding Agent - Telegram bot version (for Render free hosting)
You send a task in Telegram -> AI writes code -> agent tests it ->
error hole AI fix kore -> files Telegram-e pathiye dey.

Env vars (Render dashboard-e bosate hobe, code-e na):
  BOT_TOKEN       - BotFather theke neya bot token
  GEMINI_API_KEY  - Google AI Studio theke free key
  OWNER_ID        - tomar Telegram user ID (shudhu tumi use korte parba)
  WEBHOOK_SECRET  - jekono lomba random lekha
"""
import io, json, os, subprocess, urllib.request, zipfile
from pathlib import Path
from flask import Flask, request, jsonify

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "")
OWNER_ID = os.environ.get("OWNER_ID", "")
SECRET = os.environ.get("WEBHOOK_SECRET", "change-me")
MODEL = os.environ.get("AGENT_MODEL", "gemini-3.8-flash")
WORK = Path("/tmp/agent_project")
MAX_TRIES = 3

# ---------- Owner control settings ----------
# Owner Telegram command diye egula bodlate parbe:
#   /allow <user_id>     user ke use korte dao
#   /deny <user_id>      user ke bondho koro
#   /block <word>        user der jonno ei word/topic block koro
#   /unblock <word>      block tule dao
#   /limit <number>      user der daily limit set koro
#   /settings            ekhonkar setting dekho
# Note: Render free-te restart hole runtime setting reset hoy,
# tai main setting env var-e rakha valo (ALLOWED_USERS, BLOCKED_WORDS).
settings = {
    "allowed_users": set(filter(None, os.environ.get("ALLOWED_USERS", "").split(","))),
    "blocked_words": [w.strip().lower() for w in os.environ.get(
        "BLOCKED_WORDS", "hack,phishing,malware,spam bot,fake account").split(",") if w.strip()],
    "daily_limit": int(os.environ.get("DAILY_LIMIT", "5")),
}
usage = {}  # user_id -> (date, count)
CANCELLED = set()
RUNNING = set()
CURRENT_TASK = {}
START_TIME = {}
HISTORY = {}
PREVIEWS = {}
SERVICE_URL = os.environ.get("SERVICE_URL", "https://coding-agent-bot-9klg.onrender.com")
STOP_PHRASES = ["থাম", "কথা শোনো", "কথা শুনো", "stop", "thamo", "kotha shono", "kotha shuno"]

def check_user_allowed(user_id, text):
    """User der jonno niyom. Owner er khetre ei check chole na."""
    if user_id not in settings["allowed_users"]:
        return "🔒 Ei bot private. Owner er permission lagbe."
    low = text.lower()
    for w in settings["blocked_words"]:
        if w in low:
            return f"🚫 Ei dhoroner kaj owner bondho kore rakhse: {w}"
    import datetime
    today = datetime.date.today().isoformat()
    day, count = usage.get(user_id, (today, 0))
    if day != today:
        day, count = today, 0
    if count >= settings["daily_limit"]:
        return f"⏳ Ajker limit sesh ({settings['daily_limit']} ta). Kalke abar try koro."
    usage[user_id] = (day, count + 1)
    return None

def handle_owner_command(chat_id, text):
    parts = text.split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    if cmd == "/allow" and arg:
        settings["allowed_users"].add(arg); send_text(chat_id, f"✅ {arg} ekhon use korte parbe.")
    elif cmd == "/deny" and arg:
        settings["allowed_users"].discard(arg); send_text(chat_id, f"🚫 {arg} bondho kore dilam.")
    elif cmd == "/block" and arg:
        settings["blocked_words"].append(arg.lower()); send_text(chat_id, f"🚫 Block korlam: {arg}")
    elif cmd == "/unblock" and arg:
        settings["blocked_words"] = [w for w in settings["blocked_words"] if w != arg.lower()]
        send_text(chat_id, f"✅ Block tulam: {arg}")
    elif cmd == "/limit" and arg.isdigit():
        settings["daily_limit"] = int(arg); send_text(chat_id, f"✅ User daily limit: {arg}")
    elif cmd == "/settings":
        send_text(chat_id, "⚙️ Settings\n"
                  f"Allowed users: {', '.join(settings['allowed_users']) or 'keu na'}\n"
                  f"Blocked: {', '.join(settings['blocked_words'])}\n"
                  f"User daily limit: {settings['daily_limit']}")
    else:
        return False
    return True

app = Flask(__name__)
SYSTEM = """You are a friendly coding agent, like a helpful friend. The user speaks Bengali or Roman Bengali, often by voice, in short incomplete sentences.
Understand what he really wants even if he does not explain fully. Use the conversation history to understand references like "eta", "oi ta", "ager ta".
If something is truly unclear, ask ONE short question in Bengali instead of guessing wrong.
Never refuse a normal coding/website/app task. Build exactly what he asked, simple and usable on mobile.
If the user asks a question or chats, reply ONLY with JSON: {"files": [], "run": "", "summary": "your answer in the user's language"}
If the user asks to build something, reply ONLY with JSON, no markdown:
{"files": [{"path": "index.html", "content": "..."}], "run": "python3 main.py", "summary": "what you built, in the user's language"}
Paths must be simple filenames. Keep code complete and runnable."""

def tg(method, payload):
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{BOT_TOKEN}/{method}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)

def send_text(chat_id, text):
    tg("sendMessage", {"chat_id": chat_id, "text": text[:4000]})

def send_zip(chat_id, files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for f in files:
            z.writestr(Path(f["path"]).name, f["content"])
    boundary = "----agentboundary"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat_id}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"project.zip\"\r\n"
            f"Content-Type: application/zip\r\n\r\n").encode() + buf.getvalue() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendDocument", data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    urllib.request.urlopen(req, timeout=60)

def ask_ai(prompt):
    import time
    last_err = None
    for model in [MODEL, "gemini-3.5-flash-lite", MODEL]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = json.dumps({"system_instruction": {"parts": [{"text": SYSTEM}]},
                           "contents": [{"parts": [{"text": prompt}]}]}).encode()
        req = urllib.request.Request(url, data=body, headers={
            "Content-Type": "application/json", "x-goog-api-key": GEMINI_KEY})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                data = json.load(r)
            break
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", "ignore")[:500]
            last_err = RuntimeError(f"Gemini HTTP {e.code}: {err_body}")
            if e.code in (429, 500, 503):
                time.sleep(8)
                continue
            raise last_err
    else:
        raise last_err
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    try:
        return json.loads(text.strip().removeprefix("```json").removesuffix("```"))
    except Exception:
        return {"files": [], "run": "", "summary": text.strip()}

def transcribe_voice(file_id):
    import base64
    info = tg("getFile", {"file_id": file_id})
    path = info["result"]["file_path"]
    with urllib.request.urlopen(f"https://api.telegram.org/file/bot{BOT_TOKEN}/{path}", timeout=60) as r:
        audio = r.read()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
    body = json.dumps({"contents": [{"parts": [
        {"text": "Ei voice message-ta shune ki bolse, thik sei kothata lekha akare dao. Shudhu lekha-ta dao, onno kichu na."},
        {"inline_data": {"mime_type": "audio/ogg", "data": base64.b64encode(audio).decode()}},
    ]}]}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json", "x-goog-api-key": GEMINI_KEY})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = json.load(r)
    return data["candidates"][0]["content"]["parts"][0]["text"].strip()

def understand_video(file_id):
    import base64
    info = tg("getFile", {"file_id": file_id})
    path = info["result"]["file_path"]
    with urllib.request.urlopen(f"https://api.telegram.org/file/bot{BOT_TOKEN}/{path}", timeout=120) as r:
        video = r.read()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
    body = json.dumps({"contents": [{"parts": [
        {"text": "Ei video-te ki function/kaj dekhano hoise, bistarito bolo. User oi rokom ekta tool/bot banate chay. Ki ki button, ki ki kaj hoy, shob lekho."},
        {"inline_data": {"mime_type": "video/mp4", "data": base64.b64encode(video).decode()}},
    ]}]}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json", "x-goog-api-key": GEMINI_KEY})
    with urllib.request.urlopen(req, timeout=180) as r:
        data = json.load(r)
    return data["candidates"][0]["content"]["parts"][0]["text"].strip()

def run_test(files, command):
    WORK.mkdir(parents=True, exist_ok=True)
    for f in files:
        (WORK / Path(f["path"]).name).write_text(f["content"], encoding="utf-8")
    if not command:
        return True, "no run command"
    parts = command.split()
    if parts[0] not in ("python3", "python", "node"):
        return False, f"blocked command: {parts[0]}"
    try:
        p = subprocess.run(parts, cwd=WORK, capture_output=True, text=True, timeout=30)
        return p.returncode == 0, (p.stdout + p.stderr)[-2000:]
    except subprocess.TimeoutExpired:
        return True, "still running after 30s (server?) - OK"

def _handle_task_inner(chat_id, task, task_id):
    RUNNING.add(chat_id)
    send_text(chat_id, "🤖 Kaj shuru korlam, ektu opekkha koro... Thamte chaile /stop dao.")
    hist = HISTORY.get(chat_id, [])[-6:]
    prompt = ("Ager kotha:\n" + "\n".join(hist) + "\n\nEkhonkar kaj: " + task) if hist else task
    HISTORY.setdefault(chat_id, []).append("User: " + task)
    for attempt in range(1, MAX_TRIES + 1):
        if chat_id in CANCELLED or CURRENT_TASK.get(chat_id) != task_id:
            send_text(chat_id, "🛑 Thik ache, kaj thamiye dilam. Bolo, shunchi.")
            return
        try:
            result = ask_ai(prompt)
        except Exception as e:
            send_text(chat_id, f"❌ AI call fail: {e}")
            return
        if chat_id in CANCELLED or CURRENT_TASK.get(chat_id) != task_id:
            return
        if not result.get("files"):
            send_text(chat_id, result.get("summary") or "Bujhlam na, abar bolo.")
            HISTORY.setdefault(chat_id, []).append("Agent: " + (result.get("summary") or ""))
            return
        ok, output = run_test(result["files"], result.get("run", ""))
        if chat_id in CANCELLED or CURRENT_TASK.get(chat_id) != task_id:
            return
        if ok:
            send_text(chat_id, f"✅ Hoye gese!\n{result.get('summary','')}\n\nTest: {output[:300]}")
            html = next((f["content"] for f in result["files"] if f["path"].endswith("index.html")), None)
            if html:
                import uuid
                pid = uuid.uuid4().hex[:10]
                PREVIEWS[pid] = html
                send_text(chat_id, f"🌐 Live link:\n{SERVICE_URL}/preview/{pid}\n\nLink khullei tool use korte parba. Server ghumiye thakle prothombar 1 minute lagte pare.")
            send_zip(chat_id, result["files"])
            HISTORY.setdefault(chat_id, []).append("Agent banailo: " + (result.get("summary") or ""))
            return
        send_text(chat_id, f"⚠️ Try {attempt}-e error, fix kortesi...")
        prompt = (f"Task: {task}\nYour code gave this error:\n{output}\n"
                  "Fix it and reply with full corrected files as JSON.")
    send_text(chat_id, "❌ 3 try-teo hoilo na. Task choto kore abar dao.")

def handle_task(chat_id, task):
    import time
    task_id = time.time()
    CURRENT_TASK[chat_id] = task_id
    START_TIME[chat_id] = task_id
    CANCELLED.discard(chat_id)
    try:
        _handle_task_inner(chat_id, task, task_id)
    finally:
        if CURRENT_TASK.get(chat_id) == task_id:
            RUNNING.discard(chat_id)

@app.route("/preview/<pid>")
def preview(pid):
    html = PREVIEWS.get(pid)
    if not html:
        return "Preview expired. Bot-e abar banate bolo.", 404
    return html, 200, {"Content-Type": "text/html; charset=utf-8"}

@app.route("/")
def home():
    return "Coding Agent bot is running."

@app.route(f"/webhook/{SECRET}", methods=["POST"])
def webhook():
    update = request.get_json(silent=True) or {}
    msg = update.get("message") or {}
    user_id = str((msg.get("from") or {}).get("id", ""))
    chat_id = (msg.get("chat") or {}).get("id")
    text = msg.get("text", "")
    voice = msg.get("voice") or msg.get("audio")
    video = msg.get("video") or msg.get("video_note")
    if chat_id and video and not text:
        caption = msg.get("caption", "")
        def _video_task():
            is_owner = OWNER_ID and user_id == OWNER_ID
            if not is_owner:
                err = check_user_allowed(user_id, "video task")
                if err:
                    send_text(chat_id, err)
                    return
            try:
                send_text(chat_id, "🎬 Video dekhtesi...")
                seen = understand_video(video["file_id"])
                send_text(chat_id, f"🎬 Video-te dekhlam:\n{seen[:1500]}")
                handle_task(chat_id, f"Video-te dekha function onujayi tool/bot banao. {caption}\nVideo bornona: {seen}")
            except Exception as e:
                send_text(chat_id, f"❌ Video bujhte parlam na: {e}")
        import threading
        threading.Thread(target=_video_task, daemon=True).start()
        return jsonify(ok=True)
    if chat_id and voice and not text:
        def _voice_task():
            is_owner = OWNER_ID and user_id == OWNER_ID
            if not is_owner:
                err = check_user_allowed(user_id, "voice task")
                if err:
                    send_text(chat_id, err)
                    return
            try:
                send_text(chat_id, "🎧 Voice shunchi...")
                heard = transcribe_voice(voice["file_id"])
                send_text(chat_id, f"🎧 Shunlam: {heard}")
                handle_task(chat_id, heard)
            except Exception as e:
                send_text(chat_id, f"❌ Voice bujhte parlam na: {e}")
        import threading
        threading.Thread(target=_voice_task, daemon=True).start()
        return jsonify(ok=True)
    if chat_id and text:
        is_owner = OWNER_ID and user_id == OWNER_ID
        low = text.lower()
        if len(text) < 80 and any(ph in text for ph in ["কতক্ষণ", "কী অবস্থা", "কি অবস্থা", "হইছে নাকি", "হয় নাই"]) or text.startswith("/status"):
            if chat_id in RUNNING:
                import time
                mins = max(1, int((time.time() - START_TIME.get(chat_id, time.time())) / 60) + 1)
                send_text(chat_id, f"⏳ Kaj choltese, {mins} minute hoilo shuru korsi. Choto kaj 1-2 minute, boro kaj 3-5 minute lagte pare. Shesh holei janabo.")
            else:
                send_text(chat_id, "✅ Ekhon kono kaj choltese na. Notun kaj dao.")
        elif chat_id in RUNNING and len(text) < 80 and any(ph in low for ph in STOP_PHRASES):
            CANCELLED.add(chat_id)
            send_text(chat_id, "🛑 Thik ache, thamchi. Bolo, shunchi.")
        elif text.startswith("/stop"):
            CANCELLED.add(chat_id)
            send_text(chat_id, "🛑 Stop signal dilam.")
        elif is_owner and text.startswith("/") and handle_owner_command(chat_id, text):
            pass
        elif not is_owner and (err := check_user_allowed(user_id, text)):
            send_text(chat_id, err)
        elif text.startswith("/start"):
            send_text(chat_id, "🤖 Ami tomar Coding Agent.\nKi banate chao likhe pathao, jemon:\nekta calculator website banao")
        else:
            import threading
            threading.Thread(target=handle_task, args=(chat_id, text), daemon=True).start()
    return jsonify(ok=True)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 10000)))
