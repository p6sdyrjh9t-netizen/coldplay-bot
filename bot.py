#!/usr/bin/env python3
"""
Coldplay Ticket Watcher - bot Telegram
Surveille toutes les ~10 minutes les actus, Ticketmaster FR/ES/IT et coldplay.com/tour
et envoie des alertes URGENT sur Telegram.
"""
import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
import time
import unicodedata
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import feedparser
import requests
from bs4 import BeautifulSoup

# --------------------------------------------------------------------------- config
STATE_FILE = os.environ.get("STATE_FILE", "state.json")
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TG_CHATS = [c.strip() for c in os.environ.get("TELEGRAM_CHAT_ID", "").split(",") if c.strip()]
TM_KEY = os.environ.get("TICKETMASTER_API_KEY", "").strip()
DRY_RUN = "--dry-run" in sys.argv or os.environ.get("DRY_RUN") == "1"
TZ = ZoneInfo("Europe/Paris")
UA = {"User-Agent": "Mozilla/5.0 (compatible; ColdplayWatcher/1.0; personal alert bot)"}

ARTIST = "coldplay"
COUNTRIES = {"FR": "🇫🇷 France", "ES": "🇪🇸 Espagne", "IT": "🇮🇹 Italie"}

NEWS_FEEDS = [
    ("fr", "FR", "fr", "Coldplay (concert OR tournée OR billets OR billetterie OR prévente)"),
    ("es", "ES", "es", "Coldplay (concierto OR gira OR entradas OR preventa)"),
    ("it", "IT", "it", "Coldplay (concerto OR tour OR biglietti OR prevendita)"),
    ("en", "GB", "en-GB", "Coldplay (tour OR tickets OR presale) 2027"),
]

WATCH_PAGES = [("Site officiel Coldplay - Tour", "https://www.coldplay.com/tour/")]
for _u in os.environ.get("EXTRA_WATCH_URLS", "").split(","):
    if _u.strip():
        WATCH_PAGES.append((_u.strip(), _u.strip()))

SALE_WORDS = [
    "mise en vente", "en vente", "billetterie ouverte", "ouverture de la billetterie",
    "billets disponibles", "prevente", "pre-vente", "achetez vos billets", "comment acheter",
    "comment avoir des billets", "ou acheter",
    "a la venta", "venta de entradas", "preventa", "entradas disponibles", "como comprar",
    "donde comprar",
    "in vendita", "prevendita", "prevendite", "biglietti disponibili", "come acquistare",
    "dove comprare", "vendita biglietti",
    "on sale", "presale", "pre-sale", "tickets available", "how to get tickets",
    "how to buy", "ticket sale", "general sale",
]
PLACE_WORDS = [
    "france", "paris", "stade de france", "lyon", "decines", "groupama", "marseille", "velodrome",
    "lille", "nice", "bordeaux", "nantes", "toulouse",
    "espagne", "espana", "spain", "madrid", "barcelona", "barcelone", "bernabeu", "metropolitano",
    "montjuic", "estadi olimpic", "sevilla", "seville", "valencia", "bilbao", "malaga",
    "italie", "italia", "italy", "milano", "milan", "san siro", "roma", "rome", "olimpico",
    "napoli", "naples", "torino", "turin", "bologna", "firenze", "reggio emilia", "udine",
    "europe", "europa", "european", "europeen", "europeenne", "europea", "europei",
]
ANNOUNCE_WORDS = ["annonc", "anunci", "annunc", "announc", "confirm", "dates", "fechas", "date ", "2027"]
EXCLUDE_WORDS = ["tribute", "hommage", "tributo", "candlelight", "cover band", "ultimate coldplay",
                 "coldplace", "symphonic", "orchestra", "orchestre", "by candle", "a la bougie"]


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", s).strip()


def key(*parts) -> str:
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def fmt_dt(iso: str) -> str:
    if not iso:
        return "?"
    try:
        d = dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(TZ)
        jours = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]
        return f"{jours[d.weekday()]} {d:%d/%m/%Y à %Hh%M} (heure de Paris)"
    except Exception:
        return iso


def esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


def load_state() -> dict:
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)


def tg_call(method: str, payload: dict) -> dict:
    r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/{method}", data=payload, timeout=20)
    data = r.json()
    if not data.get("ok"):
        print(f"[telegram] {method} error: {data}", file=sys.stderr)
    return data


def send(text: str, buttons=None, urgent: bool = False) -> None:
    text = text[:4000]
    if DRY_RUN or not TG_TOKEN or not TG_CHATS:
        print("=" * 60)
        print(text)
        for label, url in buttons or []:
            print(f"  [{label}] -> {url}")
        return
    for chat in TG_CHATS:
        payload = {"chat_id": chat, "text": text, "parse_mode": "HTML",
                   "disable_web_page_preview": "true" if not urgent else "false"}
        if buttons:
            payload["reply_markup"] = json.dumps(
                {"inline_keyboard": [[{"text": l, "url": u}] for l, u in buttons[:8]]})
        res = tg_call("sendMessage", payload)
        if urgent and res.get("ok"):
            try:
                tg_call("pinChatMessage", {"chat_id": chat,
                                           "message_id": res["result"]["message_id"],
                                           "disable_notification": "false"})
            except Exception:
                pass
        time.sleep(1.1)


def classify(title: str):
    t = norm(title)
    if ARTIST not in t or any(w in t for w in EXCLUDE_WORDS):
        return None
    if any(w in t for w in SALE_WORDS):
        return "urgent"
    if any(w in t for w in PLACE_WORDS) and any(w in t for w in ANNOUNCE_WORDS):
        return "announce"
    if any(w in t for w in PLACE_WORDS) or "2027" in t:
        return "announce"
    return "info"


def fetch_news():
    items = []
    for lang, gl, hl, q in NEWS_FEEDS:
        url = (f"https://news.google.com/rss/search?q={quote_plus(q + ' when:3d')}"
               f"&hl={hl}&gl={gl}&ceid={gl}:{lang}")
        resp = requests.get(url, headers=UA, timeout=20)
        resp.raise_for_status()
        feed = feedparser.parse(resp.content)
        for e in feed.entries:
            title = e.get("title", "")
            source = ""
            if " - " in title:
                title, source = title.rsplit(" - ", 1)
            items.append({"title": title.strip(), "source": source.strip(), "link": e.get("link", ""),
                          "lang": lang, "published": e.get("published", "")})
    return items


def check_news(state: dict, first_run: bool):
    seen = state.setdefault("news_seen", {})
    urgent, announce, info = [], [], []
    for it in fetch_news():
        k = key(norm(it["title"])[:90])
        if k in seen:
            continue
        seen[k] = now_utc().isoformat()
        level = classify(it["title"])
        if level is None or first_run:
            continue
        {"urgent": urgent, "announce": announce, "info": info}[level].append(it)

    flag = {"fr": "🇫🇷", "es": "🇪🇸", "it": "🇮🇹", "en": "🇬🇧"}
    for it in urgent:
        send(f"🚨🚨 <b>URGENT – COLDPLAY BILLETS</b> 🚨🚨\n\n"
             f"{flag.get(it['lang'], '')} <b>{esc(it['title'])}</b>\n<i>{esc(it['source'])}</i>\n\n"
             f"👉 Ouvre l'article pour la date et l'heure exactes de la vente.",
             buttons=[("📰 Lire l'article", it["link"])], urgent=True)
    for it in announce:
        send(f"📅 <b>ANNONCE COLDPLAY</b>\n\n{flag.get(it['lang'], '')} {esc(it['title'])}\n"
             f"<i>{esc(it['source'])}</i>", buttons=[("📰 Lire", it["link"])])
    if info:
        lines = [f"{flag.get(i['lang'], '')} <a href=\"{esc(i['link'])}\">{esc(i['title'])}</a>"
                 f" <i>({esc(i['source'])})</i>" for i in info[:10]]
        send("📰 <b>Actus Coldplay</b>\n\n" + "\n\n".join(lines))
    stats = state.setdefault("stats", {})
    stats["news"] = stats.get("news", 0) + len(urgent + announce + info)

    limit = (now_utc() - dt.timedelta(days=45)).isoformat()
    state["news_seen"] = {k: v for k, v in seen.items() if v >= limit}


def is_real_coldplay(ev: dict) -> bool:
    name = norm(ev.get("name", ""))
    if any(w in name for w in EXCLUDE_WORDS):
        return False
    attractions = ev.get("_embedded", {}).get("attractions", [])
    if attractions:
        return any(norm(a.get("name", "")) == ARTIST for a in attractions)
    return name.startswith(ARTIST)


def tm_events(cc: str):
    r = requests.get("https://app.ticketmaster.com/discovery/v2/events.json",
                     params={"apikey": TM_KEY, "keyword": "Coldplay", "countryCode": cc,
                             "size": 100, "sort": "date,asc"}, headers=UA, timeout=20)
    r.raise_for_status()
    return [e for e in r.json().get("_embedded", {}).get("events", []) if is_real_coldplay(e)]


def describe_event(ev: dict, cc: str) -> str:
    venue = (ev.get("_embedded", {}).get("venues") or [{}])[0]
    start = ev.get("dates", {}).get("start", {})
    when = start.get("dateTime") or start.get("localDate", "")
    lines = [f"🎤 <b>{esc(ev.get('name'))}</b>",
             f"📍 {esc(venue.get('name', '?'))}, {esc(venue.get('city', {}).get('name', '?'))} ({COUNTRIES[cc]})",
             f"🗓 Concert : {fmt_dt(when) if 'T' in when else esc(when)}"]
    sales = ev.get("sales", {})
    for p in sales.get("presales", []) or []:
        lines.append(f"🔑 {esc(p.get('name', 'Prévente'))} : {fmt_dt(p.get('startDateTime'))}")
    pub = sales.get("public", {})
    if pub.get("startDateTime") and not pub.get("startTBD"):
        lines.append(f"🎟 Vente grand public : {fmt_dt(pub.get('startDateTime'))}")
    lines.append(f"Statut : {esc(ev.get('dates', {}).get('status', {}).get('code', '?'))}")
    return "\n".join(lines)


def sale_windows(ev: dict):
    sales = ev.get("sales", {})
    out = []
    for p in sales.get("presales", []) or []:
        if p.get("startDateTime"):
            out.append((p.get("name", "Prévente"), p["startDateTime"], p.get("endDateTime")))
    pub = sales.get("public", {})
    if pub.get("startDateTime") and not pub.get("startTBD"):
        out.append(("Vente grand public", pub["startDateTime"], pub.get("endDateTime")))
    return out


def check_ticketmaster(state: dict, first_run: bool):
    if not TM_KEY:
        return
    known = state.setdefault("tm_events", {})
    now = now_utc()
    for cc in COUNTRIES:
        for ev in tm_events(cc):
            eid, url = ev["id"], ev.get("url", "")
            status = ev.get("dates", {}).get("status", {}).get("code", "")
            rec = known.get(eid)
            if rec is None:
                known[eid] = rec = {"status": status, "sent": []}
                if not first_run or status == "onsale":
                    head = ("🚨🚨 <b>URGENT – BILLETS COLDPLAY EN VENTE</b> 🚨🚨" if status == "onsale"
                            else "🚨 <b>URGENT – NOUVELLE DATE COLDPLAY SUR TICKETMASTER</b>")
                    send(f"{head}\n\n{describe_event(ev, cc)}\n\n"
                         f"👉 Connecte-toi / crée ton compte Ticketmaster maintenant pour être prêt.",
                         buttons=[("🎟 ACHETER / VOIR LES BILLETS", url)], urgent=True)
            elif rec["status"] != status:
                if status == "onsale":
                    send(f"🚨🚨 <b>URGENT – LA VENTE EST OUVERTE</b> 🚨🚨\n\n{describe_event(ev, cc)}",
                         buttons=[("🎟 ACHETER MAINTENANT", url)], urgent=True)
                elif status in ("cancelled", "rescheduled", "postponed"):
                    send(f"⚠️ <b>Changement : {esc(status)}</b>\n\n{describe_event(ev, cc)}",
                         buttons=[("Voir", url)])
                rec["status"] = status

            for name, start_iso, end_iso in sale_windows(ev):
                try:
                    start = dt.datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
                except ValueError:
                    continue
                end = None
                if end_iso:
                    try:
                        end = dt.datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
                    except ValueError:
                        pass
                delta = start - now
                base = key(eid, name, start_iso)
                stage = None
                if delta <= dt.timedelta(0) and (end is None or now < end) and -delta < dt.timedelta(hours=6):
                    stage = "open"
                elif dt.timedelta(0) < delta <= dt.timedelta(minutes=75):
                    stage = "1h"
                elif dt.timedelta(0) < delta <= dt.timedelta(hours=24):
                    stage = "24h"
                if not stage or f"{base}:{stage}" in rec["sent"]:
                    continue
                order = ["24h", "1h", "open"]
                for s in order[: order.index(stage) + 1]:
                    rec["sent"].append(f"{base}:{s}")
                msg = {
                    "24h": f"⏰ <b>RAPPEL : {esc(name)} dans moins de 24 h</b>",
                    "1h": f"🚨 <b>URGENT : {esc(name)} dans moins d'1 heure !</b>\nConnecte-toi MAINTENANT.",
                    "open": f"🚨🚨🚨 <b>URGENT – C'EST OUVERT : {esc(name)}</b> 🚨🚨🚨\nFonce !",
                }[stage]
                send(f"{msg}\n\n{describe_event(ev, cc)}",
                     buttons=[("🎟 ACHETER LES BILLETS", url)], urgent=stage != "24h")


RELEVANT_LINE = re.compile(
    r"20(2[7-9])|ticket|billet|presale|pre-sale|on sale|register|sign up|"
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b|"
    + "|".join(r"\b" + re.escape(w) + r"\b" for w in PLACE_WORDS), re.I)


def page_lines(url: str):
    r = requests.get(url, headers=UA, timeout=25)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "head"]):
        tag.decompose()
    lines = []
    for raw in soup.get_text("\n").split("\n"):
        line = re.sub(r"\s+", " ", raw).strip()
        if 2 < len(line) < 220 and line not in lines:
            lines.append(line)
    return lines


def check_pages(state: dict, first_run: bool):
    pages = state.setdefault("pages", {})
    for label, url in WATCH_PAGES:
        lines = page_lines(url)
        old = pages.get(url)
        pages[url] = lines
        if old is None:
            continue
        added = [l for l in lines if l not in old and RELEVANT_LINE.search(norm(l))]
        removed_no_dates = any("no dates" in norm(l) for l in old) and not any(
            "no dates" in norm(l) for l in lines)
        if added or removed_no_dates:
            extract = "\n".join(f"• {esc(l)}" for l in added[:20]) or "(voir la page)"
            send(f"🚨🚨 <b>URGENT – {esc(label)} a changé !</b> 🚨🚨\n\n"
                 + ("Le message « pas de dates prévues » a disparu : des dates viennent "
                    "probablement d'être publiées.\n\n" if removed_no_dates else "")
                 + f"Nouveau sur la page :\n{extract}",
                 buttons=[("🔗 Ouvrir la page", url)], urgent=True)


def run_source(state, name, fn, first_run):
    fails = state.setdefault("failures", {})
    try:
        fn(state, first_run)
        if fails.get(name, 0) >= 12:
            send(f"✅ La source « {name} » refonctionne.")
        fails[name] = 0
    except Exception as exc:
        fails[name] = fails.get(name, 0) + 1
        print(f"[{name}] erreur : {exc!r}", file=sys.stderr)
        if fails[name] == 12:
            send(f"⚠️ La source « {name} » ne répond plus depuis ~2 h ({esc(type(exc).__name__)}). "
                 "Les autres sources continuent de tourner.")


def heartbeat(state: dict):
    today = dt.datetime.now(TZ).date()
    last = state.get("last_heartbeat")
    if last and (today - dt.date.fromisoformat(last)).days < 7:
        return
    stats = state.get("stats", {})
    n_tm = len(state.get("tm_events", {}))
    send("✅ <b>Bot Coldplay toujours en veille</b>\n"
         f"Actus envoyées depuis le dernier bilan : {stats.get('news', 0)}\n"
         f"Dates Coldplay connues sur Ticketmaster FR/ES/IT : {n_tm}\n"
         + ("" if TM_KEY else "ℹ️ Ticketmaster non activé (pas de clé API).\n")
         + "Prochain bilan dans 7 jours.")
    state["last_heartbeat"] = today.isoformat()
    state["stats"] = {"news": 0}


def main():
    if "--test" in sys.argv:
        send("🚨🚨 <b>URGENT – TEST</b> 🚨🚨\n\nCeci est un test : si tu lis ce message avec une "
             "notification, le bot fonctionne ! 🎉",
             buttons=[("🎟 Exemple de lien", "https://www.coldplay.com/tour/")], urgent=True)
        return

    state = load_state()
    first_run = not state.get("initialized")
    run_source(state, "Actualités", check_news, first_run)
    run_source(state, "Ticketmaster", check_ticketmaster, first_run)
    run_source(state, "Page officielle", check_pages, first_run)

    if first_run:
        send("🎶 <b>Bot Coldplay activé !</b>\n\n"
             "Je surveille toutes les ~10 min :\n"
             "• les actus Coldplay 🇫🇷 🇪🇸 🇮🇹 🇬🇧\n"
             + ("• Ticketmaster France / Espagne / Italie\n" if TM_KEY else
                "• (Ticketmaster désactivé : ajoute la clé API pour l'activer)\n")
             + "• la page officielle coldplay.com/tour\n\n"
             "Tu recevras 🚨 <b>URGENT</b> + le lien d'achat dès qu'une vente s'ouvre. "
             "Les articles déjà publiés ont été ignorés pour ne pas te spammer.")
        state["initialized"] = True
        state["last_heartbeat"] = dt.datetime.now(TZ).date().isoformat()
    else:
        heartbeat(state)
    save_state(state)


if __name__ == "__main__":
    main()
