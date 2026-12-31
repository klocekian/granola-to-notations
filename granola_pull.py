#!/usr/bin/env python3
"""Pull recent Granola notes via the official REST API (static key, no OAuth) and
write ready-to-upload artifacts for the Notations sync agent.

Config: config.json next to this script (copy config.example.json).
Auth:   reads the API key from the macOS keychain (service/account from config).
API:    https://public-api.granola.ai/v1  (Bearer grn_… key)

For each note created within the window it writes /tmp/granola-sync/ready/<id>.json:
  { note_id, title, date, folder, tags, filename, transcript_md, enhanced_md }
so the agent only has to dedup + create_post/add_iteration. Deterministic; no LLM.

Window: config `window_days` (default 8). Override for a one-off backfill with
GRANOLA_WINDOW_DAYS=30.
"""
import json, os, re, subprocess, sys, time, urllib.request, urllib.error
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "config.json")
MANIFEST = os.path.join(HERE, "synced.json")
API = "https://public-api.granola.ai/v1"
OUT = "/tmp/granola-sync/ready"

def load_config():
    try:
        return json.load(open(CONFIG))
    except FileNotFoundError:
        sys.exit(f"missing {CONFIG} — copy config.example.json to config.json and edit it")

CFG = load_config()
ME = CFG.get("me", {})
ME_NAME = ME.get("name", "Me")
ME_EMAILS = {e.lower() for e in ME.get("emails", [])}
WINDOW_DAYS = int(os.environ.get("GRANOLA_WINDOW_DAYS") or CFG.get("window_days", 8))
try:
    from zoneinfo import ZoneInfo
    LOCAL = ZoneInfo(CFG.get("timezone", "UTC"))
except Exception:
    LOCAL = timezone.utc

def synced_ids():
    try:
        return set(json.load(open(MANIFEST)).get("synced", {}).keys())
    except Exception:
        return set()

def key():
    kc = CFG.get("keychain", {})
    return subprocess.check_output(
        ["security", "find-generic-password",
         "-s", kc.get("service", "granola-api"), "-a", kc.get("account", os.environ.get("USER", "")), "-w"],
        text=True).strip()

def api_get(path, token, tries=4):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(API + path, headers={"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.load(r)
        except urllib.error.HTTPError:
            raise  # 4xx/5xx: don't retry
        except Exception as e:  # timeouts / transient network: back off and retry
            last = e; time.sleep(2 * (i + 1))
    raise last

def local_date(iso):
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(LOCAL)
    return dt.strftime("%Y-%m-%d")

# ---- routing (config-driven, first match wins) ----
# Keywords match whole words only, so "board" doesn't match "Onboarding".
# Shared calendars appear as invitees (...@group.calendar.google.com); they're dropped
# so their domain can't route a meeting (it once sent interviews to a "Google" folder).
IGNORED_EMAIL_SUFFIXES = ("calendar.google.com",)

def has(text, kw):
    return re.search(r"(?<![a-z0-9])" + re.escape(kw.lower()) + r"(?![a-z0-9])", text) is not None

def route(title, attendees):
    """Return (folder, extra_tags). A route's `match` keywords are checked against the
    title plus every attendee name and email; its optional `title_match` keywords
    (good for first names) against the title only."""
    t = title.lower()
    people = " ".join((a.get("email") or "") + " " + (a.get("name") or "") for a in attendees
                      if not (a.get("email") or "").lower().endswith(IGNORED_EMAIL_SUFFIXES)).lower()
    blob = t + " " + people
    for r in CFG.get("routes", []):
        if any(has(blob, k) for k in r.get("match", [])) or \
           any(has(t, k) for k in r.get("title_match", [])):
            return r["folder"], r.get("tags", [])
    iv = CFG.get("interviews")
    if iv and any(has(t, k) for k in iv.get("title_keywords", [])):
        prefix = iv.get("folder_prefix", "Interviews")
        for co, display in iv.get("companies", {}).items():
            if has(blob, co):
                return f"{prefix}/{display}", iv.get("tags", [])
        return f"{prefix}/Misc", iv.get("tags", [])
    return CFG.get("default_folder", "Transcripts/Misc"), []

def tags(title, extra):
    tg = list(CFG.get("base_tags", ["recording"])) + list(extra)
    t = title.lower()
    for kw, tag in CFG.get("title_tags", {}).items():
        if has(t, kw): tg.append(tag)
    seen = set(); return [x for x in tg if not (x in seen or seen.add(x))]

def fetch_transcript(note_id, token):
    segs, cursor = [], None
    for _ in range(50):  # safety cap
        path = f"/notes/{note_id}/transcript" + (f"?cursor={cursor}" if cursor else "")
        d = api_get(path, token)
        segs += d.get("transcript", [])
        if not d.get("hasMore"): break
        cursor = d.get("cursor")
        if not cursor: break
    return segs

def format_transcript(segs, other_name):
    """Collapse consecutive same-speaker segments into readable turns."""
    lines, cur_spk, buf = [], None, []
    def label(attr):
        return ME_NAME if attr == "me" else (other_name or "Them")
    for s in segs:
        spk = label((s.get("speaker") or {}).get("attribution"))
        txt = (s.get("text") or "").strip()
        if not txt: continue
        if spk != cur_spk and buf:
            lines.append(f"**{cur_spk}:** " + " ".join(buf)); buf = []
        cur_spk = spk; buf.append(txt)
    if buf: lines.append(f"**{cur_spk}:** " + " ".join(buf))
    return "\n\n".join(lines)

def main():
    token = key()
    cutoff = datetime.now(timezone.utc) - timedelta(days=WINDOW_DAYS)
    os.makedirs(OUT, exist_ok=True)
    for f in os.listdir(OUT):
        os.remove(os.path.join(OUT, f))

    # page through the list until we pass the cutoff
    notes, cursor = [], None
    for _ in range(20):
        d = api_get("/notes" + (f"?cursor={cursor}" if cursor else ""), token)
        page = d.get("notes", [])
        notes += page
        oldest = min((n["created_at"] for n in page), default=None)
        if not d.get("hasMore") or (oldest and datetime.fromisoformat(oldest.replace("Z","+00:00")) < cutoff):
            break
        cursor = d.get("cursor")
        if not cursor: break

    window = [n for n in notes
              if datetime.fromisoformat(n["created_at"].replace("Z","+00:00")) >= cutoff]
    known = synced_ids()
    new = [n for n in window if n["id"] not in known]
    print(f"window: {len(window)} notes in last {WINDOW_DAYS} days "
          f"({len(window)-len(new)} already synced, {len(new)} new to fetch)")

    ready = 0
    for n in new:
        nid = n["id"]
        try:
            det = api_get(f"/notes/{nid}", token)
        except urllib.error.HTTPError as e:
            print(f"  skip {nid}: detail HTTP {e.code}"); continue
        title = det.get("title") or n.get("title") or "Untitled"
        attendees = det.get("attendees") or []
        # meeting date: prefer scheduled start, else created_at
        ce = det.get("calendar_event") or {}
        date = local_date(ce.get("scheduled_start_time") or det.get("created_at"))
        summary_md = det.get("summary_markdown")
        if not summary_md:
            print(f"  skip {nid} ({title}): no AI summary yet"); continue
        segs = fetch_transcript(nid, token)
        others = [a.get("name") for a in attendees
                  if (a.get("email") or "").lower() not in ME_EMAILS and a.get("name")]
        other_name = others[0] if len(others) == 1 else None
        transcript_md = format_transcript(segs, other_name)
        folder, extra_tags = route(title, attendees)
        attendee_names = ", ".join(a.get("name","") for a in attendees) or ME_NAME

        primary = (
            f"---\ndate: {date}\nsource: Granola API\ngranola_note_id: {nid}\n"
            f"type: transcript\nattendees: {attendee_names}\n---\n\n"
            f"# {title} — Transcript\n\n"
            f"*{title} · {date} · captured via Granola.*\n"
            f"*Enhanced notes live as a derivative iteration of this post.*\n\n---\n\n"
            + (transcript_md or "_No transcript segments returned._")
        )
        enhanced = (
            f"---\ndate: {date}\nsource: Granola API (AI-enhanced)\ngranola_note_id: {nid}\n"
            f"type: enhanced-notes\nattendees: {attendee_names}\n---\n\n"
            f"# {title} — Enhanced notes\n\n"
            f"*{title} · {date} · AI-enhanced summary from Granola. "
            f"Full transcript is the primary iteration of this post.*\n\n"
            + summary_md
        )
        item = {
            "note_id": nid, "title": title, "date": date, "folder": folder,
            "tags": tags(title, extra_tags), "filename": f"{title} {date}",
            "transcript_md": primary, "enhanced_md": enhanced,
        }
        with open(os.path.join(OUT, nid + ".json"), "w") as fh:
            json.dump(item, fh)
        ready += 1
        print(f"  READY {date} | {folder} | {title}")
    print(f"wrote {ready} ready items to {OUT}")

if __name__ == "__main__":
    main()
