import os
import json
import re
import time
import random
from datetime import datetime, timedelta, timezone
import requests

# ============================================================
# SETTINGS
# ============================================================

SEREY_LOGIN = os.environ.get("SEREY_LOGIN", os.environ.get("SEREY_USERNAME", "mamun")).replace("@", "").strip()

# মামুন অ্যাকাউন্টের আসল পার্মানেন্ট টোকেন
FALLBACK_TOKEN = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJ0eXBlIjoicG9zdGluZyIsInVzZXJuYW1lIjoibWFtdW4iLCJwYXNzd29yZCI6IjVLNDhVSEF1a3JuTkNHUGVxeTczUkRNTlRBbm1HRm1RY2I4MzRrZUxNSndCQnpkWWJLQyIsImlhdCI6MTc5MDQyOTg0OH0.v5tdje9uHEQ6ckavhtAgQxQHEaPIqji1H09Jvk2uiTk"
SEREY_TOKEN = (os.environ.get("SEREY_TOKEN") or FALLBACK_TOKEN).strip()

SEREY_RPC_API = "https://api.serey.io/"
SEREY_TRENDING_API = "https://serey.io/api/posts/trending"
SEREY_VOTE_API = "https://serey.io/api/votes/up"
SEREY_PROFILE_URL = f"https://serey.io/authors/{SEREY_LOGIN}"

VOTED_FILE = "voted_posts.json"
MIN_VOTING_POWER = 80.0        # ৮০%-এর নিচে নামলে ভোট বন্ধ থাকবে
VOTE_WEIGHT = 50               # ৫০% পাওয়ারে ভোট দেবে (চাইলে 100 দিতে পারেন)
DAILY_RANDOM_LIMIT = 8         # প্রতিদিন ৮ জন র‍্যান্ডম ইউজার
MAX_SELF_PER_RUN = 2           # প্রতি রানে সর্বোচ্চ নিজের কয়টি নতুন পোস্টে ভোট দেবে
DELAY_SECONDS = 5              # প্রতি ভোটের মাঝখানে বিরতি

# মালয়েশিয়া সময় (UTC+8) অনুযায়ী দিনের হিসাব
MYT = timezone(timedelta(hours=8))

BASE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:156.0) Gecko/20100101 Firefox/156.0",
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://serey.io",
    "Referer": "https://serey.io/",
}

# ============================================================
# CHECK REAL-TIME VOTING POWER
# ============================================================

def get_voting_power(username):
    calls = [
        {"id": 1, "jsonrpc": "2.0", "method": "call", "params": ["database_api", "get_accounts", [[username]]]},
        {"id": 2, "jsonrpc": "2.0", "method": "condenser_api.get_accounts", "params": [[username]]},
    ]
    account = None
    for payload in calls:
        try:
            r = requests.post(SEREY_RPC_API, json=payload, timeout=20)
            r.raise_for_status()
            res = r.json().get("result")
            if isinstance(res, list) and len(res) > 0:
                account = res[0]
                break
        except Exception:
            pass

    if not account:
        return None

    raw_vp = float(account.get("voting_power", 0))
    last_vote_str = account.get("last_vote_time", "")
    if not last_vote_str:
        return round(raw_vp / 100.0, 2)

    now_utc = datetime.now(timezone.utc)
    try:
        r_prop = requests.post(
            SEREY_RPC_API,
            json={"id": 0, "jsonrpc": "2.0", "method": "call", "params": ["database_api", "get_dynamic_global_properties", []]},
            timeout=15
        )
        prop_time = r_prop.json().get("result", {}).get("time")
        if prop_time:
            now_utc = datetime.strptime(prop_time, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except Exception:
        pass

    last_vote_utc = datetime.strptime(last_vote_str, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    seconds_elapsed = max(0.0, (now_utc - last_vote_utc).total_seconds())
    regenerated = (10000.0 * seconds_elapsed) / 432000.0  # ৫ দিনে ১০০% রিচার্জ হয়
    current_vp = min(10000.0, raw_vp + regenerated) / 100.0
    return round(current_vp, 2)

def has_enough_power():
    vp = get_voting_power(SEREY_LOGIN)
    if vp is None:
        print("⚠ Voting Power চেক করা যায়নি! নিরাপত্তার জন্য ভোট বন্ধ রাখা হলো।", flush=True)
        return False
    print(f"⚡ Current Voting Power: {vp}% (Minimum required: {MIN_VOTING_POWER}%)", flush=True)
    if vp < MIN_VOTING_POWER:
        print(f"⛔ Voting Power {MIN_VOTING_POWER}%-এর নিচে ({vp}%) — ভোট বন্ধ রাখা হলো!", flush=True)
        return False
    return True

# ============================================================
# VOTED RECORDS FILE
# ============================================================

def load_voted():
    default = {"voted_posts": [], "daily_random_authors": {}}
    if not os.path.exists(VOTED_FILE):
        return default
    try:
        with open(VOTED_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {
                "voted_posts": data.get("voted_posts", []),
                "daily_random_authors": data.get("daily_random_authors", {}),
            }
    except Exception:
        pass
    return default

def save_voted(data):
    cutoff = (datetime.now(MYT) - timedelta(days=7)).strftime("%Y-%m-%d")
    daily = {k: v for k, v in data.get("daily_random_authors", {}).items() if k >= cutoff}
    data["daily_random_authors"] = daily

    temp_file = VOTED_FILE + ".tmp"
    with open(temp_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(temp_file, VOTED_FILE)

# ============================================================
# FETCH POSTS
# ============================================================

def get_trending_posts():
    all_posts = []
    seen = set()
    for offset in [0, 30, 60]:
        try:
            r = requests.get(
                SEREY_TRENDING_API,
                params={"limit": 30, "offset": offset},
                headers=BASE_HEADERS,
                timeout=30
            )
            r.raise_for_status()
            data = r.json()
            posts = data.get("posts", [])
            if not posts:
                break
            for p in posts:
                pid = f"{p.get('author')}/{p.get('permlink')}"
                if p.get("author") and p.get("permlink") and pid not in seen:
                    seen.add(pid)
                    all_posts.append(p)
        except Exception as e:
            print(f"⚠ Failed to fetch trending (offset={offset}): {e}", flush=True)
            break
    return all_posts

def get_self_permlinks(trending_posts):
    permlinks = []
    seen = set()
    reserved = {"followers", "following", "wallet", "comments", "replies", "settings", "feed", "posts"}

    try:
        r = requests.get(SEREY_PROFILE_URL, headers={"User-Agent": BASE_HEADERS["User-Agent"]}, timeout=30)
        if r.status_code == 200:
            matches = re.findall(rf'/authors/{re.escape(SEREY_LOGIN)}/([a-zA-Z0-9-]+)', r.text)
            matches += re.findall(
                rf'\\?"author\\?"\s*:\s*\\?"{re.escape(SEREY_LOGIN)}\\?"[^}}]{{0,300}}?\\?"permlink\\?"\s*:\s*\\?"([a-zA-Z0-9-]+)\\?"',
                r.text
            )
            for slug in matches:
                if slug not in reserved and len(slug) > 5 and slug not in seen:
                    seen.add(slug)
                    permlinks.append(slug)
    except Exception as e:
        print(f"⚠ Failed to fetch profile page: {e}", flush=True)

    for p in trending_posts:
        if p.get("author") == SEREY_LOGIN:
            slug = p.get("permlink")
            if slug and slug not in seen:
                seen.add(slug)
                permlinks.append(slug)

    return permlinks

# ============================================================
# VOTE API
# ============================================================

def upvote_post(token, author, permlink):
    headers = {
        **BASE_HEADERS,
        "Content-Type": "application/json; charset=UTF-8",
        "authorization": f"Bearer {token}",
        "Referer": f"https://serey.io/authors/{author}/{permlink}",
        "Cookie": f'serey_no_cookie_notice_seen=1; serey_new_jwt_auth_token={{"token":"{token}","username":"{SEREY_LOGIN}"}}'
    }
    payload = {
        "author": author,
        "permlink": permlink,
        "vote_type": "post",
        "weight": VOTE_WEIGHT,
    }

    try:
        r = requests.post(SEREY_VOTE_API, json=payload, headers=headers, timeout=(15, 60))
        print(f"Vote [{author}/{permlink}] -> HTTP {r.status_code}: {r.text[:180]}", flush=True)
        if r.status_code in [200, 201]:
            try:
                res_json = r.json()
                return bool(res_json.get("status", True)), r.text
            except Exception:
                return True, r.text
        return False, r.text
    except requests.exceptions.RequestException as e:
        print(f"✗ Vote error [{author}/{permlink}]: {e}", flush=True)
        return False, str(e)

def is_low_power_error(resp_text):
    lower = resp_text.lower()
    return "power" in lower or "less than" in lower

# ============================================================
# MAIN
# ============================================================

def main():
    print("=" * 60)
    print("SEREY AUTO VOTE (MIN 80% POWER + SELF + 8 RANDOM DAILY)")
    print("=" * 60)

    token = SEREY_TOKEN
    if not token:
        print("❌ Missing SEREY_TOKEN!", flush=True)
        return

    # শুরুতেই Voting Power ৮০%+ আছে কি না চেক করা
    if not has_enough_power():
        return

    data = load_voted()
    voted_set = set(data["voted_posts"])
    today_str = datetime.now(MYT).strftime("%Y-%m-%d")
    today_random_authors = data["daily_random_authors"].get(today_str, [])

    print(f"Account: @{SEREY_LOGIN} | Date (MYT): {today_str}", flush=True)
    print(f"Random users voted today: {len(today_random_authors)}/{DAILY_RANDOM_LIMIT}", flush=True)

    trending_posts = get_trending_posts()
    print(f"Fetched {len(trending_posts)} trending posts.", flush=True)

    changed = False
    low_power = False

    # --------------------------------------------------------
    # ১) নিজের পোস্টে ভোট দেওয়া (Self-Vote)
    # --------------------------------------------------------
    self_permlinks = get_self_permlinks(trending_posts)
    self_voted_now = 0

    for permlink in self_permlinks:
        if self_voted_now >= MAX_SELF_PER_RUN:
            break
        pid = f"{SEREY_LOGIN}/{permlink}"
        if pid in voted_set:
            continue

        if not has_enough_power():
            low_power = True
            break

        print(f"\n-> Voting on OWN post: {pid}", flush=True)
        ok, resp_text = upvote_post(token, SEREY_LOGIN, permlink)
        if is_low_power_error(resp_text):
            print("⚠ সার্ভার পাওয়ার কম দেখাচ্ছে! ভোট বন্ধ করা হলো।", flush=True)
            low_power = True
            break
        if ok or "already" in resp_text.lower():
            voted_set.add(pid)
            changed = True
            self_voted_now += 1
        time.sleep(DELAY_SECONDS)

    # --------------------------------------------------------
    # ২) প্রতিদিন ৮ জন র‍্যান্ডম ইউজারের পোস্টে ভোট দেওয়া
    # --------------------------------------------------------
    remaining = DAILY_RANDOM_LIMIT - len(today_random_authors)
    if low_power:
        pass
    elif remaining <= 0:
        print("\n✓ আজকের ৮ জন র‍্যান্ডম ইউজারের ভোট ইতিমধ্যে সম্পন্ন হয়েছে।", flush=True)
    else:
        candidates = []
        for p in trending_posts:
            author = p.get("author", "")
            permlink = p.get("permlink", "")
            pid = f"{author}/{permlink}"
            voters = p.get("voters", []) or []

            if not author or not permlink:
                continue
            if author == SEREY_LOGIN:
                continue
            if not p.get("allow_vote", True):
                continue
            if pid in voted_set or SEREY_LOGIN in voters:
                continue
            if author in today_random_authors:
                continue

            candidates.append((author, permlink, pid))

        random.shuffle(candidates)

        picked_authors = set(today_random_authors)
        voted_random_now = 0

        for author, permlink, pid in candidates:
            if voted_random_now >= remaining:
                break
            if author in picked_authors:
                continue

            if not has_enough_power():
                break

            print(f"\n-> Voting on RANDOM user ({len(today_random_authors) + 1}/{DAILY_RANDOM_LIMIT}): {pid}", flush=True)
            ok, resp_text = upvote_post(token, author, permlink)
            if is_low_power_error(resp_text):
                print("⚠ সার্ভার পাওয়ার কম দেখাচ্ছে! আজকের মতো এখানেই থামানো হলো।", flush=True)
                break
            if ok:
                voted_set.add(pid)
                picked_authors.add(author)
                today_random_authors.append(author)
                voted_random_now += 1
                changed = True
            elif "already" in resp_text.lower():
                voted_set.add(pid)
                changed = True

            time.sleep(DELAY_SECONDS)

    if changed:
        data["voted_posts"] = sorted(voted_set)
        data["daily_random_authors"][today_str] = today_random_authors
        save_voted(data)
        print("\n✓ Updated voted_posts.json successfully.", flush=True)
    else:
        print("\nNo new votes were recorded.", flush=True)

if __name__ == "__main__":
    main()
