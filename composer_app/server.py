"""Intelligent Video Composer - the web page (Agent 2, 2026-12-17).

A small Cloud Run SERVICE in front of the Cloud Run JOB that makes the videos. It has no state of its own:
everything it shows is read from Cloud Storage, and it costs nothing while nobody is using it.

    recordings   gs://<bucket>/<prefix>/inputs/<NAME>/recording.mp4 + recording_script.txt
    results      gs://<bucket>/<prefix>/runs/<NAME>/<run>/...        (written by the job)

What it does: lists recordings, takes a new recording + script, starts the job for one recording (Gemini chooses
the design, or the person overrules it), shows the job's progress, Gemini's plan and the finished video.

Settings (environment): COMPOSER_APP_CODE (owner access code, required), COMPOSER_APP_GUEST_CODE (optional
read-only organiser/guest access code), COMPOSER_PROJECT, COMPOSER_REGION, COMPOSER_RUN_JOB,
COMPOSER_BUCKET, COMPOSER_PREFIX, PORT. COMPOSER_APP_LOCAL=1 = run on a laptop with the gcloud sign-in
instead of the cloud identity (for testing).
Python standard library only.
"""
import calendar
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = os.environ.get("COMPOSER_PROJECT", "").strip()
REGION = os.environ.get("COMPOSER_REGION", "asia-south1").strip()
RUN_JOB = os.environ.get("COMPOSER_RUN_JOB", "composer-engine").strip()
BUCKET = os.environ.get("COMPOSER_BUCKET", "").strip()
ROOT = os.environ.get("COMPOSER_PREFIX", "composer").strip("/")
CODE = os.environ.get("COMPOSER_APP_CODE", "").strip()
GUEST_CODE = os.environ.get("COMPOSER_APP_GUEST_CODE", "").strip()
LOCAL = os.environ.get("COMPOSER_APP_LOCAL") == "1"
MAX_UPLOAD = 31 * 1024 * 1024          # Cloud Run takes at most 32 MB in one request
MAX_RUNNING = 2                        # videos rendering at the same time
MAX_PER_DAY = 40                       # videos started per day (a cost guard)
NAME = r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}"
STEPS = [("words", "Listening to the recording", "Speech-to-text times every word of the script."),
         ("plan", "Gemini watches and plans", "Gemini 4 sees the recording and the script, chooses the design and the on-screen moments."),
         ("data", "Plan checked and timed", "Software checks every on-screen word against the script and sets all timings."),
         ("stills", "Preview frames", "A few frames are composed first."),
         ("render", "Rendering", "Every frame is drawn and joined with the recording."),
         ("verify", "Finished video checked", "The video is read back: picture, sound, presenter, captions."),
         ("selftest", "Checks tested", "The checks are fed known-bad input to prove they would have caught it.")]
CONFIG = json.loads((HERE / "template_config.json").read_text(encoding="utf-8"))
_TOKEN = {"value": None, "until": 0.0}
_CACHE, _LOCK = {}, threading.Lock()


class Refuse(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def token():
    with _LOCK:
        if time.time() > _TOKEN["until"]:
            if LOCAL:
                exe = "gcloud.cmd" if os.name == "nt" else "gcloud"
                cmd = [exe, "auth", "print-access-token"]
                if os.environ.get("COMPOSER_GCLOUD_CONFIG"):
                    cmd.append("--configuration=" + os.environ["COMPOSER_GCLOUD_CONFIG"])
                _TOKEN["value"] = subprocess.run(cmd, capture_output=True, text=True,
                                                 check=True).stdout.strip()
                _TOKEN["until"] = time.time() + 1500
            else:
                req = urllib.request.Request(
                    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
                    headers={"Metadata-Flavor": "Google"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    d = json.load(r)
                _TOKEN["value"], _TOKEN["until"] = d["access_token"], time.time() + max(60, int(d.get("expires_in", 300)) - 120)
        return _TOKEN["value"]


def q(obj):
    return urllib.parse.quote(obj, safe="")


def gcs_list(prefix, glob=None):
    """Objects under a prefix: [{name, size, updated, generation}]."""
    items, page = [], None
    while True:
        url = (f"https://storage.googleapis.com/storage/v1/b/{BUCKET}/o?prefix={q(prefix)}"
               f"&fields=items(name,size,updated,generation),nextPageToken&maxResults=1000")
        if glob:
            url += "&matchGlob=" + q(glob)
        if page:
            url += "&pageToken=" + q(page)
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token()})
        with urllib.request.urlopen(req, timeout=60) as r:
            d = json.load(r)
        items += d.get("items", [])
        page = d.get("nextPageToken")
        if not page:
            return items


def gcs_open(obj, byte_range=None):
    headers = {"Authorization": "Bearer " + token()}
    if byte_range:
        headers["Range"] = byte_range
    req = urllib.request.Request(f"https://storage.googleapis.com/storage/v1/b/{BUCKET}/o/{q(obj)}?alt=media", headers=headers)
    return urllib.request.urlopen(req, timeout=120)


def gcs_bytes(obj, generation=None, limit=4_000_000):
    """A small object's bytes; kept in memory when its generation is known (objects here are never overwritten)."""
    key = (obj, generation)
    if generation and key in _CACHE:
        return _CACHE[key]
    try:
        with gcs_open(obj) as r:
            data = r.read(limit)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    if generation:
        with _LOCK:
            if len(_CACHE) > 600:
                _CACHE.clear()
            _CACHE[key] = data
    return data


def gcs_json(obj, generation=None):
    data = gcs_bytes(obj, generation)
    if data is None:
        return None
    try:
        return json.loads(data.decode("utf-8"))
    except Exception:                                # noqa: BLE001
        return None


def gcs_put_new(obj, data, ctype):
    """Store a new object. Never overwrites: an existing object makes it refuse."""
    url = (f"https://storage.googleapis.com/upload/storage/v1/b/{BUCKET}/o?uploadType=media&ifGenerationMatch=0"
           f"&name={q(obj)}")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Authorization": "Bearer " + token(), "Content-Type": ctype})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            r.read()
    except urllib.error.HTTPError as e:
        if e.code == 412:
            raise Refuse(409, "That name is already used. Choose another name.")
        raise Refuse(502, f"Cloud Storage refused the file (HTTP {e.code}).")


def ago(updated):
    try:
        return time.time() - calendar.timegm(time.strptime(updated[:19], "%Y-%m-%dT%H:%M:%S"))
    except Exception:                                # noqa: BLE001
        return 0.0


# ---------------------------------------------------------------- what the page asks for

def designs():
    out = []
    for key, look in CONFIG["looks"].items():
        what, _, use = look["describe"].partition(" USE FOR ")
        out.append({"key": key, "name": look["name"], "what": what.strip(), "use_for": use.strip().rstrip("."),
                    "image": f"/static/{key}.jpg"})
    return out


def library():
    groups = {}
    for it in gcs_list(f"{ROOT}/inputs/"):
        m = re.fullmatch(rf"{re.escape(ROOT)}/inputs/({NAME})/(recording\.mp4|recording_script\.txt|title\.txt)", it["name"])
        if m:
            groups.setdefault(m.group(1), {})[m.group(2)] = it
    out = []
    for name, g in sorted(groups.items(), key=lambda kv: kv[1].get("recording.mp4", {}).get("updated", ""), reverse=True):
        if not {"recording.mp4", "recording_script.txt"} <= set(g):
            continue
        script = (gcs_bytes(g["recording_script.txt"]["name"], g["recording_script.txt"]["generation"], 20000) or b"").decode("utf-8", "replace")
        script = "\n".join(x for x in script.splitlines() if not x.lstrip().startswith("#"))     # "#" lines are notes, not speech
        title = (gcs_bytes(g["title.txt"]["name"], g["title.txt"]["generation"], 300) or b"").decode("utf-8", "replace").strip() if "title.txt" in g else ""
        out.append({"name": name, "title": title[:80] or name, "script": " ".join(script.split()), "words": len(script.split()),
                    "megabytes": round(int(g["recording.mp4"]["size"]) / 1e6, 1), "added": g["recording.mp4"]["updated"],
                    "recording": f"/input/{name}/recording.mp4"})
    return out


def titles():
    out = {}
    for it in gcs_list(f"{ROOT}/inputs/", f"{ROOT}/inputs/*/title.txt"):
        name = it["name"].split("/")[-2]
        out[name] = (gcs_bytes(it["name"], it["generation"], 300) or b"").decode("utf-8", "replace").strip()[:80] or name
    return out


def run_passed(job, run):
    res = gcs_json(f"{ROOT}/runs/{job}/{run}/result.json")
    return bool(res and res.get("status") == "PASS")


def runs(passed_only=True):
    """Finished passing runs (and active runs when passed_only is False), newest first."""
    found, names = {}, titles()
    for it in gcs_list(f"{ROOT}/runs/"):
        m = re.fullmatch(rf"{re.escape(ROOT)}/runs/({NAME})/([A-Za-z0-9_-]{{1,80}})/(.+)", it["name"])
        if not m:
            continue
        job, run, rel = m.groups()
        r = found.setdefault((job, run), {"job": job, "run": run, "last": "", "files": {}})
        r["files"][rel] = it
        r["last"] = max(r["last"], it["updated"])
    out = []
    for (job, run), r in found.items():
        f = r["files"]
        video = next((k for k in f if re.fullmatch(r"out/[^/]+\.mp4", k)), None)
        cover = next((k for k in f if re.fullmatch(r"out/[^/]+_cover\.png", k)), None)
        result = gcs_json(f["result.json"]["name"], f["result.json"]["generation"]) if "result.json" in f else None
        status = result["status"] if result else ("RUNNING" if ago(r["last"]) < 1800 else "LOST")
        if passed_only and (status != "PASS" or not video):
            continue
        if not passed_only and status not in ("PASS", "RUNNING"):
            continue
        look = re.sub(rf"^out/{re.escape(job)}_|\.mp4$|_cover\.png$", "", video or cover or "") or None
        first = min(x["updated"] for x in f.values())
        out.append({"job": job, "title": names.get(job, job), "run": run, "status": status, "look": look, "look_name": CONFIG["looks"].get(look, {}).get("name"),
                    "when": first, "last": r["last"], "from_page": run.startswith("web-"),
                    "video": f"/file/{job}/{run}/{video}" if status == "PASS" and video else None,
                    "cover": f"/file/{job}/{run}/{cover}" if cover else None})
    out.sort(key=lambda x: x["when"], reverse=True)
    return out


def run_state(job, run, is_guest=False):
    base = f"{ROOT}/runs/{job}/{run}/"
    files = {it["name"][len(base):]: it for it in gcs_list(base)}
    if not files:
        raise Refuse(404, "No such run.")

    def js(rel):
        return gcs_json(base + rel, files[rel]["generation"]) if rel in files else None

    result = js("result.json")
    if is_guest and (not result or result.get("status") != "PASS"):
        raise Refuse(403, "Only finished passing runs are available.")
    done = {}
    if result:
        done = {s["step"]: s for s in result["steps"]}
    else:
        for rel in files:
            m = re.fullmatch(r"progress/\d\d_([a-z]+)\.json", rel)
            if m and m.group(1) in dict((s[0], 1) for s in STEPS):
                d = js(rel)
                if d:
                    done[m.group(1)] = d
    started = "progress/00_started.json" in files or bool(result)
    last = max(x["updated"] for x in files.values())
    steps, running_given, failed = [], False, False
    for key, title, what in STEPS:
        if key in done:
            ok = done[key].get("exit_code") == 0
            state = "done" if ok else "failed"
            failed = failed or (not ok and key != "selftest")
        elif result or failed:
            state = "skipped"
        elif started and not running_given:
            state, running_given = "running", True
        else:
            state = "waiting"
        steps.append({"key": key, "title": title, "what": what, "state": state, "seconds": done.get(key, {}).get("seconds")})
    if result:
        status = result["status"]
    elif not started:
        status = "STARTING" if ago(last) < 300 else "NOT_STARTED"
    else:
        status = "RUNNING" if ago(last) < 1800 else "LOST"
    plan_file = js("plan_checked.json")
    plan = None
    if plan_file:
        p = plan_file["plan"]
        moments = []
        for m in p.get("moments", []):
            if m["kind"] == "headline":
                text = " ".join(w["w"] for w in m["words"])
                strong = next((w["w"] for w in m["words"] if w.get("em")), None)
            elif m["kind"] == "number":
                text, strong = f'{m["value"]} {m.get("label") or ""}'.strip(), m["value"]
            else:
                text, strong = " · ".join(i["w"] for i in m["items"]), None
            moments.append({"kind": m["kind"], "at": m.get("t0"), "until": m.get("t1"), "text": text, "strong": strong})
        look = p.get("look")
        plan = {"look": look, "look_name": CONFIG["looks"].get(look, {}).get("name", look),
                "chosen_by": p.get("look_chosen_by"), "gemini_look": p.get("gemini_look"),
                "gemini_look_name": CONFIG["looks"].get(p.get("gemini_look"), {}).get("name"),
                "reason": p.get("look_reason"), "observations": p.get("observations"), "tag": p.get("tag"),
                "cover": " ".join(x for x in [(p.get("cover") or {}).get("l1"), (p.get("cover") or {}).get("l2")] if x) or None,
                "moments": moments, "model": plan_file.get("model"),
                "proposed": plan_file["check_report"].get("moments_proposed"), "kept": plan_file["check_report"].get("moments_kept"),
                "dropped": plan_file["check_report"].get("dropped", []), "notes": plan_file["check_report"].get("notes", [])}
    words = None if is_guest else js("words.json")
    heard = None
    if words:
        heard = {"script_words": len(words.get("words", [])), "seconds": words.get("dur"),
                 "share_matched": words.get("share_of_script_words_matched_by_speech_to_text"),
                 "left_out": words.get("script_words_left_out_because_they_are_not_in_the_recording")}
    report = None
    rep_name = next((k for k in files if re.fullmatch(r"verify_report_[a-z]+\.json", k)), None)
    if rep_name:
        v = js(rep_name)
        if v:
            report = {"result": v.get("result"), "passed": sum(1 for x in v["checks"].values() if x), "of": len(v["checks"]),
                      "checks": [{"name": k.replace("_", " "), "ok": bool(ok)} for k, ok in v["checks"].items()],
                      "seconds": v.get("duration_sec"), "loudness": v.get("loudness_LUFS"),
                      "word_match": v.get("word_match_ratio")}

    def link(pattern):
        k = next((k for k in sorted(files) if re.fullmatch(pattern, k)), None)
        return f"/file/{job}/{run}/{k}" if k else None

    req = js("progress/00_requested.json") or {}
    return {"job": job, "title": titles().get(job, job), "run": run, "status": status, "steps": steps, "plan": plan, "heard": heard, "report": report,
            "asked_for_look": req.get("look"), "stopped_at": (result or {}).get("stopped_at"),
            "seconds_since_last_news": round(ago(last)), "first_seen": min(x["updated"] for x in files.values()),
            "video": link(r"out/[^/]+\.mp4") if status == "PASS" else None,
            "cover": link(r"out/[^/]+_cover\.png"), "sheet": link(r"out/[^/]+_sheet\.jpg"),
            "recording": None if is_guest else f"/input/{job}/recording.mp4",
            "downloads": []}


def start(job, look):
    if not re.fullmatch(NAME, job or ""):
        raise Refuse(400, "Unknown recording.")
    if look not in ("auto", *CONFIG["looks"]):
        raise Refuse(400, "Unknown design.")
    inputs = {it["name"].rsplit("/", 1)[1] for it in gcs_list(f"{ROOT}/inputs/{job}/")}
    if not {"recording.mp4", "recording_script.txt"} <= inputs:
        raise Refuse(404, "That recording is not in the library.")
    asked = gcs_list(f"{ROOT}/runs/", f"{ROOT}/runs/*/*/progress/00_requested.json")
    today = time.strftime("%Y-%m-%d", time.gmtime())
    if sum(1 for it in asked if it["updated"][:10] == today) >= MAX_PER_DAY:
        raise Refuse(429, "The daily limit of videos has been reached.")
    recent = [it for it in asked if ago(it["updated"]) < 1500]
    if recent:
        finished = {it["name"].rsplit("/", 1)[0] for it in gcs_list(f"{ROOT}/runs/", f"{ROOT}/runs/*/*/result.json")}
        busy = [it for it in recent if it["name"].rsplit("/", 2)[0] not in finished]
        if len(busy) >= MAX_RUNNING:
            raise Refuse(429, f"{MAX_RUNNING} videos are already being made. Try again when one has finished.")
    run_id = time.strftime("web-%Y%m%d-%H%M%S-", time.gmtime()) + secrets.token_hex(2)
    env = [{"name": "COMPOSER_JOB", "value": job}, {"name": "COMPOSER_RUN_ID", "value": run_id},
           {"name": "COMPOSER_INPUT", "value": f"gs://{BUCKET}/{ROOT}/inputs/{job}"},
           {"name": "COMPOSER_OUTPUT", "value": f"gs://{BUCKET}/{ROOT}/runs/{job}"}]
    if look != "auto":
        env.append({"name": "COMPOSER_LOOK", "value": look})
    body = json.dumps({"overrides": {"containerOverrides": [{"env": env}]}}).encode("utf-8")
    req = urllib.request.Request(
        f"https://run.googleapis.com/v2/projects/{PROJECT}/locations/{REGION}/jobs/{RUN_JOB}:run", data=body, method="POST",
        headers={"Authorization": "Bearer " + token(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            op = json.load(r)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        print(f"[app] could not start the job: HTTP {e.code} {detail}", flush=True)
        raise Refuse(502, f"The render job could not be started (HTTP {e.code}).")
    execution = ((op.get("metadata") or {}).get("name") or "").rsplit("/", 1)[-1]
    gcs_put_new(f"{ROOT}/runs/{job}/{run_id}/progress/00_requested.json",
                json.dumps({"job": job, "run": run_id, "look": look, "execution": execution,
                            "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}).encode("utf-8"), "application/json")
    return {"job": job, "run": run_id}


# ---------------------------------------------------------------- the server

def cookie_value(role):
    secret = CODE if role == "owner" else GUEST_CODE
    return hmac.new(secret.encode("utf-8"), f"composer-page-v2:{role}".encode("utf-8"), hashlib.sha256).hexdigest()


class Page(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Composer"

    def log_message(self, fmt, *args):               # one short line per request, no query strings
        print(f"[app] {self.command} {self.path.split('?')[0]} -> {args[1] if len(args) > 1 else ''}", flush=True)

    def role(self):
        if LOCAL and os.environ.get("COMPOSER_APP_LOCAL_OPEN") == "1":      # laptop screenshots only; never set in the cloud
            return "guest" if os.environ.get("COMPOSER_APP_LOCAL_ROLE") == "guest" else "owner"
        got = re.search(r"(?:^|;\s*)composer=([0-9a-f]{64})", self.headers.get("Cookie", ""))
        if not got:
            return None
        tok = got.group(1)
        if CODE and hmac.compare_digest(tok, cookie_value("owner")):
            return "owner"
        if GUEST_CODE and hmac.compare_digest(tok, cookie_value("guest")):
            return "guest"
        return None

    def send(self, status, body, ctype="application/json; charset=utf-8", extra=None):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if not any(k.lower() == "cache-control" for k in (extra or {})):
            self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def body(self, limit):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            raise Refuse(400, "Nothing was sent.")
        if n > limit:
            raise Refuse(413, f"Too large: the limit is {limit // (1024 * 1024) or 1} MB.")
        data = self.rfile.read(n)
        if len(data) != n:
            raise Refuse(400, "The upload was cut off.")
        return data

    def pass_object(self, obj):
        """Send a Cloud Storage object to the browser, including the byte ranges a video player asks for."""
        rng = self.headers.get("Range")
        if rng and not re.fullmatch(r"bytes=\d*-\d*", rng):
            rng = None
        try:
            r = gcs_open(obj, rng)
        except urllib.error.HTTPError as e:
            return self.send(404 if e.code == 404 else 502, {"error": "File not found." if e.code == 404 else "Storage error."})
        with r:
            ext = obj.rsplit(".", 1)[-1].lower()
            ctype = {"mp4": "video/mp4", "png": "image/png", "jpg": "image/jpeg", "json": "application/json; charset=utf-8",
                     "txt": "text/plain; charset=utf-8", "js": "text/plain; charset=utf-8"}.get(ext, "application/octet-stream")
            self.send_response(r.status)
            self.send_header("Content-Type", ctype)
            for h in ("Content-Length", "Content-Range"):
                if r.headers.get(h):
                    self.send_header(h, r.headers[h])
            if not r.headers.get("Content-Length"):
                self.close_connection = True
                self.send_header("Connection", "close")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "private, max-age=3600")
            self.end_headers()
            if self.command == "HEAD":
                return
            try:
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        try:
            path = urllib.parse.urlsplit(self.path).path
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
            if path == "/healthz":
                return self.send(200, {"ok": True})
            if path == "/":
                return self.send(200, (HERE / "page.html").read_bytes(), "text/html; charset=utf-8")
            r = self.role()
            if path == "/api/me":
                return self.send(200, {"allowed": bool(r), "role": r})
            if not r:
                return self.send(401, {"error": "Enter the access code."})
            m = re.fullmatch(r"/static/([a-z0-9_-]+\.(?:jpg|png|svg))", path)
            if m and (HERE / "static" / m.group(1)).is_file():
                ctype = {"jpg": "image/jpeg", "png": "image/png", "svg": "image/svg+xml"}[m.group(1).rsplit(".", 1)[1]]
                return self.send(200, (HERE / "static" / m.group(1)).read_bytes(), ctype, {"Cache-Control": "private, max-age=3600"})
            if path == "/api/home":
                is_owner = r == "owner"
                return self.send(200, {"role": r, "designs": designs(),
                                       "library": library() if is_owner else [],
                                       "runs": runs(passed_only=not is_owner),
                                       "limits": {"megabytes": MAX_UPLOAD // (1024 * 1024)} if is_owner else None,
                                       "model": CONFIG["gemini"]["model"]})
            if path == "/api/run":
                if not re.fullmatch(NAME, query.get("job", "")) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", query.get("run", "")):
                    raise Refuse(400, "Unknown run.")
                return self.send(200, run_state(query["job"], query["run"], is_guest=(r != "owner")))
            m = re.fullmatch(rf"/file/({NAME})/([A-Za-z0-9_-]{{1,80}})/(.+)", path)
            if m:
                job, run, rel = m.groups()
                if not re.fullmatch(r"out/[A-Za-z0-9_-]+(?:\.mp4|_cover\.png|_sheet\.jpg)", rel):
                    return self.send(403, {"error": "File not available."})
                passed = run_passed(job, run)
                if r != "owner" and not passed:
                    return self.send(403, {"error": "Only finished passing runs are available."})
                if rel.endswith(".mp4") and not passed:
                    return self.send(403, {"error": "This video did not pass its checks."})
                return self.pass_object(f"{ROOT}/runs/{job}/{run}/{rel}")
            m = re.fullmatch(rf"/input/({NAME})/recording\.mp4", path)
            if m:
                if r != "owner":
                    return self.send(403, {"error": "Not available with a guest code."})
                return self.pass_object(f"{ROOT}/inputs/{m.group(1)}/recording.mp4")
            return self.send(404, {"error": "Not found."})
        except Refuse as e:
            return self.send(e.status, {"error": e.message})
        except Exception as e:                       # noqa: BLE001
            print(f"[app] error on {self.path.split('?')[0]}: {type(e).__name__}: {e}", flush=True)
            return self.send(500, {"error": "Something went wrong on the server."})

    def do_POST(self):
        try:
            path = urllib.parse.urlsplit(self.path).path
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
            if path == "/api/enter":
                given = str(json.loads(self.body(2000).decode("utf-8")).get("code", "")).strip()
                given_b = given.encode("utf-8")
                is_owner = bool(CODE) and hmac.compare_digest(given_b, CODE.encode("utf-8"))
                is_guest = bool(GUEST_CODE) and not is_owner and hmac.compare_digest(given_b, GUEST_CODE.encode("utf-8"))
                if not (is_owner or is_guest):
                    time.sleep(1.0)
                    return self.send(401, {"error": "That code is not right."})
                role = "owner" if is_owner else "guest"
                secure = "" if LOCAL else " Secure;"
                return self.send(200, {"allowed": True, "role": role}, extra={
                    "Set-Cookie": f"composer={cookie_value(role)}; Path=/; Max-Age=604800; HttpOnly;{secure} SameSite=Lax"})
            if path == "/api/exit":
                secure = "" if LOCAL else " Secure;"
                return self.send(200, {"allowed": False}, extra={
                    "Set-Cookie": f"composer=; Path=/; Max-Age=0; HttpOnly;{secure} SameSite=Lax"})
            r = self.role()
            if not r:
                return self.send(401, {"error": "Enter the access code."})
            if r != "owner":
                return self.send(403, {"error": "Not available with a guest code."})
            if path == "/api/compose":
                d = json.loads(self.body(2000).decode("utf-8"))
                return self.send(200, start(str(d.get("job", "")), str(d.get("look", "auto"))))
            if path == "/api/add":
                name = query.get("name", "")
                if not re.fullmatch(NAME, name):
                    raise Refuse(400, "The name may hold letters, digits, - and _ (up to 40).")
                script = urllib.parse.unquote(self.headers.get("X-Script", ""))
                title = " ".join(urllib.parse.unquote(self.headers.get("X-Title", "")).split())[:80]
                words = script.split()
                if not 16 <= len(words) <= 600:
                    raise Refuse(400, "Paste the script: the words spoken in the recording (16 to 600 words).")
                data = self.body(MAX_UPLOAD)
                if data[4:8] != b"ftyp":
                    raise Refuse(400, "The recording must be an MP4 file.")
                if gcs_list(f"{ROOT}/inputs/{name}/"):
                    raise Refuse(409, "That name is already used. Choose another name.")
                gcs_put_new(f"{ROOT}/inputs/{name}/recording_script.txt", script.strip().encode("utf-8"), "text/plain; charset=utf-8")
                if title:
                    gcs_put_new(f"{ROOT}/inputs/{name}/title.txt", title.encode("utf-8"), "text/plain; charset=utf-8")
                gcs_put_new(f"{ROOT}/inputs/{name}/recording.mp4", data, "video/mp4")
                return self.send(200, {"name": name})
            return self.send(404, {"error": "Not found."})
        except Refuse as e:
            return self.send(e.status, {"error": e.message})
        except Exception as e:                       # noqa: BLE001
            print(f"[app] error on {self.path.split('?')[0]}: {type(e).__name__}: {e}", flush=True)
            return self.send(500, {"error": "Something went wrong on the server."})


if __name__ == "__main__":
    missing = [k for k, v in (("COMPOSER_APP_CODE", CODE), ("COMPOSER_PROJECT", PROJECT),
                              ("COMPOSER_BUCKET", BUCKET), ("COMPOSER_RUN_JOB", RUN_JOB)) if not v]
    if missing:
        raise SystemExit("set required environment variables: " + ", ".join(missing))
    port = int(os.environ.get("PORT", "8080"))
    print(f"[app] listening on {port}; job {RUN_JOB} in {PROJECT}/{REGION}; storage gs://{BUCKET}/{ROOT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Page).serve_forever()
