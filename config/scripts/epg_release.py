"""Transfer validated EPG assets without committing generated XML into Git."""
import argparse
import datetime as dt
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

REPO = os.environ.get("GITHUB_REPOSITORY", "festy1986/festy-epg")
ALLOWED = {"24-7.xml", "FAST.xml.gz", "OTALocalsguide.xml.gz", "Plex.xml.gz",
           "TVPassport.xml.gz", "canada.xml.gz", "combinedfast.xml.gz", "matched.xml",
           "sports.xml", "sports2.xml", "tvguidetivimateguide.xml.gz", "uk.xml.gz", "Master.xml.gz"}

def gh(*args):
    return subprocess.check_output(["gh", *args], text=True, stderr=subprocess.PIPE)

def retry(fn, attempts=5):
    for attempt in range(attempts):
        try:
            return fn()
        except (subprocess.CalledProcessError, OSError, ValueError, RuntimeError) as e:
            if attempt == attempts-1:
                raise
            print(f"Release operation retry {attempt+1}/{attempts}: {e}", flush=True)
            time.sleep(min(10*(attempt+1), 30))

def release(tag):
    info = json.loads(gh("api", f"repos/{REPO}/releases/tags/{tag}"))
    if info.get("draft") or info.get("immutable"):
        raise RuntimeError("Expected a published, mutable release")
    return info

def assets(tag):
    info = release(tag)
    pages = json.loads(gh("api", "--paginate", "--slurp",
                          f"repos/{REPO}/releases/{info['id']}/assets?per_page=100"))
    return {a["name"]: a for page in pages for a in page}

def digest(path):
    with open(path, "rb") as f:
        return "sha256:" + hashlib.file_digest(f, "sha256").hexdigest()

def validate(path, name):
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError(f"Missing or empty guide: {path}")
    if name.endswith(".gz"):
        with gzip.open(path, "rb") as f:
            while f.read(1024 * 1024):
                pass

def verify(path, asset, name):
    validate(path, name)
    if path.stat().st_size != asset["size"] or asset.get("state") != "uploaded":
        raise RuntimeError("Asset size/state mismatch")
    if asset.get("digest") and digest(path) != asset["digest"]:
        raise RuntimeError("Asset SHA-256 mismatch")

def download(tag, name, path, previous=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    def attempt():
        current = assets(tag)
        asset = current.get(name) or (current.get(previous) if previous else None)
        if not asset:
            raise RuntimeError(f"No published or recovery asset for {name}")
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            gh("release", "download", tag, "--repo", REPO,
               "--pattern", asset["name"], "--dir", tmp)
            downloaded = Path(tmp) / asset["name"]
            verify(downloaded, asset, name)
            os.replace(downloaded, path)
        print(f"Restored {name} from verified release asset {asset['name']}", flush=True)
    retry(attempt)

def rename(asset, name):
    gh("api", "-X", "PATCH", f"repos/{REPO}/releases/assets/{asset['id']}", "-f", f"name={name}")

def delete(asset):
    gh("api", "-X", "DELETE", f"repos/{REPO}/releases/assets/{asset['id']}")

def publish(tag, path):
    name = path.name
    validate(path, name)
    expected = digest(path)
    size = path.stat().st_size
    previous = name + ".previous"
    pending = name + ".pending-" + os.environ["GITHUB_RUN_ID"] + "-" + os.environ["GITHUB_RUN_ATTEMPT"]
    def matches(asset):
        return bool(asset and asset.get("state") == "uploaded" and asset.get("size") == size
                    and asset.get("digest") == expected)
    def recover():
        current = assets(tag)
        if name not in current and previous in current:
            rename(current[previous], name)
    def upload():
        current = assets(tag)
        if matches(current.get(pending)):
            return current[pending]
        if pending in current:
            delete(current[pending])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / pending
            shutil.copyfile(path, p)
            gh("release", "upload", tag, str(p), "--repo", REPO)
        asset = assets(tag).get(pending)
        if not matches(asset):
            raise RuntimeError("Pending asset checksum/size/state verification failed")
        return asset
    def publish_attempt():
        recover()
        if matches(assets(tag).get(name)):
            return
        uploaded = retry(upload)
        current = assets(tag)
        if previous in current:
            if name not in current:
                raise RuntimeError("Cannot rotate backup without a current asset")
            old = current[previous]
            day = old["created_at"][:10]
            backup = name + ".backup-" + day
            # Keep one successful historical copy per UTC day, and the
            # immediately preceding successful version for rollback.
            if backup in current:
                delete(current[backup])
            rename(old, backup)
        try:
            if name in current:
                rename(current[name], previous)
            rename(uploaded, name)
        except Exception:
            # API failures may follow successful changes. Restore only if
            # the canonical name is actually absent.
            recover()
            raise
        if not matches(assets(tag).get(name)):
            raise RuntimeError("Published release asset verification failed")
    retry(publish_attempt)
    cutoff = dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=7)
    current = assets(tag)
    for asset_name, asset in current.items():
        if asset_name.startswith(name + ".backup-"):
            try:
                day = dt.date.fromisoformat(asset_name[len(name + ".backup-"):])
            except ValueError:
                continue
            if day < cutoff:
                retry(lambda a=asset: delete(a))
        elif asset_name.startswith(name + ".pending-"):
            try:
                created = dt.datetime.fromisoformat(asset["created_at"].replace("Z", "+00:00"))
            except ValueError:
                continue
            if created < dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1):
                retry(lambda a=asset: delete(a))
    if not matches(assets(tag).get(name)):
        raise RuntimeError("Final asset not verified")
    print(f"Published and verified: https://github.com/{REPO}/releases/download/{tag}/{name}", flush=True)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["fetch", "publish"])
    parser.add_argument("files", nargs="+")
    parser.add_argument("--tag", default="epg-guides", choices=["epg-guides", "master-guide"])
    args = parser.parse_args()
    for filename in args.files:
        path = Path(filename)
        if path.name not in ALLOWED or (args.tag == "master-guide") != (path.name == "Master.xml.gz"):
            parser.error(f"Unexpected guide or release: {filename}")
        if args.mode == "fetch":
            previous = "Master.previous.xml.gz" if args.tag == "master-guide" else path.name + ".previous"
            download(args.tag, path.name, path, previous)
        else:
            if args.tag != "epg-guides":
                parser.error("Existing Master release publisher must remain unchanged")
            publish(args.tag, path)
if __name__ == "__main__":
    main()
