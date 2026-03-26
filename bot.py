#!/usr/bin/env python3
import requests
import cloudscraper
import re
import uuid
import random
import string
import json
import time
import csv
import os
import threading
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from colorama import init, Fore, Style

init(autoreset=True)

# ─────────────────────────────────────────────────────────────
# DATAIMPULSE PROXY CONFIG
#
# STRATEGY:
#   Account 1 (creation + all 3 resends) → country_A IP (sticky)
#   Account 2 (creation + all 3 resends) → country_B IP (sticky)
#   Account 3 (creation + all 3 resends) → country_C IP (sticky)
#   ...and so on, cycling through PROXY_COUNTRIES
#
# This way each full account uses ONE fresh IP,
# so Withings never sees repeated requests from same IP.
# ─────────────────────────────────────────────────────────────
PROXY_USER_BASE = "810c8eb1814a6f3757b6"
PROXY_PASS      = "4fcafedac8d3fcce"
PROXY_HOST      = "gw.dataimpulse.com"
PROXY_PORT      = "823"

PROXY_COUNTRIES = [
    "al", "dz", "ao", "am", "au", "bd",
    "ca", "do", "sa", "se", "ch", "tr",
    "ae", "gb", "us"
]

def make_proxy(country_code):
    """Build sticky country proxy URL."""
    username = PROXY_USER_BASE + "__cr." + country_code
    return "http://" + username + ":" + PROXY_PASS + "@" + PROXY_HOST + ":" + PROXY_PORT

def get_proxy_dict(country_code):
    p = make_proxy(country_code)
    return {'http': p, 'https': p}


class WithingsSignup:
    def __init__(self):
        self.accounts_file = "withings_accounts.txt"
        self.phone_numbers_file = "Numbers.csv"
        self.base_url = "https://account.withings.com"
        self.scale_url = "https://scalews.withings.com"
        self.ryzen_api = "https://www.ryzenmail.com/api"
        self.lock = threading.Lock()
        self.success_count = 0
        self.failed_count = 0
        self.total = 0
        self.start_time = 0
        self.USE_PROXY = True
        self.DEBUG = True

        # Global country rotation counter (thread-safe)
        self._country_idx = 0
        self._country_lock = threading.Lock()

        self.BROWSER_TYPES = [
            {'browser': 'chrome',  'platform': 'windows', 'desktop': True},
            {'browser': 'chrome',  'platform': 'linux',   'desktop': True},
            {'browser': 'firefox', 'platform': 'windows', 'desktop': True},
            {'browser': 'chrome',  'platform': 'android', 'mobile':  True},
        ]

        self.USER_AGENTS = {
            'chrome': [
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            ],
            'firefox': [
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
            ],
        }

        self.SCREENS   = [(1920,1080),(1366,768),(1536,864),(375,812),(390,844)]
        self.TIMEZONES = ['America/New_York','Europe/London','Asia/Kolkata','Australia/Sydney']
        self.LANGUAGES = ['en-US,en;q=0.9','en-GB,en;q=0.9','fr-FR,fr;q=0.9,en;q=0.8']

        self.country_names = self.load_country_codes()

    def debug_print(self, msg, data=None):
        if self.DEBUG:
            print(Fore.YELLOW + "[DEBUG] " + str(msg) + Style.RESET_ALL)
            if data:
                print(Fore.CYAN + str(data)[:1000] + Style.RESET_ALL)

    def load_country_codes(self):
        return {
            '1':'US','44':'GB','91':'IN','49':'DE','33':'FR','255':'TZ',
            '374':'AM','244':'AO','7':'RU','34':'ES','39':'IT','55':'BR',
            '86':'CN','81':'JP','82':'KR','61':'AU','64':'NZ','27':'ZA',
            '234':'NG','254':'KE','92':'PK','880':'BD','94':'LK',
        }

    def assign_country_for_account(self):
        """
        Each account gets ONE country assigned at start.
        ALL steps of that account (creation + resends) use this same country.
        Next account gets next country in cycle.
        """
        with self._country_lock:
            c = PROXY_COUNTRIES[self._country_idx % len(PROXY_COUNTRIES)]
            self._country_idx += 1
            return c

    def generate_identity(self):
        browser_cfg = random.choice(self.BROWSER_TYPES)
        browser_name = browser_cfg['browser'].capitalize()
        ua_list = self.USER_AGENTS.get(browser_cfg['browser'], self.USER_AGENTS['chrome'])
        user_agent = random.choice(ua_list)
        width, height = random.choice(self.SCREENS)
        session_id = uuid.uuid4().hex[:16]
        visitor_id = (str(random.randint(1000000000,9999999999)) + "." +
                      str(random.randint(1000000000,9999999999)))
        return {
            'browser_cfg': browser_cfg,
            'browser_name': browser_name,
            'user_agent': user_agent,
            'screen_width': width,
            'screen_height': height,
            'is_mobile': browser_cfg.get('mobile', False),
            'timezone': random.choice(self.TIMEZONES),
            'language': random.choice(self.LANGUAGES),
            'session_id': session_id,
            'visitor_id': visitor_id,
        }

    def create_session(self, identity, proxy_dict=None):
        try:
            session = cloudscraper.create_scraper(browser=identity['browser_cfg'], delay=5)
        except Exception:
            session = cloudscraper.create_scraper()

        session.headers.update({
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
            'Accept-Encoding': 'gzip, deflate, br',
            'Accept-Language': identity['language'],
            'Cache-Control': 'no-cache',
            'Connection': 'keep-alive',
            'DNT': '1',
            'Upgrade-Insecure-Requests': '1',
            'User-Agent': identity['user_agent'],
        })

        if proxy_dict:
            session.proxies = proxy_dict

        session.cookies.set('_ga', 'GA1.1.' + identity['visitor_id'], domain='.withings.com')
        session.cookies.set('session_id', identity['session_id'], domain='.withings.com')
        return session

    def human_delay(self, min_sec=1, max_sec=3):
        time.sleep(random.uniform(min_sec, max_sec))

    def print_question(self):
        print("\n" + Fore.CYAN + "="*70 + Style.RESET_ALL)
        print(Fore.YELLOW + "PROXY MODE" + Style.RESET_ALL)
        print(Fore.CYAN + "="*70 + Style.RESET_ALL)
        print("1. DataImpulse Rotating Proxy (recommended)")
        print("2. No Proxy (may hit rate limits)")
        while True:
            try:
                choice = input("Choose [1/2]: ").strip()
                if choice == '1':
                    self.USE_PROXY = True
                    print(Fore.GREEN + "Using DataImpulse rotating proxies" + Style.RESET_ALL)
                    break
                elif choice == '2':
                    self.USE_PROXY = False
                    print(Fore.YELLOW + "Running without proxy" + Style.RESET_ALL)
                    break
                else:
                    print(Fore.RED + "Invalid" + Style.RESET_ALL)
            except:
                pass

    def load_phones(self):
        phones = []
        try:
            with open(self.phone_numbers_file, 'r', encoding='utf-8') as file:
                reader = csv.reader(file)
                next(reader)
                for row in reader:
                    if row and len(row) > 2:
                        phone = row[2].strip()
                        if phone:
                            phones.append({'number': phone, 'country': row[0] if row else "Unknown"})
        except:
            pass
        return phones

    def detect_country(self, phone):
        clean = ''.join(filter(str.isdigit, phone))
        for length in range(4, 0, -1):
            if len(clean) >= length:
                code = clean[:length]
                if code in self.country_names:
                    return code, self.country_names[code]
        code = clean[:3] if len(clean) >= 3 else clean
        return code, code

    def format_phone(self, phone):
        clean = ''.join(filter(str.isdigit, phone))
        return "+" + clean

    # ─────────── RyzenMail ───────────
    def create_ryzen(self, proxy_dict=None):
        url = self.ryzen_api + "/register"
        headers = {'Content-Type': 'application/json', 'User-Agent': 'Mozilla/5.0'}
        payload = {
            "device_id": uuid.uuid4().hex[:15],
            "platform": "android",
            "fcm_token": 'cD_' + ''.join(random.choices(string.ascii_letters + string.digits, k=50))
        }
        try:
            r = requests.post(url, json=payload, headers=headers, proxies=proxy_dict, timeout=15)
            if r.status_code == 200:
                return r.json().get('auth_token')
        except:
            pass
        return None

    def gen_email(self, token, proxy_dict=None):
        url = self.ryzen_api + "/generate_address"
        headers = {'Content-Type': 'application/json',
                   'Authorization': 'Bearer ' + token, 'User-Agent': 'Mozilla/5.0'}
        try:
            r = requests.get(url, headers=headers, proxies=proxy_dict, timeout=15)
            if r.status_code == 200:
                return r.json().get('address')
        except:
            pass
        return None

    def check_otp(self, token, proxy_dict=None):
        url = self.ryzen_api + "/inbox?page=1&limit=10"
        headers = {'Content-Type': 'application/json',
                   'Authorization': 'Bearer ' + token, 'User-Agent': 'Mozilla/5.0'}
        try:
            r = requests.get(url, headers=headers, proxies=proxy_dict, timeout=15)
            if r.status_code == 200:
                mails = r.json().get('mails', [])
                for mail in reversed(mails):
                    if 'withings' in mail.get('from', '').lower():
                        body = mail.get('body_text', '')
                        match = re.search(r'code:?\s*(\d{8})', body, re.I)
                        if match:
                            return match.group(1)
        except:
            pass
        return None

    def resend_email_otp(self, sess, email, identity):
        try:
            url = self.scale_url + "/cgi-bin/v2/account"
            headers = {
                'Accept': '*/*',
                'Accept-Language': identity['language'],
                'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
                'Origin': 'https://account.withings.com',
                'Referer': 'https://account.withings.com/',
                'User-Agent': identity['user_agent'],
            }
            data = {
                'email': email, 'appfsm': 'web',
                'redirect_uri': self.base_url + '/new_workflow/email_check?appname=www&r=https%3A%2F%2Fwww.withings.com%2Fin%2Fen%2Faccount%2Flogin%2Fsuccess',
                'no_jwt': 'true', 'appname': 'account',
                'appliver': '0c63fe68', 'apppfm': 'web', 'action': 'createshortcode'
            }
            r = sess.post(url, headers=headers, data=data, timeout=15)
            return r.status_code == 200
        except:
            return False

    def get_csrf_from_html(self, html):
        match = re.search(r'csrf_token["\']?\s*[:=]\s*["\']([^"\']+)["\']', html)
        if match:
            return match.group(1)
        match = re.search(r'<input[^>]*name=["\']csrf_token["\'][^>]*value=["\']([^"\']+)["\']', html)
        if match:
            return match.group(1)
        return None

    # ─────────────────────────────────────────────────────────────
    # send_whatsapp_codes — uses the SAME proxy_dict passed in
    # (same country IP as account creation)
    # ─────────────────────────────────────────────────────────────
    def send_whatsapp_codes(self, sess, fphone, identity, proxy_dict=None):
        print("\n" + "="*50)
        print(Fore.MAGENTA + "WHATSAPP START" + Style.RESET_ALL)
        print("="*50)

        # Step 1
        print("\n  [STEP 1] Phone channel page...")
        channel_url = self.base_url + "/account/choose_phone_channel"
        r = sess.get(channel_url, timeout=30)
        self.debug_print("Channel status: " + str(r.status_code))
        self.human_delay(1, 2)

        # Step 2: Enable WhatsApp
        print("  [STEP 2] Enabling WhatsApp...")
        channel_csrf = self.get_csrf_from_html(r.text)
        if channel_csrf:
            r2 = sess.post(channel_url,
                           data={'csrf_token': channel_csrf, 'whatsapp': 'on'}, timeout=30)
            self.debug_print("Enable channel: " + str(r2.status_code))
            print("  WhatsApp enabled")
        self.human_delay(1, 2)

        # Step 3: code_verification — first code triggered
        print("\n  [STEP 3] Code verification page...")
        code_url = self.base_url + "/account/code_verification"
        r = sess.get(code_url,
                     params={'r': 'https://www.withings.com/in/en/account/profil',
                             'b': '2fa', 'channel': 'whatsapp'},
                     allow_redirects=True, timeout=30)
        self.debug_print("Code page status: " + str(r.status_code))
        self.debug_print("Code page URL: " + str(r.url))
        print("  First WhatsApp code sent")

        csrf_token = self.get_csrf_from_html(r.text)
        if not csrf_token:
            for cookie in sess.cookies:
                if 'csrf' in cookie.name.lower():
                    csrf_token = cookie.value
                    break

        if not csrf_token:
            print("  No CSRF found")
            return 0

        self.debug_print("CSRF: " + str(csrf_token))

        # Phone cookie
        encoded_phone = requests.utils.quote(fphone)
        sess.cookies.set('phone', encoded_phone, domain='account.withings.com')

        self.human_delay(3, 5)

        # Step 4: Resend — SAME proxy_dict (same IP as account creation)
        print("\n  [STEP 4] Sending resend codes (same IP as account)...")

        resend_success = 0
        resend_referer = (self.base_url +
                          "/account/code_verification"
                          "?r=https%3A%2F%2Fwww.withings.com%2Fin%2Fen%2Faccount%2Fprofil"
                          "&b=2fa&channel=whatsapp")

        resend_headers = {
            'Accept': '*/*',
            'Accept-Language': identity['language'],
            'Connection': 'keep-alive',
            'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
            'Origin': 'https://account.withings.com',
            'Referer': resend_referer,
            'Sec-Fetch-Dest': 'empty',
            'Sec-Fetch-Mode': 'cors',
            'Sec-Fetch-Site': 'same-origin',
            'User-Agent': identity['user_agent'],
            'X-Requested-With': 'XMLHttpRequest',
        }

        for i in range(1, 4):
            print("\n    [Resend " + str(i) + "/3]")

            try:
                # Use requests.post with same proxy + session cookies
                r = requests.post(
                    self.base_url + "/account/send_code_again",
                    params={'r': 'https://www.withings.com/in/en/account/profil',
                            'b': '2fa', 'channel': 'whatsapp'},
                    data={'csrf_token': csrf_token, 'partner_invite_program': 'false'},
                    headers=resend_headers,
                    cookies=sess.cookies,
                    proxies=proxy_dict,   # SAME country proxy as account creation
                    timeout=30
                )

                self.debug_print("Resend " + str(i) + " status: " + str(r.status_code))
                self.debug_print("Resend " + str(i) + " response: " + r.text[:300])

                if r.status_code == 200:
                    try:
                        resp = r.json()
                        if resp.get('status') == 0:
                            print("    " + Fore.GREEN + "Sent!" + Style.RESET_ALL)
                            resend_success += 1
                        elif resp.get('status') == 556:
                            errors = resp.get('errors', [])
                            print("    " + Fore.RED + "Rate limited (556): " + str(errors) + Style.RESET_ALL)
                            print("    Waiting 15s...")
                            time.sleep(15)
                        else:
                            print("    Status: " + str(resp.get('status')) + " | " + str(resp))
                    except:
                        if 'success' in r.text.lower() or 'sent' in r.text.lower():
                            print("    Sent!")
                            resend_success += 1
                        else:
                            print("    Failed: " + r.text[:100])
                else:
                    print("    HTTP " + str(r.status_code))

            except Exception as e:
                print("    Exception: " + str(e))

            if i < 3:
                self.human_delay(4, 7)

        print("\n" + "="*50)
        print(Fore.MAGENTA + "WHATSAPP END — " + str(resend_success) + "/3 sent" + Style.RESET_ALL)
        print("="*50)
        return resend_success

    def process(self, data, idx, total):
        phone = data['number']
        fphone = self.format_phone(phone)
        clean_phone = ''.join(filter(str.isdigit, phone))
        country_code, country_name = self.detect_country(clean_phone)
        identity = self.generate_identity()

        # ─────────────────────────────────────────────────────
        # ONE country assigned per account — used for ALL steps
        # ─────────────────────────────────────────────────────
        if self.USE_PROXY:
            acc_country = self.assign_country_for_account()
            proxy_dict  = get_proxy_dict(acc_country)
            proxy_label = "DataImpulse/" + acc_country.upper()
        else:
            proxy_dict  = None
            proxy_label = "No Proxy"

        print("\n" + "="*60)
        print("[" + str(idx) + "/" + str(total) + "] " + fphone + " (" + country_name + ")")
        print("IP Country: " + Fore.CYAN + proxy_label + Style.RESET_ALL)
        print("Browser:    " + identity['browser_name'])
        print("Screen:     " + str(identity['screen_width']) + "x" + str(identity['screen_height']))
        print("Lang:       " + identity['language'])
        print("="*60)

        # Session uses same proxy
        sess = self.create_session(identity, proxy_dict)

        try:
            # 1. RyzenMail
            print("\n[1/5] RyzenMail...")
            token = self.create_ryzen(proxy_dict)
            if not token:
                print("Failed"); self._fail(); return False
            print("Created")

            # 2. Email
            print("\n[2/5] Email...")
            email = self.gen_email(token, proxy_dict)
            if not email:
                print("Failed"); self._fail(); return False
            print(email)

            # 3. Email OTP
            print("\n[3/5] Email verification...")
            sess.get(self.base_url + "/new_workflow/login", timeout=30)
            r = sess.post(self.base_url + "/new_workflow/login",
                          data={'email': email}, timeout=30)
            if r.status_code != 200:
                print("Failed"); self._fail(); return False
            print("OTP sent")

            otp = None
            for round_num in range(3):
                if round_num > 0:
                    print("  Resend email round " + str(round_num) + "...")
                    self.resend_email_otp(sess, email, identity)
                    self.human_delay(4, 6)
                for i in range(3):
                    self.human_delay(2, 4)
                    print("  Attempt " + str(i+1) + "/3...", end=' ')
                    sys.stdout.flush()
                    otp = self.check_otp(token, proxy_dict)
                    if otp:
                        print("Found!"); break
                    print("Not yet")
                if otp:
                    break

            if not otp:
                print("OTP timeout"); self._fail(); return False

            r = sess.post(self.base_url + "/new_workflow/email_check",
                          data={'email': email, 'code': otp}, timeout=30)
            if r.status_code not in [200, 302]:
                print("Verification failed"); self._fail(); return False
            print("Verified")

            sess.post(self.base_url + "/new_workflow/agreements",
                      data={'privacy_policy': 'on', 'terms': 'on'}, timeout=30)
            print("Terms accepted")

            # 4. Add phone
            print("\n[4/5] Adding phone...")
            r = sess.get(self.base_url + "/account/profil", timeout=30)
            csrf = self.get_csrf_from_html(r.text)
            if not csrf:
                print("No CSRF"); self._fail(); return False
            r = sess.post(self.base_url + "/account/add_phone_number",
                          data={'csrf_token': csrf, 'phone_number': fphone}, timeout=30)
            if r.status_code != 200:
                print("Failed to add phone"); self._fail(); return False
            print("Phone added")

            # 5. WhatsApp codes — passes SAME proxy_dict
            print("\n[5/5] WhatsApp codes...")
            resend_count = self.send_whatsapp_codes(sess, fphone, identity, proxy_dict)

            if resend_count >= 1:
                ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                with self.lock:
                    with open(self.accounts_file, 'a') as f:
                        f.write("[" + ts + "] " + email + " | " + fphone + " | " +
                                country_name + " | " + str(resend_count) + "/3 resends\n")
                    self.success_count += 1
                print("\n" + "="*60)
                print(Fore.GREEN + "SUCCESS! " + fphone + Style.RESET_ALL)
                print("Email:    " + email)
                print("IP used:  " + proxy_label)
                print("Resends:  " + str(resend_count) + "/3")
                print("="*60)
                return True
            else:
                print("All resends failed"); self._fail(); return False

        except Exception as e:
            self._fail()
            print("\nERROR: " + str(e))
            import traceback; traceback.print_exc()
            return False
        finally:
            sess.close()

    def _fail(self):
        with self.lock:
            self.failed_count += 1

    def run_batch(self, phones, workers=1):
        print("\n" + "-"*70)
        print("PROCESSING " + str(len(phones)) + " NUMBERS")
        print("-"*70 + "\n")
        self.total = len(phones)
        self.success_count = 0
        self.failed_count = 0
        self.start_time = time.time()

        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(self.process, p, i, len(phones))
                       for i, p in enumerate(phones, 1)]
            for f in as_completed(futures):
                try: f.result()
                except: pass

        elapsed = time.time() - self.start_time
        print("\n" + "="*70)
        print(Fore.GREEN + "SUCCESS: " + str(self.success_count) + Style.RESET_ALL)
        print(Fore.RED   + "FAILED:  " + str(self.failed_count)  + Style.RESET_ALL)
        print("TOTAL:   " + str(len(phones)))
        print("TIME:    " + str(int(elapsed//60)) + "m " + str(int(elapsed%60)) + "s")
        print("="*70)
        print("\n  Made with love by MRP_Reverse And Farman\n")

    def run_single(self):
        print("\n" + "-"*70)
        print("SINGLE NUMBER TEST MODE")
        print("-"*70 + "\n")
        print("Enter phone with country code")
        print("Example: +255716238963  or  255716238963")
        phone = input("Phone number: ").strip()
        if not phone:
            print("No number entered"); return
        if not phone.startswith('+'):
            phone = "+" + ''.join(filter(str.isdigit, phone))
        
        # Show which country will be used for this test
        with self._country_lock:
            next_country = PROXY_COUNTRIES[self._country_idx % len(PROXY_COUNTRIES)]
        print("Using: " + phone)
        print("Next IP Country: " + Fore.CYAN + next_country.upper() + Style.RESET_ALL)
        
        self.run_batch([{'number': phone, 'country': 'Manual'}], workers=1)


def main():
    signup = WithingsSignup()
    signup.print_question()

    while True:
        print("\n" + "-"*70)
        print("MAIN MENU")
        print("-"*70)
        print("  1. Batch Mode (Numbers.csv)")
        print("  2. Single Test (manual input)")
        print("  3. Saved Accounts")
        print("  4. Exit")
        print("-"*70)

        choice = input("\nChoose [1-4]: ").strip()

        if choice == '1':
            phones = signup.load_phones()
            if phones:
                signup.run_batch(phones, workers=1)
            else:
                print("No numbers in Numbers.csv")
                time.sleep(2)
        elif choice == '2':
            signup.run_single()
        elif choice == '3':
            try:
                with open(signup.accounts_file, 'r') as f:
                    lines = f.readlines()
                print("\n" + "-"*70)
                print("SAVED ACCOUNTS (" + str(len(lines)) + ")")
                print("-"*70)
                for line in lines[-20:]:
                    print(line.strip())
                print("-"*70)
                input("\nPress Enter...")
            except:
                print("No accounts saved yet")
                time.sleep(2)
        elif choice == '4':
            print("\n  Thanks! Bye!\n"); break
        else:
            print("Invalid"); time.sleep(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\nStopped\n")