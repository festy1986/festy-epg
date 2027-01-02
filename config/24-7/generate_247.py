import os
import re
import html
import unicodedata
import time
import requests
import xml.etree.ElementTree as ET

from datetime import datetime, timedelta, timezone
from collections import Counter
from copy import deepcopy
from urllib.parse import quote


CHANNEL_FILE = "config/24-7/channels.txt"
OUTPUT_FILE = "guides/24-7.xml"

XTREAM_URL = os.environ["XTREAM_URL"].rstrip("/")
USERNAME = os.environ["XTREAM_USERNAME"]
PASSWORD = os.environ["XTREAM_PASSWORD"]

DAYS = 14
BLOCK_HOURS = 2
PRIME_CATEGORY_ID = "2213"
PRIME_LOGOS = "logos/config/247logos"
RAW_ROOT = "https://raw.githubusercontent.com/festy1986/festy-epg/main/"


# ---------------------------------
# Normalize Xtream URL
# ---------------------------------

if XTREAM_URL.startswith("https://"):

    XTREAM_URL = XTREAM_URL.replace(
        "https://",
        "http://"
    )


if ":80" not in XTREAM_URL and ":443" not in XTREAM_URL:

    XTREAM_URL += ":80"


# ---------------------------------
# Create guides folder
# ---------------------------------

os.makedirs(
    "guides",
    exist_ok=True
)


# ---------------------------------
# Session
# ---------------------------------

session = requests.Session()

session.headers.update(
    {
        "User-Agent": "Mozilla/5.0"
    }
)


# ---------------------------------
# Clean channel name
# ---------------------------------

def clean_channel_name(name):

    if not name:

        return ""


    name = html.unescape(
        str(name)
    )


    name = re.sub(
        r"<.*?>",
        "",
        name
    )


    name = name.strip()


    # Remove country prefix

    name = re.sub(
        r"^(US|UK|CA|AU|EXYU):\s*",
        "",
        name,
        flags=re.IGNORECASE
    )


    # Remove 24/7 prefix

    name = re.sub(
        r"^24/7\s*[:\-]?\s*",
        "",
        name,
        flags=re.IGNORECASE
    )


    # Remove RAW marker

    name = name.replace(
        "ᴿᴬᵂ",
        ""
    )


    # Remove 60 FPS marker

    name = name.replace(
        "⁶⁰ᶠᵖˢ",
        ""
    )


    # Normalize whitespace

    name = re.sub(
        r"\s+",
        " ",
        name
    )


    return name.strip()


# ---------------------------------
# Load channels.txt
# ---------------------------------

wanted = {}
prime_ids = set()


with open(
    CHANNEL_FILE,
    "r",
    encoding="utf-8"
) as f:


    for line in f:

        line = line.strip()


        if not line:

            continue


        parts = [

            x.strip()

            for x in line.split("|")

        ]


        if len(parts) < 4:

            continue


        stream_id = parts[0]

        original_name = parts[3]


        if not stream_id:

            continue


        cleaned_name = clean_channel_name(
            original_name
        )


        if not cleaned_name:

            continue


        if parts[1] == PRIME_CATEGORY_ID:
            prime_ids.add(stream_id)

        wanted[stream_id] = {

            "original_name":
            original_name,

            "cleaned_name":
            cleaned_name

        }


print(
    f"Requested channels: "
    f"{len(wanted)}"
)


# ---------------------------------
# Download provider channels
# ---------------------------------

streams_url = (

    f"{XTREAM_URL}/player_api.php"

    f"?username={USERNAME}"

    f"&password={PASSWORD}"

    f"&action=get_live_streams"

)


streams = None


for attempt in range(1, 6):

    try:


        print(

            f"Downloading provider channels "

            f"(attempt {attempt}/5)..."

        )


        response = session.get(

            streams_url,

            timeout=(30, 300)

        )


        response.raise_for_status()


        streams = response.json()


        break


    except Exception as e:


        print(e)


        time.sleep(10)


if streams is None:

    raise SystemExit(

        "Provider download failed"

    )


print(

    f"Provider channels: "

    f"{len(streams)}"

)


# ---------------------------------
# Index provider channels
# ---------------------------------

provider = {}


for stream in streams:


    stream_id = str(

        stream.get(

            "stream_id",

            ""

        )

    )


    if stream_id:


        provider[stream_id] = stream


# ---------------------------------
# Match requested channels
# ---------------------------------

# Discover current Prime-only additions by the existing, verified category.
prime_present = prime_ids.intersection(provider)
prime_confirmed = {
    sid for sid in prime_present
    if str(provider[sid].get("category_id", "")) == PRIME_CATEGORY_ID
}
prime_added = 0
if prime_present and prime_confirmed == prime_present:
    for sid, row in provider.items():
        if sid in wanted or str(row.get("category_id", "")) != PRIME_CATEGORY_ID:
            continue
        name = str(row.get("name") or "").strip()
        cleaned = clean_channel_name(name)
        if not sid.isdecimal() or not cleaned:
            continue
        wanted[sid] = {"original_name": name, "cleaned_name": cleaned}
        prime_ids.add(sid)
        prime_added += 1


# Prime RAW is a different provider category from 24/7 Prime Video.
# These previously verified numeric IDs identify US Prime RAW, not category 2213.
PRIME_RAW_ANCHORS = {"1537056", "1537057", "1537058", "1537060", "1537063"}
prime_raw_ids = set()

def prime_raw_name(name):
    name = clean_channel_name(name)
    name = re.sub(r"^PRIME\s*[:|–—-]\s*", "", name, flags=re.I)
    name = re.sub(r"\s+(?:RAW|60\s*FPS|FHD|UHD|HD|4K)\s*$", "", name, flags=re.I)
    return re.sub(r"\s+", " ", name).strip()

def prime_title(name):
    name = prime_raw_name(name)
    name = re.sub(r"\s+([,.;:!?])", r"\1", name)
    if not name:
        return ""
    # Preserve established network abbreviations, numbers and mixed marketing names.
    caps = set("ABC CBS NBC FOX PBS CW BBC CNN CNBC MSNBC ESPN NFL NBA NHL MLB UFC WWE AEW BET MTV VH1 HBO AMC FX FXX IFC EPIX MGM TLC TCM A&E TNT TBS USA UK US CA 4UV 365BLK 4K HD UHD FHD DC FBI NCIS CSI SVU LA NY TV DVD".split())
    small = set("a an and as at but by for in of on or the to with vs".split())
    words = list(re.finditer(r"[^\W_]+(?:[’'][^\W_]+)*", name, re.UNICODE))
    def word(m):
        s = m.group()
        if s.upper() in caps or re.fullmatch(r"\d+[A-Z]+", s):
            return s.upper()
        # Keep meaningful mixed-case source spelling, otherwise normalize.
        if not s.isupper() and not s.islower():
            return s
        if m.start() not in {words[0].start(), words[-1].start()} and s.lower() in small:
            return s.lower()
        return s[:1].upper() + s[1:].lower()
    return re.sub(r"[^\W_]+(?:[’'][^\W_]+)*", word, name)

def prime_category_kind(label):
    label = unicodedata.normalize("NFKC", html.unescape(str(label or ""))).upper()
    label = re.sub(r"\b(?:RAW|60\s*FPS|FHD|UHD|HD|4K)\b", "", label)
    label = re.sub(r"[^A-Z0-9/]+", " ", label).strip()
    if label in {"US PRIME", "USA PRIME"}:
        return "raw"
    if label in {"US 24/7 PRIME VIDEO", "USA 24/7 PRIME VIDEO", "US 24/7 PRIME", "USA 24/7 PRIME"}:
        return "video"
    return ""

def prime_api(base, username, password, action):
    # Never log URLs or exceptions that can contain account credentials.
    for attempt in range(3):
        try:
            response = session.get(base.rstrip("/") + "/player_api.php",
                params={"username": username, "password": password, "action": action},
                timeout=(30, 120))
            response.raise_for_status()
            data = response.json()
            if isinstance(data, list):
                return data
        except Exception:
            pass
        if attempt < 2:
            time.sleep(3)
    raise RuntimeError("Prime provider " + action + " request failed")

def prime_categories(base, user, password):
    return {str(r.get("category_id")): prime_category_kind(r.get("category_name"))
            for r in prime_api(base, user, password, "get_live_categories")
            if prime_category_kind(r.get("category_name"))}

def add_prime_group(rows, categories, account):
    added = 0
    conflicts = 0
    for row in rows:
        sid = str(row.get("stream_id") or "")
        kind = categories.get(str(row.get("category_id") or ""), "")
        if not kind or not sid.isdecimal():
            continue
        name = str(row.get("name") or "").strip()
        # For RAW only accept actual PRIME-labelled channel entries.
        if kind == "raw" and not re.match(r"^PRIME\s*[:|–—-]", clean_channel_name(name), re.I):
            continue
        if not prime_raw_name(name) or re.search(r"#{2,}", name):
            continue
        title = prime_title(name)
        if not title:
            continue
        if sid in wanted:
            # Never alter the original 24/7 pipeline or replace an unrelated ID.
            if prime_raw_name(wanted[sid]["original_name"]).casefold() != prime_raw_name(name).casefold():
                conflicts += 1
            continue
        if account == "Mega OTT" and sid in provider:
            if prime_raw_name(provider[sid].get("name", "")).casefold() != prime_raw_name(name).casefold():
                conflicts += 1
                continue
        wanted[sid] = {"original_name": name, "cleaned_name": title}
        provider[sid] = row
        prime_ids.add(sid)
        prime_raw_ids.add(sid)
        added += 1
    print(f"[{account} PRIME] added {added}; conflicting IDs skipped {conflicts}")
    return added

# Discover the US Prime RAW category on the primary account. The live category
# name is authoritative; old verified IDs are a fallback only when they agree.
try:
    primary_categories = {k: v for k, v in prime_categories(XTREAM_URL, USERNAME, PASSWORD).items() if v == "raw"}
except RuntimeError:
    primary_categories = {}
if not primary_categories:
    anchors = [provider[sid] for sid in PRIME_RAW_ANCHORS if sid in provider
               and re.match(r"^PRIME\s*[:|–—-]", clean_channel_name(provider[sid].get("name", "")), re.I)]
    anchor_cats = {str(row.get("category_id") or "") for row in anchors}
    if len(anchors) >= 2 and len(anchor_cats) == 1 and "" not in anchor_cats and PRIME_CATEGORY_ID not in anchor_cats:
        primary_categories = {next(iter(anchor_cats)): "raw"}
if not primary_categories:
    print("::warning::Primary US Prime RAW category not verified; leaving existing 24/7 entries unchanged.")
else:
    add_prime_group(list(provider.values()), primary_categories, "Strong")

# Mega OTT is optional; use its existing independent repository secrets only.
mega_creds = [os.environ.get(k, "").strip() for k in
              ("MEGA_XTREAM_URL", "MEGA_XTREAM_USERNAME", "MEGA_XTREAM_PASSWORD")]
if all(mega_creds):
    try:
        mega_categories = prime_categories(*mega_creds)
        if mega_categories:
            mega_streams = prime_api(*mega_creds, "get_live_streams")
            add_prime_group(mega_streams, mega_categories, "Mega OTT")
        else:
            print("::warning::Mega OTT has no verified US Prime RAW or Prime Video category.")
    except RuntimeError:
        print("::warning::Mega OTT Prime lookup failed; check the account credentials or provider availability.")
elif any(mega_creds):
    print("::warning::Mega OTT credentials incomplete; no Mega entries added.")
else:
    print("[MEGA PRIME] optional credentials not configured.")


# Preserve every numeric stream ID. A distinct upstream XMLTV ID is usable
# as an additional alias only if unique across the entire provider.
def upstream_epg_id(row):
    value = str(row.get("epg_channel_id") or "").strip()
    if value.lower() in {"0", "none", "null", "undefined", "n/a"}:
        return ""
    return value if re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value) else ""

upstream_counts = Counter(upstream_epg_id(row) for row in provider.values())
prime_alias_ids = {}
for sid in prime_ids.intersection(provider):
    alias = upstream_epg_id(provider[sid])
    if alias and alias != sid and alias not in provider and alias not in wanted and upstream_counts[alias] == 1:
        prime_alias_ids[sid] = alias

print(f"[PRIME] configured/live matches: {len(prime_present)}; dynamically added: {prime_added}; unique XMLTV aliases: {len(prime_alias_ids)}")

matched_channels = []


for stream_id, data in wanted.items():


    if stream_id not in provider:


        print(

            f"NOT FOUND: "

            f"{stream_id} - "

            f"{data['cleaned_name']}"

        )


        continue


    matched_channels.append(

        {

            "stream_id":

            stream_id,


            "original_name":

            data["original_name"],


            "cleaned_name":

            data["cleaned_name"],


            "provider_name":

            provider[stream_id].get(

                "name",

                ""

            )

        }

    )


print(

    f"Matched channels: "

    f"{len(matched_channels)}"

)


# ---------------------------------
# Build XML
# ---------------------------------

tv = ET.Element(

    "tv",

    {

        "generator-info-name":

        "24/7"

    }

)


# ---------------------------------
# Create channels
# ---------------------------------

for channel_data in matched_channels:


    stream_id = channel_data[

        "stream_id"

    ]


    cleaned_name = channel_data[

        "cleaned_name"

    ]


    original_name = channel_data[

        "original_name"

    ]


    channel = ET.SubElement(

        tv,

        "channel",

        {

            "id":

            stream_id

        }

    )


    # Clean name shown in guide

    display = ET.SubElement(

        channel,

        "display-name"

    )


    display.text = cleaned_name


    # Original provider name remains
    # available as an alternate name
    # for matching purposes

    if original_name != cleaned_name:


        display_original = ET.SubElement(

            channel,

            "display-name"

        )


        display_original.text = original_name

    # Prime only: retain the configured names and add current provider names
    # for automatic matching without replacing the original numeric XMLTV ID.
    if stream_id in prime_ids:
        names = {item.text for item in channel.findall("display-name")}
        live_name = str(channel_data.get("provider_name") or "").strip()
        for value in (live_name, clean_channel_name(live_name), prime_raw_name(live_name) if stream_id in prime_raw_ids else ""):
            if value and value not in names:
                ET.SubElement(channel, "display-name").text = value
                names.add(value)


# ---------------------------------
# Generate Programming
# 14 Days / 336 Hours
# 2 Hour Blocks
# ---------------------------------

start_date = datetime.now(

    timezone.utc

).replace(

    hour=0,

    minute=0,

    second=0,

    microsecond=0

)


for channel_data in matched_channels:


    stream_id = channel_data[

        "stream_id"

    ]


    cleaned_name = channel_data[

        "cleaned_name"

    ]


    current = start_date


    # 14 days × 12 blocks per day
    # = 168 total 2-hour blocks

    for block in range(
        DAYS * 24 // BLOCK_HOURS
    ):


        stop = current + timedelta(

            hours=BLOCK_HOURS

        )


        programme = ET.SubElement(

            tv,

            "programme",

            {

                "start":

                current.strftime(

                    "%Y%m%d%H%M%S +0000"

                ),


                "stop":

                stop.strftime(

                    "%Y%m%d%H%M%S +0000"

                ),


                "channel":

                stream_id

            }

        )


        title = ET.SubElement(

            programme,

            "title"

        )


        title.text = cleaned_name


        desc = ET.SubElement(

            programme,

            "desc"

        )


        desc.text = cleaned_name


        current = stop


# ---------------------------------
# Prime-only alternate ID coverage and validation
# ---------------------------------

# An explicitly advertised, unique upstream XMLTV ID can also latch onto
# this guide; keep the original stream ID and all its schedule blocks.
if prime_alias_ids:
    logo_files = {}
    if os.path.isdir(PRIME_LOGOS):
        for filename in sorted(os.listdir(PRIME_LOGOS)):
            match = re.match(r"^(\d+)-", filename)
            if match and os.path.isfile(os.path.join(PRIME_LOGOS, filename)) and os.path.splitext(filename)[1].lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                logo_files.setdefault(match.group(1), filename)
    channel_index = {channel.get("id"): channel for channel in tv.findall("channel")}
    insert_at = len(channel_index)
    for sid, alias in sorted(prime_alias_ids.items()):
        copied = deepcopy(channel_index[sid])
        copied.set("id", alias)
        if sid in logo_files:
            ET.SubElement(copied, "icon", {"src": RAW_ROOT + quote(f"{PRIME_LOGOS}/{logo_files[sid]}", safe="/")})
        tv.insert(insert_at, copied)
        insert_at += 1
    for programme in tv.findall("programme"):
        alias = prime_alias_ids.get(programme.get("channel"))
        if alias:
            copied = deepcopy(programme)
            copied.set("channel", alias)
            tv.append(copied)

prime_expected = prime_ids.intersection(provider) | set(prime_alias_ids.values())
prime_counts = Counter(p.get("channel") for p in tv.findall("programme") if p.get("channel") in prime_expected)
blocks_expected = DAYS * 24 // BLOCK_HOURS
if any(prime_counts[sid] != blocks_expected for sid in prime_expected):
    raise RuntimeError("Prime schedule has missing blocks; refusing to publish")
print(f"[PRIME] {len(prime_expected)} XMLTV IDs with {blocks_expected} blocks each; {len(prime_ids - provider.keys())} configured IDs no longer returned")

# ---------------------------------
# Save XML
# ---------------------------------

tree = ET.ElementTree(

    tv

)


ET.indent(

    tree,

    space="  "

)


tree.write(

    OUTPUT_FILE,

    encoding="utf-8",

    xml_declaration=True

)


print("")

print(

    "Created:"

)


print(

    OUTPUT_FILE

)


print(

    f"Channels: "

    f"{len(matched_channels)}"

)


print(

    f"Days: "

    f"{DAYS}"

)


print(

    f"Hours: "

    f"{DAYS * 24}"

)


print(

    f"Block size: "

    f"{BLOCK_HOURS} hours"

)


print(

    f"Programmes per channel: "

    f"{DAYS * 24 // BLOCK_HOURS}"

)
