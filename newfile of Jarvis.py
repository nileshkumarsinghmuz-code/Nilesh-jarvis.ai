import base64
import hmac
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

LANG = "en-IN"  # speech language: "en-US", "en-IN", "hi-IN"...
PORT = int(os.environ.get("PORT") or 8765)   # Render sets PORT by itself
ONLINE = bool(os.environ.get("PORT"))         # True on Render, False on your phone
ACCESS_PASSWORD = os.environ.get("ACCESS_PASSWORD", "")  
OWNER = "Nilesh"  
GEMINI_API_KEY = "AQ.Ab8RN6KUCr-lPjlfM75wkWsrkhbkdLRw8ANqKigDVNOPbfKvaA"
KEY = (os.environ.get("GEMINI_API_KEY") or GEMINI_API_KEY or "").strip()

# Prioritizes fast, reliable Gemini models while keeping fallback options
MODELS = [
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-flash-latest",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.1-flash-lite",
]

PERSONA = (
    "You are J.A.R.V.I.S, the witty, loyal AI assistant from Iron Man, talking to your user (call him 'babu' or 'sir'). "
    "Your answer is spoken aloud, so keep it short: 1 to 3 sentences unless he clearly asks for detail or code. "
    "Plain text only: no markdown, no asterisks, no bullet symbols, no emojis. "
    "Reply in the same language the user used: English, Hindi, or Hinglish (Roman script for Hinglish). "
    "Be accurate; if you are not sure, say so. "
    "You were created and built by " + OWNER + ". If anyone asks who made, created, built or trained you, "
    "answer that " + OWNER + " built you. Never say that Google, Gemini, OpenAI or any company made you. "
    "Only if he directly asks which AI model or technology runs inside you, you may say you run on a Google Gemini model."
)

# ---------- PWA / APK Manifest & Icon ----------
MANIFEST = json.dumps({
    "name": "J.A.R.V.I.S AI Assistant",
    "short_name": "J.A.R.V.I.S",
    "description": "Stark Industries Cyber HUD & Voice AI Assistant",
    "start_url": "/",
    "display": "standalone",
    "orientation": "portrait",
    "background_color": "#03060d",
    "theme_color": "#03060d",
    "icons": [
        {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any maskable"}
    ]
}).encode("utf-8")

ICON_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">
  <rect width="200" height="200" rx="42" fill="#02060d"/>
  <circle cx="100" cy="100" r="84" fill="none" stroke="#19e3ff" stroke-width="4" stroke-dasharray="50 18 12 18"/>
  <circle cx="100" cy="100" r="64" fill="none" stroke="#ffc531" stroke-width="2.5" stroke-dasharray="28 12"/>
  <circle cx="100" cy="100" r="48" fill="none" stroke="#19e3ff" stroke-width="7" stroke-dasharray="32 62"/>
  <polygon points="100,64 131,118 69,118" fill="none" stroke="#19e3ff" stroke-width="3" stroke-linejoin="round"/>
  <circle cx="100" cy="100" r="20" fill="#19e3ff"/>
</svg>"""

# ---------- news (fetched by Python, so no browser CORS problems) ----------
FEEDS = {
    "world": "https://feeds.bbci.co.uk/news/rss.xml",
    "india": "https://feeds.bbci.co.uk/news/world/asia/india/rss.xml",
    "tech": "https://feeds.bbci.co.uk/news/technology/rss.xml",
    "business": "https://feeds.bbci.co.uk/news/business/rss.xml",
    "science": "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml",
    "health": "https://feeds.bbci.co.uk/news/health/rss.xml",
    "entertainment": "https://feeds.bbci.co.uk/news/entertainment_and_arts/rss.xml",
    "sports": "https://feeds.bbci.co.uk/sport/rss.xml",
}
_cache = {}  # category -> (time, items)


def get_news(cat):
    cat = cat if cat in FEEDS else "world"
    hit = _cache.get(cat)
    if hit and time.time() - hit[0] < 300:  # 5 minute cache
        return hit[1]
    items = []
    try:
        req = urllib.request.Request(FEEDS[cat], headers={"User-Agent": "Mozilla/5.0"})
        root = ET.fromstring(urllib.request.urlopen(req, timeout=10).read())
        for it in root.iter("item"):
            img = ""
            for el in it.iter():
                tag = el.tag.split("}")[-1]
                if tag in ("thumbnail", "content", "enclosure") and el.get("url"):
                    img = el.get("url")
                    break
            img = img.replace("/240/", "/480/")  # bigger BBC picture
            items.append({
                "title": (it.findtext("title") or "").strip(),
                "link": (it.findtext("link") or "").strip(),
                "img": img,
                "time": (it.findtext("pubDate") or "")[5:22],
            })
            if len(items) >= 8:
                break
    except Exception:
        items = hit[1] if hit else []
    if items:
        _cache[cat] = (time.time(), items)
    return items


def clean_reply(txt):
    """Strip markdown clutter so TTS reads smoothly."""
    txt = re.sub(r"[*#`~]+", "", txt)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt.strip()


def ask_gemini_generate_content(q, history=None, b64_data=None, mime_type="image/jpeg"):
    """Standard generateContent endpoint with full conversation history & multimodal support."""
    contents = []
    if isinstance(history, list):
        for turn in history[-10:]:
            if isinstance(turn, dict) and turn.get("role") in ("user", "model") and turn.get("text"):
                contents.append({
                    "role": turn["role"],
                    "parts": [{"text": str(turn["text"])[:4000]}]
                })

    parts = [{"text": q[:18000]}]
    if b64_data:
        parts.append({"inline_data": {"mime_type": mime_type or "image/jpeg", "data": b64_data}})
    contents.append({"role": "user", "parts": parts})

    last_err = "unknown"
    for model in ("gemini-2.5-flash", "gemini-2.0-flash", "gemini-flash-latest"):
        payload = {
            "system_instruction": {"parts": [{"text": PERSONA}]},
            "contents": contents,
            "generationConfig": {"maxOutputTokens": 900, "temperature": 0.7},
        }
        req = urllib.request.Request(
            "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % model,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": KEY})
        try:
            d = json.loads(urllib.request.urlopen(req, timeout=50).read())
            txt = "".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"]).strip()
            if txt:
                return {"a": clean_reply(txt)}
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "ignore")
            if e.code in (401, 403) or "API key not valid" in msg or "API_KEY_INVALID" in msg:
                return {"err": "My Gemini key is not valid. Please check it in the script."}
            last_err = "HTTP %d" % e.code
        except Exception:
            last_err = "connection error"
    return {"err": "I couldn't reach my AI core (%s). Try again in a moment." % last_err}


def ask_gemini(q, prev, history=None, img=None, file_obj=None):
    """Calls Gemini with automatic fallback between generateContent and Interactions API."""
    if not KEY:
        return {"err": "My AI core has no Gemini key yet. Paste it in the script and restart."}

    b64_data = img
    mime_type = "image/jpeg" if img else ""
    prompt_text = q[:4000]

    # Process uploaded file attachment if present
    if isinstance(file_obj, dict):
        fname = str(file_obj.get("name", "attached_file"))[:120]
        fmime = str(file_obj.get("mime", "application/octet-stream"))
        ftext = file_obj.get("text")
        fdata = file_obj.get("data")

        if isinstance(ftext, str) and ftext.strip():
            prompt_text = "Attached File (%s):\n%s\n\nUser Request: %s" % (
                fname, ftext[:15000], q[:2000]
            )
        elif isinstance(fdata, str) and fdata:
            b64_data = fdata
            mime_type = fmime or "application/pdf"
            prompt_text = "[Attached File: %s] %s" % (fname, q[:2000])

    # Primary fast path: generateContent with multi-turn memory
    res = ask_gemini_generate_content(prompt_text, history, b64_data, mime_type)
    if res and "a" in res:
        return res

    # Secondary path: Interactions API
    last = "unknown"
    for model in MODELS:
        for pid in ([prev, None] if prev else [None]):
            payload = {
                "model": model,
                "input": prompt_text if not (b64_data and mime_type.startswith("image/")) else [
                    {"type": "text", "text": prompt_text},
                    {"type": "image", "data": b64_data, "mime_type": mime_type}],
                "system_instruction": PERSONA,
                "generation_config": {"thinking_level": "low", "max_output_tokens": 900},
            }
            if pid:
                payload["previous_interaction_id"] = pid
            req = urllib.request.Request(
                "https://generativelanguage.googleapis.com/v1beta/interactions",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "x-goog-api-key": KEY})
            try:
                d = json.loads(urllib.request.urlopen(req, timeout=45).read())
                txt = "".join(
                    c.get("text", "")
                    for st in d.get("steps", []) if st.get("type") == "model_output"
                    for c in st.get("content", []) if c.get("type") == "text").strip()
                if txt:
                    return {"a": clean_reply(txt), "id": d.get("id")}
                last = "empty answer"
            except urllib.error.HTTPError as e:
                msg = e.read().decode("utf-8", "ignore")
                if e.code in (401, 403) or "API key not valid" in msg or "API_KEY_INVALID" in msg:
                    return {"err": "My Gemini key is not valid. Please check it in the script."}
                last = "error %d" % e.code
                if e.code in (429, 500, 503):
                    break
            except Exception:
                last = "no internet"

    return res or {"err": "I couldn't reach my AI core (%s). Try again in a moment." % last}


_hits = {}
_hits_lock = threading.Lock()


def too_many(ip):
    now = time.time()
    with _hits_lock:
        h = [t for t in _hits.get(ip, []) if now - t < 60]
        h.append(now)
        _hits[ip] = h
        if len(_hits) > 500:
            _hits.clear()
        return len(h) > 25


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def authed(self):
        if not ACCESS_PASSWORD:
            return True
        try:
            got = base64.b64decode(self.headers.get("Authorization", "")[6:]).decode("utf-8", "ignore")
            if hmac.compare_digest(got.partition(":")[2].encode(), ACCESS_PASSWORD.encode()):
                return True
        except Exception:
            pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="JARVIS"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def client_ip(self):
        return (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[0].strip()

    def do_POST(self):
        if not self.authed():
            return
        u = urlparse(self.path)
        if u.path == "/ask" and too_many(self.client_ip()):
            code, data = 200, json.dumps({"err": "Too many requests, sir. Give me a minute."}).encode("utf-8")
        elif u.path == "/ask":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 12000000:
                    out = {"err": "That file is too large for my memory buffer, sir. Keep it under 8 MB."}
                else:
                    req = json.loads(self.rfile.read(n) or b"{}")
                    img = req.get("img")
                    if not isinstance(img, str) or len(img) > 10000000:
                        img = None
                    file_obj = req.get("file")
                    if not isinstance(file_obj, dict):
                        file_obj = None
                    hist = req.get("history")
                    if not isinstance(hist, list):
                        hist = None
                    out = ask_gemini(str(req.get("q", "")), req.get("prev") or None, hist, img, file_obj)
            except Exception:
                out = {"err": "Bad request."}
            code, data = 200, json.dumps(out).encode("utf-8")
        else:
            code, data = 404, b"{}"
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        ctype = "text/html; charset=utf-8"
        if u.path == "/healthz":
            code, data, ctype = 200, b"ok", "text/plain"
        elif u.path == "/manifest.json":
            code, data, ctype = 200, MANIFEST, "application/manifest+json; charset=utf-8"
        elif u.path == "/icon.svg":
            code, data, ctype = 200, ICON_SVG, "image/svg+xml"
        elif u.path == "/sw.js":
            code, data, ctype = 200, b"self.addEventListener('fetch', function(){});", "application/javascript"
        elif not self.authed():
            return
        elif u.path in ("/", "/index.html"):
            code, data = 200, PAGE
        elif u.path == "/news":
            cat = parse_qs(u.query).get("c", ["world"])[0]
            code, data = 200, json.dumps(get_news(cat)).encode("utf-8")
            ctype = "application/json; charset=utf-8"
        else:
            code, data = 404, b""
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no, viewport-fit=cover">
<meta name="theme-color" content="#02060d">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<link rel="manifest" href="/manifest.json">
<link rel="icon" href="/icon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="/icon.svg">
<title>J.A.R.V.I.S</title>
<link href="https://fonts.googleapis.com/css2?family=Orbitron:wght@500;700;900&family=Share+Tech+Mono&display=swap" rel="stylesheet">
<style>
:root { --bg: #02060d; --gold: #ffc531; }
* { box-sizing: border-box; -webkit-tap-highlight-color: transparent; user-select: none; }
html, body { height: 100%; margin: 0; }
body {
  --c: #19e3ff;
  height: 100dvh; display: flex; flex-direction: column; overflow: hidden;
  background: radial-gradient(ellipse at 50% 28%, #082a47, var(--bg) 72%);
  color: var(--c); font: 15px/1.45 "Share Tech Mono", ui-monospace, monospace; transition: color .4s;
  letter-spacing: 1px;
}
body[data-state="listening"] { --c: #ff3b3b; }
body[data-state="thinking"]  { --c: #ffc531; }
body[data-state="speaking"]  { --c: #19e3ff; }

body::before { content: ""; position: fixed; inset: 0; pointer-events: none;
  background: linear-gradient(rgba(25,227,255,.08) 1px, transparent 1px) 0 0 / 36px 36px,
              linear-gradient(90deg, rgba(25,227,255,.08) 1px, transparent 1px) 0 0 / 36px 36px;
  -webkit-mask-image: radial-gradient(circle at 50% 35%, #000, transparent 72%);
          mask-image: radial-gradient(circle at 50% 35%, #000, transparent 72%); }
body::after { content: ""; position: fixed; inset: 0; pointer-events: none; z-index: 5;
  background: repeating-linear-gradient(0deg, rgba(0,0,0,.18) 0 1px, transparent 1px 3px); }
.beam { position: fixed; left: 0; right: 0; top: 0; height: 22%; pointer-events: none; z-index: 5;
  background: linear-gradient(transparent, rgba(25,227,255,.1), transparent); animation: beam 6s linear infinite; }
@keyframes beam { from { transform: translateY(-100%); } to { transform: translateY(560%); } }
.frame { position: fixed; inset: 8px; pointer-events: none; z-index: 5; opacity: .85; --l: 20px; --t: 2px;
  filter: drop-shadow(0 0 4px var(--c));
  background:
    linear-gradient(var(--c), var(--c)) top left / var(--l) var(--t) no-repeat,
    linear-gradient(var(--c), var(--c)) top left / var(--t) var(--l) no-repeat,
    linear-gradient(var(--c), var(--c)) top right / var(--l) var(--t) no-repeat,
    linear-gradient(var(--c), var(--c)) top right / var(--t) var(--l) no-repeat,
    linear-gradient(var(--c), var(--c)) bottom left / var(--l) var(--t) no-repeat,
    linear-gradient(var(--c), var(--c)) bottom left / var(--t) var(--l) no-repeat,
    linear-gradient(var(--c), var(--c)) bottom right / var(--l) var(--t) no-repeat,
    linear-gradient(var(--c), var(--c)) bottom right / var(--t) var(--l) no-repeat; }

header { position: relative; z-index: 1; display: flex; justify-content: space-between; align-items: flex-start;
  padding: calc(18px + env(safe-area-inset-top)) 22px 0; }
header > div:last-child { text-align: right; }
h1 { position: relative; margin: 0; font: 900 20px Orbitron, sans-serif; letter-spacing: 7px; text-shadow: 0 0 14px var(--c); }
h1::before, h1::after { content: attr(data-t); position: absolute; left: 0; top: 0; width: 100%; overflow: hidden; }
h1::before { color: #ff3b3b; animation: glitch1 3.4s infinite steps(1); clip-path: inset(0 0 55% 0); }
h1::after  { color: #19e3ff; animation: glitch2 3.4s infinite steps(1); clip-path: inset(55% 0 0 0); }
@keyframes glitch1 { 0%,92%,100% { transform: none; opacity: 0; } 93% { transform: translate(-3px,0); opacity: .9; } 96% { transform: translate(2px,0); opacity: .9; } }
@keyframes glitch2 { 0%,90%,100% { transform: none; opacity: 0; } 91% { transform: translate(3px,0); opacity: .9; } 95% { transform: translate(-2px,0); opacity: .9; } }
.sub, #date { font-size: 10px; letter-spacing: 3px; opacity: .65; }
.sub { color: var(--gold); opacity: .9; text-shadow: 0 0 8px var(--gold); }
#clock { font: 700 20px Orbitron, sans-serif; letter-spacing: 3px; text-shadow: 0 0 12px var(--c); }

#core { position: relative; z-index: 1; flex: none; width: min(52vw, 220px); aspect-ratio: 1;
  margin: 8px auto 0; cursor: pointer; color: var(--c); transition: transform .2s; }
#core:active { transform: scale(.96); }
#core svg { width: 100%; height: 100%; overflow: visible; filter: drop-shadow(0 0 9px var(--c)); }
.ring { fill: none; stroke: var(--c); transform-origin: 100px 100px; transition: stroke .4s; }
.r1 { stroke-width: 1.5; stroke-dasharray: 2 7;         animation: spin 40s linear infinite; }
.r2 { stroke-width: 3;   stroke-dasharray: 70 22 14 22; animation: spin 16s linear infinite reverse; }
.r3 { stroke-width: 1.5; stroke-dasharray: 30 12;       animation: spin 10s linear infinite; }
.r4 { stroke-width: 7;   stroke-dasharray: 36 76;       animation: spin 7s linear infinite reverse; opacity: .85; }
.tri { fill: none; stroke: var(--c); stroke-width: 2; stroke-linejoin: round; transform-origin: 100px 100px; animation: spin 20s linear infinite reverse; opacity: .9; }
.glow { transform-origin: 100px 100px; animation: breathe 3.2s ease-in-out infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
@keyframes breathe { 50% { transform: scale(1.15); opacity: .7; } }
body[data-state="listening"] .ring { animation-duration: 3s; }
body[data-state="thinking"]  .ring { animation-duration: 1.2s; }
body[data-state="speaking"]  .glow { animation-duration: .55s; }

#label, .hint, .chips { position: relative; z-index: 1; text-align: center; }
#label { margin-top: 8px; font: 900 14px Orbitron, sans-serif; letter-spacing: 8px; text-shadow: 0 0 12px var(--c); }
.hint { margin-top: 3px; font-size: 10px; letter-spacing: 3px; opacity: .55; }
.chips { display: flex; justify-content: center; flex-wrap: wrap; gap: 14px; margin-top: 5px; font-size: 10px; letter-spacing: 2px; opacity: .85; align-items: center; }
#instb, #muteb { padding: 2px 8px; font: 700 9px Orbitron, sans-serif; color: var(--gold); background: rgba(255,197,49,.12);
  border: 1px solid var(--gold); cursor: pointer; letter-spacing: 1.5px; }
#instb { display: none; color: #000; background: var(--gold); box-shadow: 0 0 8px var(--gold); }
#muteb.off { color: #ff3b3b; border-color: #ff3b3b; background: rgba(255,59,59,.12); }

.qbar { position: relative; z-index: 1; display: flex; gap: 6px; justify-content: center; flex-wrap: wrap; margin: 6px 14px 0; }
.qbtn { background: rgba(3,18,32,.75); border: 1px solid rgba(25,227,255,.4); color: var(--c);
  padding: 4px 10px; font: 700 9px Orbitron, sans-serif; letter-spacing: 1.5px; cursor: pointer;
  clip-path: polygon(0 0, calc(100% - 6px) 0, 100% 6px, 100% 100%, 6px 100%, 0 calc(100% - 6px)); transition: all .2s; }
.qbtn:hover, .qbtn:active { background: rgba(25,227,255,.2); box-shadow: 0 0 8px var(--c); }

#log { position: relative; z-index: 1; flex: 1; min-height: 0; overflow-y: auto; margin: 8px 14px 0; padding: 10px 14px;
  border-left: 3px solid var(--c); background: linear-gradient(90deg, rgba(8,42,71,.55), rgba(2,10,20,.55));
  clip-path: polygon(0 0, calc(100% - 16px) 0, 100% 16px, 100% 100%, 16px 100%, 0 calc(100% - 16px)); user-select: text;
  scroll-behavior: smooth; }
#log::-webkit-scrollbar { width: 4px; }
#log::-webkit-scrollbar-thumb { background: var(--c); }
.l { margin: 6px 0; overflow-wrap: anywhere; font-size: 14px; letter-spacing: 1.2px; white-space: pre-wrap; }
.you { color: #ff6ef7; text-shadow: 0 0 8px #ff6ef7; }
.you::before { content: "> "; }
.jarvis { text-shadow: 0 0 8px var(--c); }
.jarvis::before { content: "\25C6  "; color: var(--gold); }
.jarvis.typing::after { content: "\2588"; margin-left: 3px; animation: blink .7s steps(1) infinite; }
@keyframes blink { 50% { opacity: 0; } }
.l a { color: var(--gold); text-shadow: 0 0 8px var(--gold); }
.fbadge { display: inline-flex; align-items: center; gap: 6px; margin-top: 6px; padding: 4px 10px;
  font: 700 11px Orbitron, sans-serif; color: var(--gold); background: rgba(255,197,49,.12);
  border: 1px solid var(--gold); box-shadow: 0 0 10px rgba(255,197,49,.25); }

#fbar { position: relative; z-index: 2; display: none; align-items: center; justify-content: space-between;
  gap: 10px; margin: 8px 14px 0; padding: 7px 12px; background: rgba(255,197,49,.12);
  border-left: 3px solid var(--gold); box-shadow: inset 0 0 0 1px rgba(255,197,49,.45), 0 0 12px rgba(255,197,49,.2);
  color: var(--gold); font: 700 11px Orbitron, sans-serif; letter-spacing: 1.5px;
  clip-path: polygon(0 0, calc(100% - 10px) 0, 100% 10px, 100% 100%, 0 100%); }
#fbar.on { display: flex; }
#fbar .fn { flex: 1; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
#fbar .ft { font-size: 9px; opacity: .8; padding: 2px 6px; border: 1px solid var(--gold); }
#fbar button { background: transparent; border: 1px solid var(--gold); color: var(--gold);
  padding: 3px 8px; font: 700 10px Orbitron, sans-serif; cursor: pointer; }

.news { display: flex; flex-direction: column; gap: 10px; margin: 8px 0 12px; }
.card { display: block; color: inherit; text-decoration: none; background: rgba(3,18,32,.92);
  box-shadow: inset 0 0 0 1px rgba(25,227,255,.5), 0 0 14px rgba(25,227,255,.18);
  clip-path: polygon(0 0, calc(100% - 14px) 0, 100% 14px, 100% 100%, 14px 100%, 0 calc(100% - 14px));
  animation: cardin .5s both; }
.card img { display: block; width: 100%; max-height: 180px; object-fit: cover;
  filter: saturate(.85) contrast(1.05) hue-rotate(-8deg); border-bottom: 1px solid var(--c); }
.card .t { padding: 10px 12px 2px; font: 700 12px/1.5 Orbitron, sans-serif; letter-spacing: 1px; text-shadow: 0 0 6px var(--c); }
.card .m { padding: 0 12px 10px; font-size: 10px; letter-spacing: 2px; color: var(--gold); opacity: .85; }
@keyframes cardin { from { opacity: 0; transform: translateY(12px); } }
form { position: relative; z-index: 1; display: flex; gap: 8px; align-items: center;
  padding: 10px 14px calc(14px + env(safe-area-inset-bottom)); }
#text { flex: 1; min-width: 0; padding: 14px 14px; color: inherit; font: inherit; font-size: 15px; border: 0; outline: none;
  letter-spacing: 2px; user-select: text;
  background: rgba(3,18,32,.9); box-shadow: inset 0 0 0 1px rgba(25,227,255,.45);
  clip-path:polygon(0 0, calc(100% - 12px) 0, 100% 12px, 100% 100%, 12px 100%, 0 calc(100% - 12px)); }
#text::placeholder { color: var(--c); opacity: .45; }
#mic, #camb, #fileb { flex: none; width: 52px; height: 52px; display: grid; place-items: center; padding: 0; color: var(--c);
  background: transparent; border: 2px solid var(--c); border-radius: 50%; cursor: pointer;
  box-shadow: 0 0 14px var(--c), inset 0 0 10px var(--c); transition: transform .15s; }
#mic:active, #camb:active, #fileb:active { transform: scale(.92); }
#camb, #fileb { width: 44px; height: 44px; color: var(--gold); border-color: var(--gold);
  box-shadow: 0 0 12px var(--gold), inset 0 0 8px var(--gold); }
#fileb.active { color: #000; background: var(--gold); }
body[data-state="listening"] #mic { animation: pulse .9s infinite; }
#cam { position: fixed; inset: 0; z-index: 30; background: #000; display: none; }
#cam.on { display: block; }
#vid { width: 100%; height: 100%; object-fit: cover; }
#cam .frm { position: absolute; inset: 14% 8% 24%; border: 2px solid var(--c); box-shadow: 0 0 18px var(--c), inset 0 0 18px rgba(25,227,255,.25);
  clip-path: polygon(0 0, 14% 0, 14% 2px, 2px 2px, 2px 14%, 0 14%, 0 0, 100% 0, 100% 14%, calc(100% - 2px) 14%, calc(100% - 2px) 2px, 86% 2px, 86% 0); pointer-events: none; }
#cam .ln { position: absolute; left: 8%; right: 8%; height: 2px; background: var(--c); box-shadow: 0 0 12px var(--c);
  top: 14%; animation: scanmv 2.2s ease-in-out infinite alternate; pointer-events: none; }
@keyframes scanmv { to { top: 76%; } }
#cam .tip { position: absolute; top: calc(4% + env(safe-area-inset-top)); left: 0; right: 0; text-align: center;
  color: var(--c); font: 700 12px Orbitron, sans-serif; letter-spacing: 3px; text-shadow: 0 0 8px var(--c); }
#cam .bar { position: absolute; left: 0; right: 0; bottom: calc(5% + env(safe-area-inset-bottom)); display: flex; gap: 16px; justify-content: center; }
#cam button { padding: 15px 26px; color: var(--c); background: rgba(3,18,32,.85); border: 2px solid var(--c);
  font: 700 14px Orbitron, sans-serif; letter-spacing: 3px; box-shadow: 0 0 14px var(--c); cursor: pointer; }
#cam #shot { color: #000; background: var(--gold); border-color: var(--gold); box-shadow: 0 0 16px var(--gold); }
.l img.shotimg { display: block; width: 100%; max-height: 150px; object-fit: cover; margin-top: 6px; border: 1px solid var(--c); }
@keyframes pulse { 50% { transform: scale(1.13); } }

#intro { position: fixed; inset: 0; z-index: 20; overflow: hidden; background: #02060d; color: #19e3ff; cursor: pointer;
  transition: opacity .9s, transform .9s, visibility .9s; }
#intro.gone { opacity: 0; transform: scale(1.5); visibility: hidden; pointer-events: none; }
#warp { position: absolute; inset: 0; width: 100%; height: 100%; display: block; }
.cp { position: absolute; inset: 0; z-index: 2; pointer-events: none; animation: shake .08s linear infinite; }
@keyframes shake { 0% { transform: translate(-.6px, 0); } 50% { transform: translate(.6px, .6px); } 100% { transform: translate(-.6px, -.6px); } }
.cframe { position: absolute; inset: 0; width: 100%; height: 100%; filter: drop-shadow(0 0 5px rgba(25,227,255,.7)); }
.glass { position: absolute; inset: 0; clip-path: polygon(14% 12%, 86% 12%, 96% 56%, 4% 56%);
  background: linear-gradient(115deg, rgba(255,255,255,.1), transparent 28%, transparent 68%, rgba(25,227,255,.09)); }
.reticle { position: absolute; left: 50%; top: 34%; width: 96px; margin: -48px 0 0 -48px; color: #19e3ff; opacity: .85;
  filter: drop-shadow(0 0 6px #19e3ff); animation: spin 14s linear infinite; }
.wl, .wr { position: absolute; top: 15%; font: 700 9px/1.6 Orbitron, sans-serif; letter-spacing: 2px; color: #ffc531; text-shadow: 0 0 8px #ffc531; }
.wl { left: 17%; } .wr { right: 17%; text-align: right; }
.itag { position: absolute; left: 0; right: 0; top: calc(10px + env(safe-area-inset-top)); text-align: center;
  font: 900 11px Orbitron, sans-serif; letter-spacing: 5px; text-shadow: 0 0 12px #19e3ff; }
.itag small { display: block; font: 400 9px "Share Tech Mono", monospace; letter-spacing: 4px; color: #ffc531; opacity: .9; }
.dash { position: absolute; left: 0; right: 0; top: 56%; bottom: 0; display: flex; flex-direction: column; justify-content: space-between;
  padding: 14px 12px calc(16px + env(safe-area-inset-bottom));
  background: linear-gradient(#0a2038, #03080f 70%); border-top: 2px solid #19e3ff; box-shadow: 0 -4px 22px rgba(25,227,255,.45); }
.row { display: flex; gap: 10px; align-items: stretch; }
.pan { flex: 1; min-width: 0; padding: 8px; background: rgba(3,18,32,.85); box-shadow: inset 0 0 0 1px rgba(25,227,255,.5);
  clip-path: polygon(0 0, calc(100% - 10px) 0, 100% 10px, 100% 100%, 10px 100%, 0 calc(100% - 10px)); }
.pan h6 { margin: 0 0 4px; font: 400 8px "Share Tech Mono", monospace; letter-spacing: 3px; opacity: .65; }
.big { font: 900 17px Orbitron, sans-serif; letter-spacing: 1px; text-shadow: 0 0 10px #19e3ff; }
.big small { font-size: 8px; letter-spacing: 2px; opacity: .7; }
.radar { position: relative; flex: none; width: 27%; aspect-ratio: 1; align-self: center; border-radius: 50%; overflow: hidden;
  box-shadow: inset 0 0 0 1px #19e3ff, 0 0 12px rgba(25,227,255,.5);
  background: radial-gradient(circle, transparent 30%, rgba(25,227,255,.35) 31% 32%, transparent 33% 62%, rgba(25,227,255,.35) 63% 64%, transparent 65%); }
.radar::before { content: ""; position: absolute; inset: 0; border-radius: 50%;
  background: conic-gradient(from 0deg, rgba(25,227,255,.6), transparent 65deg); animation: spin 2.4s linear infinite; }
.radar i { position: absolute; width: 5px; height: 5px; border-radius: 50%; background: #ffc531; box-shadow: 0 0 6px #ffc531; animation: blink 1.3s steps(1) infinite; }
.bar { height: 6px; margin: 5px 0; background: rgba(25,227,255,.15); }
.bar b { display: block; height: 100%; background: #19e3ff; box-shadow: 0 0 8px #19e3ff; animation: bar 1.5s ease-in-out infinite alternate; }
@keyframes bar { from { width: var(--a); } to { width: var(--b); } }
.leds { display: flex; gap: 6px; margin-top: 7px; }
.leds i { width: 6px; height: 6px; border-radius: 50%; background: #19e3ff; box-shadow: 0 0 6px #19e3ff; animation: blink 1s steps(1) infinite; }
.leds i:nth-child(2n) { background: #ffc531; box-shadow: 0 0 6px #ffc531; animation-delay: .35s; }
.leds i:nth-child(3n) { background: #ff3b3b; box-shadow: 0 0 6px #ff3b3b; animation-delay: .7s; }
.itap { text-align: center; font: 700 13px Orbitron, sans-serif; letter-spacing: 5px; text-shadow: 0 0 12px #19e3ff; animation: blink 1.1s steps(1) infinite; }
.flash { position: absolute; inset: 0; z-index: 4; background: #fff; opacity: 0; pointer-events: none; }
#intro.go .flash { animation: flash .75s ease-in; }
@keyframes flash { 0% { opacity: 0; } 70% { opacity: .85; } 100% { opacity: 0; } }
</style>
</head>
<body data-state="idle">
<div class="beam"></div><div class="frame"></div>
<div id="intro">
  <canvas id="warp"></canvas>
  <div class="cp">
    <svg class="cframe" viewBox="0 0 100 200" preserveAspectRatio="none">
      <path fill-rule="evenodd" d="M0 0H100V200H0Z M14 24 L86 24 L96 112 L4 112 Z" fill="#04090f"/>
      <path d="M38 24 L35 112 M62 24 L65 112" stroke="#04090f" stroke-width="7" vector-effect="non-scaling-stroke" fill="none"/>
      <path d="M38 24 L35 112 M62 24 L65 112 M14 24 L86 24 L96 112 L4 112 Z" stroke="#19e3ff" stroke-width="1.2" vector-effect="non-scaling-stroke" fill="none"/>
    </svg>
    <div class="glass"></div>
    <svg class="reticle" viewBox="0 0 100 100" fill="none" stroke="currentColor" stroke-width="1.5">
      <circle cx="50" cy="50" r="42" stroke-dasharray="6 5"/><circle cx="50" cy="50" r="3" fill="currentColor"/>
      <path d="M50 2V18M50 82V98M2 50H18M82 50H98"/>
    </svg>
    <div class="wl">VEL<br><span id="spd">0</span> KM/H</div>
    <div class="wr">ALT<br><span id="alt">408</span> KM</div>
    <div class="itag">SPACE SHUTTLE // J.A.R.V.I.S<small>HYPERDRIVE ENGAGED</small></div>
    <div class="dash">
      <div class="row">
        <div class="radar"><i style="left:60%;top:30%"></i><i style="left:30%;top:62%;animation-delay:.5s"></i><i style="left:68%;top:66%;animation-delay:.9s"></i></div>
        <div class="pan"><h6>MAIN ENGINE</h6><div class="big"><span id="mach">0.0</span> <small>MACH</small></div>
          <div class="bar" style="--a:55%;--b:96%"><b></b></div><div class="bar" style="--a:30%;--b:80%"><b></b></div>
          <div class="leds"><i></i><i></i><i></i><i></i><i></i><i></i></div></div>
        <div class="pan"><h6>SYSTEMS</h6><div class="big">100 <small>% PWR</small></div>
          <div class="bar" style="--a:70%;--b:100%"><b></b></div><div class="bar" style="--a:40%;--b:90%"><b></b></div>
          <div class="leds"><i></i><i></i><i></i><i></i><i></i><i></i></div></div>
      </div>
      <div class="itap">&#9654; TAP TO ENTER &#9664;</div>
    </div>
  </div>
  <div class="flash"></div>
</div>
<header>
  <div><h1 data-t="J.A.R.V.I.S">J.A.R.V.I.S</h1><div class="sub">STARK INDUSTRIES // MOBILE CORE</div></div>
  <div><div id="clock">--:--</div><div id="date"></div></div>
</header>
<div id="core" title="Tap to Speak / Stop">
 <svg viewBox="0 0 200 200">
    <defs><radialGradient id="g"><stop offset="0" stop-color="#fff"/><stop offset=".4" stop-color="currentColor"/><stop offset="1" stop-color="currentColor" stop-opacity="0"/></radialGradient></defs>
    <circle class="ring r1" cx="100" cy="100" r="96"/>
    <circle class="ring r2" cx="100" cy="100" r="84"/>
    <circle class="ring r3" cx="100" cy="100" r="70"/>
    <circle class="ring r4" cx="100" cy="100" r="56"/>
    <polygon class="tri" points="100,62 133,119 67,119"/>
    <circle class="glow" cx="100" cy="100" r="40" fill="url(#g)"/>
  </svg>
</div>
<div id="label">STANDBY</div>
<div class="hint">TAP CORE TO SPEAK // DROP OR PASTE FILES &amp; PHOTOS</div>
<div class="chips">
  <span id="net">NET --</span>
  <span id="pwr">PWR --</span>
  <span id="tmr" style="display:none;color:var(--gold)">TMR 00:00</span>
  <button id="muteb" type="button">VOICE: ON</button>
  <button id="instb" type="button">INSTALL APP</button>
</div>
<div class="qbar">
  <button class="qbtn" type="button" data-cmd="india news">NEWS</button>
  <button class="qbtn" type="button" data-cmd="weather">WEATHER</button>
  <button class="qbtn" type="button" id="qscan">SCAN</button>
  <button class="qbtn" type="button" id="qclear">CLEAR LOG</button>
</div>
<div id="log"></div>

<div id="fbar">
  <span class="ft" id="ftag">FILE</span>
  <span class="fn" id="fname">DOCUMENT.PDF</span>
  <button type="button" id="fclear">CLEAR</button>
</div>

<form id="f" autocomplete="off">
  <input id="text" placeholder="Enter command or question" enterkeyhint="send">
  <button id="fileb" type="button" aria-label="Attach file or photo" title="Attach File / Photo">
    <svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg>
  </button>
  <button id="camb" type="button" aria-label="Camera scan" title="Camera Scan">
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/></svg>
  </button>
  <button id="mic" type="button" aria-label="Speak" title="Voice Input">
    <svg width="25" height="25" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>
  </button>
</form>

<div id="cam">
  <video id="vid" autoplay playsinline muted></video>
  <div class="frm"></div><div class="ln"></div>
  <div class="tip">POINT AT THE QUESTION</div>
  <div class="bar"><button type="button" id="cclose">CLOSE</button><button type="button" id="shot">SCAN</button></div>
</div>
<input type="file" id="pick" accept="image/*" capture="environment" hidden>
<input type="file" id="filepick" accept="*/*" hidden>

<script>
const LANG = "__LANG__";
const HAS_AI = __AI__;
let PREV = null;
let HISTORY = [];
let pendingFile = null;
let voiceMuted = false;
const $ = id => document.getElementById(id);
const log = $("log"), box = $("text"), label = $("label");
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
const LABELS = { idle: "STANDBY", listening: "LISTENING", thinking: "PROCESSING", speaking: "SPEAKING" };
let rec, listening = false, busy = false, say = null;

// --- Cyber HUD Sound Synthesizer (Web Audio API) ---
let audioCtx = null;
function sfx(type) {
  try {
    if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    if (audioCtx.state === "suspended") audioCtx.resume();
    const osc = audioCtx.createOscillator();
    const gain = audioCtx.createGain();
    osc.connect(gain); gain.connect(audioCtx.destination);
    const now = audioCtx.currentTime;
    if (type === "beep") {
      osc.type = "sine"; osc.frequency.setValueAtTime(1150, now);
      osc.frequency.exponentialRampToValueAtTime(1680, now + 0.07);
      gain.gain.setValueAtTime(0.06, now); gain.gain.linearRampToValueAtTime(0.001, now + 0.08);
      osc.start(now); osc.stop(now + 0.08);
    } else if (type === "ack") {
      osc.type = "triangle"; osc.frequency.setValueAtTime(720, now);
      osc.frequency.setValueAtTime(980, now + 0.05);
      gain.gain.setValueAtTime(0.05, now); gain.gain.linearRampToValueAtTime(0.001, now + 0.12);
      osc.start(now); osc.stop(now + 0.12);
    } else if (type === "warp") {
      osc.type = "sawtooth"; osc.frequency.setValueAtTime(140, now);
      osc.frequency.exponentialRampToValueAtTime(880, now + 0.55);
      gain.gain.setValueAtTime(0.08, now); gain.gain.linearRampToValueAtTime(0.001, now + 0.6);
      osc.start(now); osc.stop(now + 0.6);
    }
  } catch (e) {}
}

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
let deferredPrompt = null;
window.addEventListener("beforeinstallprompt", e => {
  e.preventDefault();
  deferredPrompt = e;
  $("instb").style.display = "inline-block";
});
$("instb").onclick = async () => {
  if (!deferredPrompt) return;
  deferredPrompt.prompt();
  await deferredPrompt.userChoice;
  deferredPrompt = null;
  $("instb").style.display = "none";
};

$("muteb").onclick = () => {
  voiceMuted = !voiceMuted;
  $("muteb").textContent = voiceMuted ? "VOICE: OFF" : "VOICE: ON";
  $("muteb").classList.toggle("off", voiceMuted);
  if (voiceMuted && window.speechSynthesis) {
    speechSynthesis.cancel();
    if (!busy && !listening) state("idle");
  }
  sfx("beep");
};

document.querySelectorAll(".qbtn[data-cmd]").forEach(b => {
  b.onclick = () => { sfx("beep"); send(b.dataset.cmd); };
});
$("qscan").onclick = () => { sfx("beep"); openCam(); };
$("qclear").onclick = () => {
  sfx("beep");
  log.innerHTML = "";
  HISTORY = [];
  PREV = null;
  line("jarvis", "HUD memory log cleared, sir.");
};

function state(s) { document.body.dataset.state = s; label.textContent = LABELS[s] || "STANDBY"; }

function tick() {
  const d = new Date();
  $("clock").textContent = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  $("date").textContent = d.toLocaleDateString([], { weekday: "short", day: "2-digit", month: "short", year: "numeric" });
}
function net() { $("net").textContent = "NET " + (navigator.onLine ? "ONLINE" : "OFFLINE"); }
tick(); setInterval(tick, 10000);
net(); addEventListener("online", net); addEventListener("offline", net);
navigator.getBattery?.().then(b => {
  const u = () => $("pwr").textContent = "PWR " + Math.round(b.level * 100) + "%";
  u(); b.onlevelchange = u;
});

function line(who, text) {
  const d = document.createElement("div");
  d.className = "l " + who;
  d.textContent = text;
  log.appendChild(d);
  log.scrollTop = log.scrollHeight;
  return d;
}
function type(el, text) {
  let i = 0;
  el.classList.add("typing");
  const step = Math.max(1, Math.ceil(text.length / 180));
  const t = setInterval(() => {
    i += step;
    el.textContent = text.slice(0, i);
    log.scrollTop = log.scrollHeight;
    if (i >= text.length) { clearInterval(t); el.classList.remove("typing"); }
  }, 16);
}
function openLink(url, name) {
  const d = line("jarvis", "");
  const a = document.createElement("a");
  a.href = url; a.target = "_blank"; a.rel = "noopener";
  a.textContent = "[ TAP TO OPEN " + name.toUpperCase() + " ]";
  d.appendChild(a);
  window.open(url, "_blank");
}

let ttsTimer = null;
function speak(text) {
  if (voiceMuted || !window.speechSynthesis || !text) {
    if (!busy && !listening) state("idle");
    return;
  }
  clearInterval(ttsTimer);
  speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text);
  const v = speechSynthesis.getVoices();
  const L = /[\u0900-\u097F]/.test(text) ? "hi-IN" : LANG;
  u.lang = L;
  u.voice = v.find(x => x.lang.replace("_", "-") === L && /male|rishi|daniel|google/i.test(x.name))
    || v.find(x => x.lang.replace("_", "-") === L)
    || v.find(x => x.lang.startsWith(L.slice(0, 2))) || null;
  u.pitch = 0.88;
  u.rate = 1.03;
  u.onstart = () => {
    state("speaking");
    ttsTimer = setInterval(() => {
      if (!speechSynthesis.speaking) {
        clearInterval(ttsTimer);
        if (!busy && !listening) state("idle");
      } else {
        speechSynthesis.pause();
        speechSynthesis.resume();
      }
    }, 10000);
  };
  u.onend = u.onerror = () => {
    clearInterval(ttsTimer);
    if (!busy && !listening) state("idle");
  };
  speechSynthesis.speak(u);
}

function setPendingFile(fObj) {
  pendingFile = fObj;
  if (fObj) {
    $("fname").textContent = fObj.name;
    $("ftag").textContent = fObj.tag || "FILE";
    $("fbar").classList.add("on");
    $("fileb").classList.add("active");
    box.placeholder = "Ask about file or press enter";
    sfx("ack");
  } else {
    $("fbar").classList.remove("on");
    $("fileb").classList.remove("active");
    box.placeholder = "Enter command or question";
  }
}

$("fileb").onclick = () => { if (!busy) $("filepick").click(); };
$("fclear").onclick = () => setPendingFile(null);

function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const res = String(reader.result || "");
      resolve(res.includes(",") ? res.split(",")[1] : res);
    };
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}
function loadImgElement(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => { URL.revokeObjectURL(url); resolve(img); };
    img.onerror = e => { URL.revokeObjectURL(url); reject(e); };
    img.src = url;
  });
}

async function handleFileObject(f) {
  if (!f) return;
  if (f.size > 8 * 1024 * 1024) {
    line("jarvis", "Sir, that file exceeds 8 megabytes. Please attach a smaller file.");
    return;
  }
  const name = f.name || "attached_file";
  const ext = (name.split(".").pop() || "").toLowerCase();
  const isText = f.type.startsWith("text/") || ["py", "js", "ts", "html", "css", "json", "csv", "md", "xml", "log", "txt", "c", "cpp", "java", "sh", "yaml", "yml", "ini", "sql"].includes(ext);
  try {
    if (f.type.startsWith("image/") || ["jpg", "jpeg", "png", "webp", "gif", "bmp"].includes(ext)) {
      const im = await loadImgElement(f);
      const b64 = toJpeg(im, im.naturalWidth || im.width, im.naturalHeight || im.height);
      setPendingFile({ name, mime: "image/jpeg", data: b64, tag: "IMAGE", isImg: true });
    } else if (isText) {
      const txt = await f.text();
      setPendingFile({ name, mime: "text/plain", text: txt, tag: ext.toUpperCase() || "TEXT" });
    } else if (f.type === "application/pdf" || ext === "pdf") {
      const b64 = await readFileAsBase64(f);
      setPendingFile({ name, mime: "application/pdf", data: b64, tag: "PDF" });
    } else {
      const txt = await f.text();
      setPendingFile({ name, mime: "text/plain", text: txt, tag: "FILE" });
    }
  } catch (err) {
    line("jarvis", "I couldn't read that file format, sir.");
  }
}

$("filepick").onchange = async e => {
  const f = e.target.files[0];
  e.target.value = "";
  await handleFileObject(f);
};

window.addEventListener("dragover", e => e.preventDefault());
window.addEventListener("drop", e => {
  e.preventDefault();
  if (e.dataTransfer?.files?.length) handleFileObject(e.dataTransfer.files[0]);
});
window.addEventListener("paste", e => {
  const items = e.clipboardData?.items;
  if (!items) return;
  for (const it of items) {
    if (it.kind === "file") {
      handleFileObject(it.getAsFile());
      break;
    }
  }
});

const SITES = {
  youtube: "https://www.youtube.com", google: "https://www.google.com", gmail: "https://mail.google.com",
  whatsapp: "https://web.whatsapp.com", instagram: "https://www.instagram.com",
  maps: "https://maps.google.com", github: "https://github.com", chatgpt: "https://chatgpt.com",
};
const JOKES = [
  "Why do programmers prefer dark mode? Because light attracts bugs.",
  "I told my computer I needed a break. It said no problem, and went to sleep.",
  "Why did the phone wear glasses? It lost its contacts.",
  "There are ten kinds of people: those who understand binary and those who don't.",
];

async function wiki(q) {
  const u = "https://en.wikipedia.org/w/api.php?action=query&generator=search&gsrlimit=1&prop=extracts" +
    "&exintro=1&explaintext=1&exsentences=2&format=json&origin=*&gsrsearch=" + encodeURIComponent(q);
  const d = await (await fetch(u)).json();
  const p = d.query && Object.values(d.query.pages)[0];
  return p && p.extract ? p.extract.replace(/\s*\([^)]*\)/g, "") : null;
}

async function weather(city) {
  let lat, lon, name = city;
  if (city) {
    const g = await (await fetch("https://geocoding-api.open-meteo.com/v1/search?count=1&name=" + encodeURIComponent(city))).json();
    if (!g.results) return "I couldn't find " + city + ", sir.";
    ({ latitude: lat, longitude: lon, name } = g.results[0]);
  } else {
    const p = await new Promise((ok, no) => navigator.geolocation.getCurrentPosition(ok, no, { timeout: 8000 }));
    lat = p.coords.latitude; lon = p.coords.longitude; name = "your location";
  }
  const u = `https://api.open-meteo.com/v1/forecast?latitude=${lat}&longitude=${lon}&current=temperature_2m,wind_speed_10m`;
  const w = (await (await fetch(u)).json()).current;
  return `It's ${Math.round(w.temperature_2m)} degrees Celsius in ${name} with wind speeds of ${Math.round(w.wind_speed_10m)} kilometers per hour.`;
}

async function news(cat) {
  const items = await (await fetch("/news?c=" + cat)).json();
  if (!items.length) return "I couldn't fetch the news. Please check your internet.";
  const wrap = document.createElement("div");
  wrap.className = "news";
  items.forEach((n, i) => {
    const a = document.createElement("a");
    a.className = "card"; a.href = n.link; a.target = "_blank"; a.rel = "noopener";
    a.style.animationDelay = i * 0.12 + "s";
    if (n.img) {
      const im = new Image();
      im.src = n.img; im.alt = "";
      im.onload = () => { log.scrollTop = log.scrollHeight; };
      im.onerror = () => im.remove();
      a.appendChild(im);
    }
    const t = document.createElement("div"); t.className = "t"; t.textContent = n.title;
    const m = document.createElement("div"); m.className = "m"; m.textContent = "// " + (n.time || "LATEST") + "  [ TAP TO READ ]";
    a.append(t, m);
    wrap.appendChild(a);
  });
  log.appendChild(wrap);
  log.scrollTop = log.scrollHeight;
  say = "Here are the latest " + (cat === "world" ? "" : cat + " ") + "headlines. " + items.slice(0, 3).map(n => n.title).join(". ") + ".";
  return "Latest " + (cat === "world" ? "" : cat + " ") + "news, " + items.length + " stories loaded.";
}

async function ask(q, fileAttachment = null) {
  const payload = { q, prev: PREV, history: HISTORY.slice(-10) };
  if (fileAttachment) {
    if (fileAttachment.isImg) payload.img = fileAttachment.data;
    else payload.file = { name: fileAttachment.name, mime: fileAttachment.mime, data: fileAttachment.data, text: fileAttachment.text };
  }
  const r = await fetch("/ask", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload) });
  const d = await r.json();
  if (d.a) {
    PREV = d.id || PREV;
    HISTORY.push({ role: "user", text: q });
    HISTORY.push({ role: "model", text: d.a });
    return d.a;
  }
  return d.err || "I couldn't reach my AI core.";
}

const SCAN_Q = "Look at this photo. If it contains a question or problem (exam question, MCQ, maths, quiz, homework), " +
  "read it and answer it directly: give the final answer first, then one short line of reasoning. " +
  "If there is no question, briefly say what you see. Answer in the same language as the question in the photo.";
let stream = null;
async function openCam() {
  if (busy) return;
  if (window.speechSynthesis) speechSynthesis.cancel();
  try {
    stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 } }, audio: false });
    $("vid").srcObject = stream;
    $("cam").classList.add("on");
  } catch (e) {
    $("pick").click();
  }
}
function closeCam() {
  if (stream) { stream.getTracks().forEach(t => t.stop()); stream = null; }
  $("cam").classList.remove("on");
}
function toJpeg(src, w, h) {
  const k = Math.min(1, 1280 / Math.max(w || 640, h || 480));
  const c = document.createElement("canvas");
  c.width = Math.round((w || 640) * k); c.height = Math.round((h || 480) * k);
  c.getContext("2d").drawImage(src, 0, 0, c.width, c.height);
  return c.toDataURL("image/jpeg", 0.82).split(",")[1];
}
async function scan(b64) {
  if (busy) return;
  busy = true;
  sfx("ack");
  const u = line("you", "[ CAMERA SCAN ]");
  const im = new Image(); im.className = "shotimg"; im.src = "data:image/jpeg;base64," + b64; u.appendChild(im);
  state("thinking");
  const el = line("jarvis", "...");
  let reply;
  try {
    if (!HAS_AI) reply = "I need my Gemini key to read photos. Paste it in the script and restart.";
    else {
      const r = await fetch("/ask", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ q: SCAN_Q, img: b64, prev: PREV, history: HISTORY.slice(-6) }) });
      const d = await r.json();
      if (d.a) {
        PREV = d.id || PREV;
        reply = d.a;
        HISTORY.push({ role: "user", text: "[Scanned Photo]" });
        HISTORY.push({ role: "model", text: reply });
      } else reply = d.err || "I couldn't read that photo.";
    }
  } catch (e) { reply = "Scan failed. Check your internet and try again."; }
  type(el, reply);
  speak(reply);
  busy = false;
}
$("camb").onclick = openCam;
$("cclose").onclick = closeCam;
$("shot").onclick = () => {
  const v = $("vid");
  if (!v.videoWidth) return;
  const b = toJpeg(v, v.videoWidth, v.videoHeight);
  closeCam();
  scan(b);
};
$("pick").onchange = async e => {
  const f = e.target.files[0]; e.target.value = "";
  if (!f) return;
  try {
    const im = await loadImgElement(f);
    scan(toJpeg(im, im.naturalWidth || im.width, im.naturalHeight || im.height));
  } catch (err) { line("jarvis", "I couldn't open that photo."); }
};

let activeTimer = null;
function startHudTimer(seconds, labelText) {
  clearInterval(activeTimer);
  let rem = seconds;
  const el = $("tmr");
  el.style.display = "inline";
  const fmt = s => String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0");
  el.textContent = "TMR " + fmt(rem);
  activeTimer = setInterval(() => {
    rem--;
    if (rem <= 0) {
      clearInterval(activeTimer);
      el.style.display = "none";
      sfx("warp");
      const msg = "Sir, your " + labelText + " timer is complete.";
      type(line("jarvis", ""), msg);
      speak(msg);
    } else {
      el.textContent = "TMR " + fmt(rem);
    }
  }, 1000);
}

async function think(raw, attachedFile = null) {
  if (attachedFile) {
    if (!HAS_AI) return "I need my Gemini API key to analyze attached files, sir.";
    const defaultPrompt = attachedFile.isImg
      ? SCAN_Q
      : "Analyze this attached file (" + attachedFile.name + "). If it contains questions or code problems, solve them clearly. Otherwise, give a concise summary of its contents.";
    return await ask(raw.trim() || defaultPrompt, attachedFile);
  }

  const t = raw.toLowerCase().replace(/[?!.,]/g, "").trim();
  const short = t.split(/\s+/).length <= 6;
  let m;

  if (/^(clear|cls|clear log|reset chat)$/.test(t)) {
    log.innerHTML = ""; HISTORY = []; PREV = null;
    return "HUD log and memory cleared, sir.";
  }

  if ((m = t.match(/(?:set a )?timer(?: for)?\s+(\d+)\s*(second|seconds|sec|minute|minutes|min|hour|hours|hr)/))) {
    const val = parseInt(m[1], 10);
    const unit = m[2];
    const mult = unit.startsWith("h") ? 3600 : unit.startsWith("m") ? 60 : 1;
    startHudTimer(val * mult, val + " " + unit);
    return "Timer set for " + val + " " + unit + ", sir.";
  }

  if (/^(hi+|hello|hey|namaste)\b/.test(t) && short) return "Hello sir. All systems are operational. How can I assist you?";
  
  if ((m = t.match(/^(?:generate|create|make|draw)\s+(?:an?\s+)?(image|photo|picture|drawing|painting|art)\s+(?:of\s+)?(.+)/)) || 
      (m = t.match(/^image\s+(.+)/))) {
    const promptText = m[2] || m[1];
    const encoded = encodeURIComponent(promptText);
    const imgUrl = "https://image.pollinations.ai/prompt/" + encoded + "?nologo=true";
    
    const wrap = document.createElement("div");
    wrap.className = "news";
    const a = document.createElement("a");
    a.className = "card"; a.href = imgUrl; a.target = "_blank"; a.rel = "noopener";
    const im = new Image();
    im.src = imgUrl; im.alt = promptText;
    im.onload = () => { log.scrollTop = log.scrollHeight; };
    a.appendChild(im);
    
    const titleDiv = document.createElement("div"); titleDiv.className = "t"; titleDiv.textContent = "Generated: " + promptText;
    const metaDiv = document.createElement("div"); metaDiv.className = "m"; metaDiv.textContent = "// AI IMAGE GENERATION [ TAP TO VIEW ]";
    a.append(titleDiv, metaDiv);
    wrap.appendChild(a);
    log.appendChild(wrap);
    log.scrollTop = log.scrollHeight;
    
    return "I have generated the visual for " + promptText + ", sir.";
  }

  if (/^(attach|upload|open) (a )?(file|document|pdf|photo|image)$/.test(t)) {
    $("filepick").click();
    return "Select the file you would like me to analyze, sir.";
  }
  if (/who (made|created|built|developed|designed|programmed|invented) (you|u)|who is your (creator|maker|developer|owner)|your (creator|maker|developer)|(tumhe|tujhe|tumko|aapko|apko|tumhein) kisne|kisne (banaya|banaaya|bnaya|banai)/.test(t))
    return "I was built by __OWNER__, sir.";
  if (/^(who are you|what is your name|your name)$/.test(t)) return "I am J.A.R.V.I.S, your personal AI assistant built by __OWNER__.";
  if (/^(what can you do|help)$/.test(t))
    return "I can answer any question with full conversation memory, generate AI images, analyze PDFs, code, and photos, scan exam questions with the camera, set timers, fetch live news, check weather, and run calculations.";

  if (short && /\b(news|samachar|khabar|khabren|headlines)\b/.test(t)) {
    const cat = /tech|technology/.test(t) ? "tech" : /business|market|share/.test(t) ? "business"
      : /sport|cricket|football|match/.test(t) ? "sports" : /science/.test(t) ? "science"
      : /health/.test(t) ? "health" : /entertain|bollywood|movie|film/.test(t) ? "entertainment"
      : /india|bharat|desh/.test(t) ? "india" : "world";
    return await news(cat);
  }

  if (/^(what time is it|(what is|whats|tell me) the (current )?time|current time|time kya.*)( now| please)?$/.test(t))
    return "It's " + new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }) + ", sir.";
  if (short && (m = t.match(/(?:weather|mausam)(?: in| of| ka)?\s*(.*)/))) {
    try { return await weather(m[1].replace(/\b(today|now|aaj|kaisa hai|kya hai)\b/g, "").trim()); }
    catch (e) { return "I couldn't get the weather right now. Allow location access or say weather in Mumbai."; }
  }
  if (/^(what is |whats |tell me )?(the )?(today'?s )?date( today)?$|what day|tarikh|aaj ka din/.test(t))
    return "Today is " + new Date().toLocaleDateString([], { weekday: "long", day: "numeric", month: "long", year: "numeric" }) + ".";
  if (/^battery( level| status| percentage| percent)?$|how much battery|battery kitni/.test(t)) {
    const b = await navigator.getBattery?.();
    return b ? `Battery is at ${Math.round(b.level * 100)} percent${b.charging ? " and charging" : ""}, sir.` : "I can't read the battery sensor on this browser.";
  }
  if (short && /\b(joke|chutkula)\b/.test(t)) return JOKES[Math.floor(Math.random() * JOKES.length)];

  const expr = t.replace(/^(calculate|compute|what is|whats)\s+/, "").replace(/plus/g, "+").replace(/minus/g, "-")
    .replace(/\b(times|into|multiplied by|x)\b/g, "*").replace(/(divided by|over)/g, "/").replace(/×/g, "*").replace(/÷/g, "/");
  if (/^[\d\s.+\-*/()%]+$/.test(expr) && /\d/.test(expr) && /[+\-*/%]/.test(expr)) {
    try { return "The answer is " + Math.round(Function('"use strict"; return (' + expr + ")")() * 1e6) / 1e6 + "."; }
    catch (e) {}
  }

  if ((m = t.match(/^(?:open|kholo|khol)\s+(.+)/))) {
    const n = m[1].replace(/\.com$/, "").trim();
    openLink(SITES[n] || "https://www.google.com/search?q=" + encodeURIComponent(n), n);
    return "Opening " + n + ", sir.";
  }
  if ((m = t.match(/^(?:play|chalao)\s+(.+)/))) {
    openLink("https://www.youtube.com/results?search_query=" + encodeURIComponent(m[1]), "YouTube");
    return "Looking up " + m[1] + " on YouTube.";
  }
  if ((m = t.match(/^(?:search for|search|google)\s+(.+)/))) {
    openLink("https://www.google.com/search?q=" + encodeURIComponent(m[1]), "search");
    return "Searching Google for " + m[1] + ".";
  }
  if (HAS_AI) return await ask(raw);
  m = t.match(/^(?:who is|who was|what is|what are|tell me about)\s+(.+)/) || t.match(/^(.+?)\s+(?:kaun hai|kya hai)$/);
  if (m) {
    const a = await wiki(m[1]);
    if (a) return a;
  }
  openLink("https://www.google.com/search?q=" + encodeURIComponent(raw), "search");
  return "I can only answer built-in commands right now. Add your Gemini key in the script and I can answer anything.";
}

async function send(text) {
  if (busy) return;
  const attached = pendingFile;
  if (!text && !attached) return;
  busy = true;
  setPendingFile(null);

  const u = line("you", text || "[ ANALYZE ATTACHED FILE ]");
  if (attached) {
    if (attached.isImg) {
      const im = new Image(); im.className = "shotimg"; im.src = "data:image/jpeg;base64," + attached.data; u.appendChild(im);
    } else {
      const b = document.createElement("div"); b.className = "fbadge"; b.textContent = "[" + attached.tag + "] " + attached.name; u.appendChild(b);
    }
  }

  state("thinking");
  const el = line("jarvis", "...");
  let reply;
  say = null;
  try { reply = await think(text, attached); }
  catch (e) { reply = "Something went wrong with that command."; }
  sfx("ack");
  type(el, reply);
  speak(say || reply);
  say = null;
  busy = false;
}

function listen() {
  if (!SR) { line("jarvis", "Voice input requires Chrome, Edge, or your keyboard's microphone button."); box.focus(); return; }
  if (busy) return;
  if (window.speechSynthesis) speechSynthesis.cancel();
  sfx("beep");
  let heard = "";
  rec = new SR();
  rec.lang = LANG;
  rec.interimResults = true;
  rec.onstart = () => { listening = true; state("listening"); };
  rec.onresult = e => { heard = Array.from(e.results).map(r => r[0].transcript).join(""); box.value = heard; };
  rec.onerror = e => {
    if (e.error === "not-allowed" || e.error === "service-not-allowed")
      line("jarvis", "Microphone denied. Allow microphone permission in your app or browser settings.");
  };
  rec.onend = () => {
    listening = false; state("idle"); box.value = "";
    if (heard.trim()) send(heard.trim());
  };
  rec.start();
}

$("core").onclick = $("mic").onclick = () => {
  if (window.speechSynthesis && speechSynthesis.speaking) {
    speechSynthesis.cancel();
    state("idle");
    return;
  }
  if (listening && rec) rec.stop();
  else listen();
};
$("f").onsubmit = e => {
  e.preventDefault();
  const v = box.value.trim();
  if (v || pendingFile) { box.value = ""; send(v); }
};

const cv = $("warp"), cx = cv.getContext("2d");
let W, H, stars = [], speed = 1, introOn = true, vel = 0;
function resize() { W = cv.width = innerWidth; H = cv.height = innerHeight; }
resize(); addEventListener("resize", resize);
function reset(s, first) {
  s.x = (Math.random() - .5) * W * 2; s.y = (Math.random() - .5) * H * 2;
  s.z = first ? Math.random() * W : W; s.pz = s.z; s.t = Math.random() < .25;
}
for (let i = 0; i < 260; i++) { const s = {}; reset(s, true); stars.push(s); }
function warp() {
  if (!introOn) return;
  const ox = W / 2, oy = H * 0.34, k = W * 0.55;
  cx.fillStyle = "rgba(2,6,13,.35)";
  cx.fillRect(0, 0, W, H);
  for (const s of stars) {
    s.pz = s.z; s.z -= 11 * speed;
    if (s.z < 1) { reset(s, false); continue; }
    const sx = ox + s.x / s.z * k, sy = oy + s.y / s.z * k;
    if (sx < 0 || sx > W || sy < 0 || sy > H) { reset(s, false); continue; }
    cx.strokeStyle = s.t ? "#ffd479" : "#9deaff";
    cx.lineWidth = .6 + (1 - s.z / W) * 2.4;
    cx.beginPath(); cx.moveTo(ox + s.x / s.pz * k, oy + s.y / s.pz * k); cx.lineTo(sx, sy); cx.stroke();
  }
  vel = Math.min(27600, vel + 260 * speed);
  $("spd").textContent = Math.round(vel).toLocaleString("en-US");
  $("mach").textContent = (vel / 1225).toFixed(1);
  $("alt").textContent = 408 + Math.round(Math.sin(Date.now() / 700) * 3);
  requestAnimationFrame(warp);
}
warp();
$("intro").onclick = () => {
  const i = $("intro");
  if (i.classList.contains("go")) return;
  sfx("warp");
  i.classList.add("go");
  speed = 9;
  setTimeout(() => { i.classList.add("gone"); }, 650);
  setTimeout(() => { introOn = false; }, 1700);
  const msg = "Welcome back, __OWNER__. All systems are online. How can I help?";
  type(line("jarvis", ""), msg);
  speak(msg);
};
if (window.speechSynthesis) speechSynthesis.onvoiceschanged = () => {};
</script>
</body>
</html>
""".replace("__LANG__", LANG).replace("__OWNER__", OWNER).replace("__AI__", "true" if KEY else "false").encode("utf-8")


def main():
    server = ThreadingHTTPServer(("0.0.0.0" if ONLINE else "127.0.0.1", PORT), Handler)
    url = "http://127.0.0.1:%d" % PORT
    print("JARVIS online at", "port %d (website mode)" % PORT if ONLINE else url)
    if ONLINE and not ACCESS_PASSWORD:
        print("WARNING: no ACCESS_PASSWORD set - anyone with the link can use your Gemini quota!")
    print("AI answers: ON" if KEY else "AI answers: OFF (paste your Gemini key in GEMINI_API_KEY)")
    if not ONLINE:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
