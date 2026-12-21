import os, tempfile, subprocess, threading, logging, requests
from flask import Flask, request, jsonify

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bot")
app = Flask(__name__)

TOKEN = os.environ["BOT_TOKEN"]
BASE = f"https://api.telegram.org/bot{TOKEN}"
FILE_BASE = f"https://api.telegram.org/file/bot{TOKEN}"
PUBLIC_URL = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")
MAX_INPUT = 19 * 1024 * 1024
MAX_OUTPUT = 49 * 1024 * 1024
MAX_SECONDS = int(os.environ.get("MAX_SECONDS", "180"))

def tg(method, data=None, files=None, timeout=60):
    response = requests.post(f"{BASE}/{method}", data=data, files=files, timeout=timeout)
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(payload.get("description", "Telegram API error"))
    return payload["result"]

def send_text(chat_id, text):
    tg("sendMessage", {"chat_id": chat_id, "text": text})

def process_video(chat_id, file_id):
    with tempfile.TemporaryDirectory() as work:
        try:
            meta = tg("getFile", {"file_id": file_id})
            download = requests.get(f"{FILE_BASE}/{meta['file_path']}", stream=True, timeout=120)
            download.raise_for_status()
            src = os.path.join(work, "input")
            total = 0
            with open(src, "wb") as f:
                for chunk in download.iter_content(262144):
                    if not chunk: continue
                    total += len(chunk)
                    if total > MAX_INPUT:
                        send_text(chat_id, "حجم فایل از سقف آزمایشی (حدود ۱۹ مگابایت) بیشتر است.")
                        return
                    f.write(chunk)

            out = os.path.join(work, "compressed.mp4")
            cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                   "-i", src, "-t", str(MAX_SECONDS),
                   "-vf", "scale='min(1280,iw)':-2",
                   "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                   "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", out]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
            if result.returncode or not os.path.exists(out):
                log.error("ffmpeg: %s", result.stderr[-1500:])
                send_text(chat_id, "فشرده‌سازی ناموفق بود؛ ممکن است منابع سرور کافی نباشد.")
                return
            if os.path.getsize(out) > MAX_OUTPUT:
                send_text(chat_id, "حجم خروجی هنوز برای ارسال تلگرام زیاد است؛ ویدئوی کوتاه‌تری بفرست.")
                return
            with open(out, "rb") as f:
                tg("sendDocument", {"chat_id": chat_id, "caption": "نسخه فشرده‌شده (MP4)"},
                   files={"document": ("compressed.mp4", f, "video/mp4")}, timeout=180)
        except subprocess.TimeoutExpired:
            send_text(chat_id, "پردازش بیش از حد طول کشید. لطفاً ویدئوی کوتاه‌تری بفرست.")
        except Exception:
            log.exception("processing error")
            try: send_text(chat_id, "خطایی در دریافت یا پردازش فایل رخ داد.")
            except Exception: pass

def handle_update(update):
    msg = update.get("message") or {}
    if not msg: return
    chat_id = msg["chat"]["id"]
    if msg.get("text", "").startswith("/start"):
        send_text(chat_id, "سلام! ویدئوی خود را بفرست تا به MP4 فشرده تبدیل کنم. نسخه آزمایشی: فایل حداکثر حدود ۱۹ مگابایت و مدت حداکثر ۳ دقیقه.")
        return
    media = msg.get("video") or msg.get("document")
    if not media:
        send_text(chat_id, "لطفاً یک فایل ویدئویی بفرست.")
        return
    mime = media.get("mime_type", "")
    name = media.get("file_name", "").lower()
    if msg.get("document") and not (mime.startswith("video/") or name.endswith((".mp4", ".mov", ".mkv", ".webm"))):
        send_text(chat_id, "این فایل ویدئویی به نظر نمی‌رسد.")
        return
    if media.get("file_size", 0) > MAX_INPUT:
        send_text(chat_id, "حجم فایل بیشتر از سقف آزمایشی (۱۹ مگابایت) است.")
        return
    send_text(chat_id, "ویدئو دریافت شد؛ فشرده‌سازی شروع شد.")
    threading.Thread(target=process_video, args=(chat_id, media["file_id"]), daemon=True).start()

@app.get("/")
def health():
    return "Telegram video compressor is running.", 200

@app.post("/telegram-webhook")
def webhook():
    if WEBHOOK_SECRET and request.headers.get("X-Telegram-Bot-Api-Secret-Token") != WEBHOOK_SECRET:
        return "forbidden", 403
    update = request.get_json(silent=True) or {}
    threading.Thread(target=handle_update, args=(update,), daemon=True).start()
    return jsonify(ok=True)

if __name__ == "__main__":
    if PUBLIC_URL:
        params = {"url": PUBLIC_URL + "/telegram-webhook"}
        if WEBHOOK_SECRET: params["secret_token"] = WEBHOOK_SECRET
        try: tg("setWebhook", params)
        except Exception: log.exception("Webhook setup failed")
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "10000")))
