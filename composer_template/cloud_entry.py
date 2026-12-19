"""Cloud Run entry for the composer template (Agent 2, 2026-12-17).

One run = one video. Settings come from environment variables, so one Cloud Run job serves any recording:

    COMPOSER_JOB        name of the video, e.g. T1V4 (letters, digits, - and _)
    COMPOSER_INPUT      where recording.mp4 and recording_script.txt are: gs://bucket/prefix  (or a folder, for a local test)
    COMPOSER_OUTPUT     where results go: gs://bucket/prefix  (or a folder). A sub-folder per run is added.
    COMPOSER_PLAN_FILE  optional: name of a saved Gemini answer in the input place. When set, Gemini is not
                        called in this run; the saved answer still goes through the same checks.
    COMPOSER_LOOK       optional: bigtype | timebank, to overrule Gemini's choice
    COMPOSER_MODEL      optional: Gemini model name
    COMPOSER_SMOKE      optional: N = render and read back only the first N frames (a code test, not a video)
    COMPOSER_RUN_ID     optional: name of this run's results sub-folder (letters, digits, - and _). Default: the
                        Cloud Run execution name. The web page sets it so it knows where to look.

While it runs it also stores small progress files (progress/NN_step.json) and, as soon as they exist, the
speech-to-text result, Gemini's checked plan and the preview stills - so a page can show them before the
render ends.

It runs compose.py step by step (words, plan, data, stills, render, verify, selftest), stops at the first
step that refuses, and always uploads what was produced plus result.json and run_log.txt.
Uploads never overwrite: an object that already exists makes the upload fail.
Exit code 0 only when the video was rendered and both verify and selftest passed.
"""
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
_TOKEN = {"value": None, "until": 0.0}


def log(m):
    print(m, flush=True)


def token():
    if time.time() > _TOKEN["until"]:
        req = urllib.request.Request(
            "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
            headers={"Metadata-Flavor": "Google"})
        with urllib.request.urlopen(req, timeout=10) as r:
            d = json.load(r)
        _TOKEN["value"], _TOKEN["until"] = d["access_token"], time.time() + max(60, int(d.get("expires_in", 300)) - 120)
    return _TOKEN["value"]


def is_gs(p):
    return str(p).startswith("gs://")


def split(gs):
    bucket, _, prefix = gs[5:].partition("/")
    return bucket, prefix.strip("/")


def fetch(place, name, dest, required=True):
    """Copy one named file from the input place to dest. Returns True when it was there."""
    if is_gs(place):
        bucket, prefix = split(place)
        obj = f"{prefix}/{name}" if prefix else name
        url = f"https://storage.googleapis.com/storage/v1/b/{bucket}/o/{urllib.parse.quote(obj, safe='')}?alt=media"
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token()})
        try:
            with urllib.request.urlopen(req, timeout=900) as r, open(dest, "wb") as f:
                shutil.copyfileobj(r, f)
            return True
        except urllib.error.HTTPError as e:
            if e.code == 404 and not required:
                return False
            raise SystemExit(f"could not read gs://{bucket}/{obj}: HTTP {e.code}")
    src = Path(place) / name
    if not src.exists():
        if required:
            raise SystemExit(f"missing input: {src}")
        return False
    shutil.copyfile(src, dest)
    return True


def store(place, name, src):
    """Copy one file to the output place under name. Never overwrites."""
    if is_gs(place):
        bucket, prefix = split(place)
        obj = f"{prefix}/{name}" if prefix else name
        url = (f"https://storage.googleapis.com/upload/storage/v1/b/{bucket}/o?uploadType=media&ifGenerationMatch=0"
               f"&name={urllib.parse.quote(obj, safe='')}")
        ctype = mimetypes.guess_type(str(src))[0] or "application/octet-stream"
        req = urllib.request.Request(url, data=Path(src).read_bytes(), method="POST",
                                     headers={"Authorization": "Bearer " + token(), "Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=900) as r:
                r.read()
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"upload of gs://{bucket}/{obj} failed: HTTP {e.code} {e.read().decode('utf-8', 'replace')[:300]}")
        return f"gs://{bucket}/{obj}"
    dest = Path(place) / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        raise RuntimeError(f"{dest} already exists - not overwritten")
    shutil.copyfile(src, dest)
    return str(dest)


def main():
    job = os.environ.get("COMPOSER_JOB", "")
    inp, outp = os.environ.get("COMPOSER_INPUT", ""), os.environ.get("COMPOSER_OUTPUT", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", job) or not inp or not outp:
        raise SystemExit("set COMPOSER_JOB (letters, digits, - and _), COMPOSER_INPUT and COMPOSER_OUTPUT")
    run_id = os.environ.get("COMPOSER_RUN_ID") or os.environ.get("CLOUD_RUN_EXECUTION") or time.strftime("local-%Y%m%d-%H%M%S")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", run_id):
        raise SystemExit("COMPOSER_RUN_ID may hold letters, digits, - and _ only")
    out_place = outp.rstrip("/") + "/" + run_id
    work_in = Path(os.environ.get("TMPDIR") or "/tmp") / "composer_in" / job
    work_in.mkdir(parents=True, exist_ok=True)
    log(f"[entry] job {job}, run {run_id}\n[entry] input {inp}\n[entry] output {out_place}")
    fetch(inp, "recording.mp4", work_in / "recording.mp4")
    fetch(inp, "recording_script.txt", work_in / "recording_script.txt")
    plan_name = os.environ.get("COMPOSER_PLAN_FILE", "")
    opts = ["--name", job]
    if os.environ.get("COMPOSER_LOOK"):
        opts += ["--look", os.environ["COMPOSER_LOOK"]]
    if os.environ.get("COMPOSER_MODEL"):
        opts += ["--model", os.environ["COMPOSER_MODEL"]]
    smoke = os.environ.get("COMPOSER_SMOKE", "")
    plan_opts = []
    if plan_name:
        fetch(inp, plan_name, work_in.parent / f"{job}__plan_file.json")
        plan_opts = ["--plan-file", str(work_in.parent / f"{job}__plan_file.json")]

    job_dir = HERE / "jobs" / job
    job_dir.mkdir(parents=True, exist_ok=True)
    run_log = job_dir / "run_log.txt"
    steps, stopped = [], None
    early = set()                                    # files already stored while the run was going
    notes_dir = work_in.parent / f"{job}__progress"
    notes_dir.mkdir(parents=True, exist_ok=True)

    def store_now(rel, src):                         # progress for the page; a failure here never stops the run
        try:
            store(out_place, rel, src)
            early.add(rel)
        except Exception as e:                       # noqa: BLE001
            log(f"[entry] progress file not stored: {rel}: {e}")

    def progress(name, data):
        f = notes_dir / name
        f.write_text(json.dumps({**data, "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}), encoding="utf-8")
        store_now(f"progress/{name}", f)

    progress("00_started.json", {"job": job, "run": run_id, "execution": os.environ.get("CLOUD_RUN_EXECUTION"),
                                 "look_override": os.environ.get("COMPOSER_LOOK") or None})
    show_early = {"words": ["words.json"], "plan": ["plan_checked.json", "plan_raw.json"]}
    with open(run_log, "w", encoding="utf-8") as lf:
        for step in ("words", "plan", "data", "stills", "render", "verify", "selftest"):
            if stopped and step != "selftest":
                continue
            if stopped and step == "selftest" and stopped != "verify":
                continue
            cmd = [sys.executable, "-B", str(HERE / "compose.py"), step, str(work_in)] + opts
            if step == "plan":
                cmd += plan_opts
            if smoke and step in ("render", "verify", "selftest"):
                cmd += ["--smoke", smoke]
            t0 = time.time()
            log(f"[entry] ---- {step}")
            lf.write(f"---- {step}\n")
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
            for line in p.stdout:
                sys.stdout.write(line)
                sys.stdout.flush()
                lf.write(line)
            rc = p.wait()
            steps.append({"step": step, "exit_code": rc, "seconds": round(time.time() - t0, 1)})
            lf.write(f"---- {step} exit {rc}\n")
            log(f"[entry] ---- {step} exit {rc} ({time.time() - t0:.0f} s)")
            if rc != 0 and not stopped:
                stopped = step
            for rel in show_early.get(step, []):
                if (job_dir / rel).is_file():
                    store_now(rel, job_dir / rel)
            if step == "stills":
                for f in sorted((job_dir / "out").glob("*_sheet.jpg")) + sorted((job_dir / "out").glob("*_cover.png")):
                    store_now(f.relative_to(job_dir).as_posix(), f)
            n_step = ("words", "plan", "data", "stills", "render", "verify", "selftest").index(step) + 1
            progress(f"{n_step:02d}_{step}.json", {"step": step, "exit_code": rc, "seconds": round(time.time() - t0, 1)})
    rendered = any(s["step"] == "render" and s["exit_code"] == 0 for s in steps)
    passed = rendered and not stopped and all(s["exit_code"] == 0 for s in steps)
    status = "PASS" if passed else ("FAIL" if rendered else "STOPPED")
    result = {"job": job, "run": run_id, "status": status, "stopped_at": stopped, "steps": steps,
              "gemini_called_in_this_run": not plan_name, "smoke_frames": int(smoke) if smoke else None,
              "input": inp, "output": out_place, "finished_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    (job_dir / "result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    sent, failed = [], []
    for f in sorted(job_dir.rglob("*")):
        if f.is_file():
            rel = f.relative_to(job_dir).as_posix()
            if rel in early:
                sent.append(rel)
                continue
            try:
                sent.append(store(out_place, rel, f))
            except Exception as e:                   # noqa: BLE001
                failed.append(f"{rel}: {e}")
    log(f"[entry] stored {len(sent)} files under {out_place}")
    for x in failed:
        log(f"[entry] NOT STORED {x}")
    log(f"[entry] RESULT {status}" + (f" (stopped at {stopped})" if stopped else ""))
    return 0 if passed and not failed else 1


if __name__ == "__main__":
    sys.exit(main())
