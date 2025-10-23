#!/usr/bin/env python3
"""
multi_account_stake_auto_claim_with_cooldown.py

Stylish terminal output version.
"""
import requests, json, base64, threading, time, traceback
from datetime import datetime, timezone

# === CONFIG ===
USERS_URL = "https://p.cash/miniapp/users"
TAPS_URL = "https://p.cash/miniapp/taps"
STAKINGS_URL = "https://p.cash/miniapp/stakings"
SIGNS_FILE = "signs.txt"

HEADERS_BASE = {
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json",
    "Origin": "https://game.p.cash",
    "Referer": "https://game.p.cash/",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
}

COOLDOWN_SECONDS = 1 * 3600 + 10 * 60
STAKE_DURATION = 8 * 3600 + 10 * 60
SHORT_RETRY = 30
CYCLE_DELAY = 2
THREAD_START_STAGGER = 1
REQUEST_TIMEOUT = 25

# === COLORS ===
class c:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    CYAN = "\033[96m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    RED = "\033[91m"

# === UTIL ===
def ts():
    return datetime.now(timezone.utc).astimezone().isoformat()

def log(i, msg_type, *args):
    """Stylish logging"""
    color_map = {
        "INFO": c.CYAN,
        "SUCCESS": c.GREEN,
        "WARN": c.YELLOW,
        "ERROR": c.RED
    }
    color = color_map.get(msg_type.upper(), c.CYAN)
    print(f"{c.BOLD}[{ts()}] [THREAD-{i}]{c.RESET} {color}{msg_type.upper():<7}{c.RESET} " + " ".join(str(a) for a in args))

def decode_jwt_payload(jwt_token):
    try:
        parts = jwt_token.split(".")
        if len(parts) < 2:
            return {}
        payload_b64 = parts[1] + "=" * (-len(parts[1]) % 4)
        return json.loads(base64.urlsafe_b64decode(payload_b64.encode()))
    except Exception:
        return {}

# === NETWORK ACTIONS ===
def login_and_get_token(sign, i):
    try:
        r = requests.post(USERS_URL, headers=HEADERS_BASE, json={"sign": sign}, timeout=REQUEST_TIMEOUT)
        r.raise_for_status()
    except Exception as e:
        log(i, "ERROR", "LOGIN request exception:", e)
        return None, None
    try:
        j = r.json()
        tokens = j.get("tokens", {})
        access = tokens.get("accessToken")
        user = j.get("user", {})
        return access, user
    except Exception:
        log(i, "ERROR", "LOGIN returned non-json:", r.text[:300])
        return None, None

def do_tap(amount, auth_headers, i):
    try:
        r = requests.post(TAPS_URL, headers=auth_headers, json={"amount": amount}, timeout=REQUEST_TIMEOUT)
        if r.status_code in (200, 201):
            return True, r.json()
        else:
            return False, r.json() if 'application/json' in r.headers.get('Content-Type','') else r.text
    except Exception as e:
        return False, str(e)

def post_stake(auth_headers, i):
    try:
        r = requests.post(STAKINGS_URL, headers=auth_headers, timeout=REQUEST_TIMEOUT)
        if r.status_code in (200, 201):
            return True, r.json()
        else:
            return False, r.json() if 'application/json' in r.headers.get('Content-Type','') else r.text
    except Exception as e:
        return False, str(e)

def patch_claim_stake(auth_headers, i):
    try:
        r = requests.patch(STAKINGS_URL, headers=auth_headers, timeout=REQUEST_TIMEOUT)
        if r.status_code == 200:
            return True, r.json()
        else:
            return False, r.json() if 'application/json' in r.headers.get('Content-Type','') else r.text
    except Exception as e:
        return False, str(e)

# === BACKGROUND CLAIM WORKER ===
def schedule_claim(auth_headers, account_index, delay_sec):
    def _worker():
        log(account_index, "INFO", f"[claim-scheduler] Sleeping {delay_sec}s before PATCH claim...")
        time.sleep(delay_sec)
        log(account_index, "INFO", "[claim-scheduler] Attempting PATCH /miniapp/stakings (claim)...")
        ok, resp = patch_claim_stake(auth_headers, account_index)
        if ok:
            log(account_index, "SUCCESS", "[claim-scheduler] PATCH claim OK:", json.dumps(resp) if isinstance(resp,(dict,list)) else resp)
        else:
            log(account_index, "ERROR", "[claim-scheduler] PATCH claim FAILED:", resp)
    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    return t

# === ACCOUNT WORKER ===
def process_account(account_sign, account_index):
    i = account_index
    while True:
        try:
            log(i, "INFO", "Starting account cycle: logging in...")
            access, user = login_and_get_token(account_sign, i)
            if not access:
                log(i, "WARN", "Login failed; retrying in", SHORT_RETRY, "s")
                time.sleep(SHORT_RETRY)
                continue

            username = user.get("username") or user.get("firstName") or "unknown"
            claims = decode_jwt_payload(access)
            exp_ts = claims.get("exp")
            exp_str = datetime.fromtimestamp(exp_ts, tz=timezone.utc).isoformat() if exp_ts else "unknown"
            log(i, "SUCCESS", f"Logged in as {username} | token exp {exp_str}")

            auth_headers = dict(HEADERS_BASE)
            auth_headers["Authorization"] = f"Bearer {access}"

            ok1, resp1 = do_tap(1, auth_headers, i)
            if not ok1:
                body_text = json.dumps(resp1) if isinstance(resp1,(dict,list)) else str(resp1)
                if "tap energy low" in body_text:
                    log(i, "WARN", "Detected 'tap energy low' -> POST staking.")
                    s_ok, s_resp = post_stake(auth_headers, i)
                    log(i, "SUCCESS" if s_ok else "ERROR", "POST /miniapp/stakings:", s_resp)
                    schedule_claim(auth_headers, i, STAKE_DURATION)
                    log(i, "INFO", f"Cooldown for {COOLDOWN_SECONDS}s before resuming taps...")
                    time.sleep(COOLDOWN_SECONDS)
                    continue
                else:
                    log(i, "WARN", f"tap(1) error, retry in {SHORT_RETRY}s:", body_text)
                    time.sleep(SHORT_RETRY)
                    continue

            energy = int(resp1.get("energy",0)) if isinstance(resp1, dict) else 0
            log(i, "SUCCESS", f"taps(1) success -> energy={energy} | balance={(resp1.get('balance') if isinstance(resp1,dict) else 'n/a')}")

            if energy > 0:
                ok2, resp2 = do_tap(energy, auth_headers, i)
                if not ok2:
                    body_text = json.dumps(resp2) if isinstance(resp2,(dict,list)) else str(resp2)
                    if "tap energy low" in body_text:
                        log(i, "WARN", "Detected 'tap energy low' on second tap -> POST staking.")
                        s_ok, s_resp = post_stake(auth_headers, i)
                        log(i, "SUCCESS" if s_ok else "ERROR", "POST /miniapp/stakings:", s_resp)
                        schedule_claim(auth_headers, i, STAKE_DURATION)
                        log(i, "INFO", f"Cooldown for {COOLDOWN_SECONDS}s before resuming taps...")
                        time.sleep(COOLDOWN_SECONDS)
                        continue
                    else:
                        log(i, "WARN", f"taps({energy}) error, retry in {SHORT_RETRY}s", body_text)
                        time.sleep(SHORT_RETRY)
                        continue
                else:
                    energy = int(resp2.get("energy",0)) if isinstance(resp2, dict) else 0
                    log(i, "SUCCESS", f"taps({energy}) result -> energy now={energy} | balance={(resp2.get('balance') if isinstance(resp2,dict) else 'n/a')}")

            if energy == 0:
                log(i, "INFO", "Energy 0 after taps -> POST staking.")
                s_ok, s_resp = post_stake(auth_headers, i)
                log(i, "SUCCESS" if s_ok else "ERROR", "POST /miniapp/stakings:", s_resp)
                schedule_claim(auth_headers, i, STAKE_DURATION)
                log(i, "INFO", f"Cooldown for {COOLDOWN_SECONDS}s before resuming taps...")
                time.sleep(COOLDOWN_SECONDS)
                continue

            time.sleep(CYCLE_DELAY)

        except Exception as e:
            log(i, "ERROR", "Unexpected exception in account loop:", str(e))
            traceback.print_exc()
            time.sleep(SHORT_RETRY)

# === MAIN ===
def main():
    try:
        with open(SIGNS_FILE, "r", encoding="utf-8") as f:
            signs = [line.strip() for line in f if line.strip()]
    except FileNotFoundError:
        print(c.RED + "ERROR: signs.txt not found." + c.RESET)
        return

    if not signs:
        print(c.RED + "ERROR: signs.txt is empty." + c.RESET)
        return

    print(f"{c.BOLD}[{ts()}] Starting {len(signs)} account threads...{c.RESET}")
    threads = []
    for idx, sign in enumerate(signs, start=1):
        t = threading.Thread(target=process_account, args=(sign, idx), daemon=True)
        t.start()
        threads.append(t)
        time.sleep(THREAD_START_STAGGER)

    try:
        while True:
            time.sleep(60)
    except KeyboardInterrupt:
        print(c.YELLOW + "\nInterrupted by user — exiting. Daemon threads will stop." + c.RESET)

if __name__ == "__main__":
    main()
