# scrape_with_captcha.py
# Interactive Playwright scraper for freesearchigrservice.maharashtra.gov.in
# Prompts user to type captcha (manual step).
#
# Python 3.9+ recommended.
# Install: pip install playwright
# Then: playwright install

import json
import re
import time
import csv
from datetime import datetime
from pathlib import Path
from playwright.sync_api import sync_playwright, Error as PWError

# ---------- CONFIG ----------
BASE_URL = "https://freesearchigrservice.maharashtra.gov.in/"
DISTRICT_VALUE = "30"                # default district (30 = मुंबई जिल्हा)
OUTPUT_CSV = "results.csv"
SNAPSHOT_DIR = Path("snapshots")
CAPTCHA_DIR = Path("captchas")
HEADLESS = False                     # set True to run headless; recommended False for debugging
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/115 Safari/537.36"
# ------------------------------

SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
CAPTCHA_DIR.mkdir(parents=True, exist_ok=True)

DEVANAGARI_MAP = str.maketrans("०१२३४५६७८९", "0123456789")
MOBILE_RE = re.compile(r'(?:\+91[\-\s]?|0)?[6-9]\d{9}')
DIGITS_SEQ_RE = re.compile(r'\d{10,14}')

def ts():
    return datetime.now().strftime("%Y%m%d_%H%M%S")

def translit_digits(s: str) -> str:
    if not s:
        return s
    return s.translate(DEVANAGARI_MAP)

def normalize_phone(raw: str) -> str:
    if not raw:
        return ""
    s = translit_digits(raw)
    s = re.sub(r'[^\d+]', '', s)
    if s.startswith("+91"):
        digits = re.sub(r'\D', '', s)
        return "+91" + digits[-10:]
    digits = re.sub(r'\D', '', s)
    if len(digits) >= 10:
        tail = digits[-10:]
        if tail[0] in "6789":
            return "+91" + tail
        return tail
    return s

def extract_phones(text: str):
    if not text:
        return []
    t = translit_digits(text)
    found = set()
    for m in MOBILE_RE.findall(t):
        p = normalize_phone(m)
        if p:
            found.add(p)
    if found:
        return sorted(found)
    for m in DIGITS_SEQ_RE.findall(t):
        p = normalize_phone(m)
        if p:
            found.add(p)
    return sorted(found)

def save_snapshot(page, name):
    path = SNAPSHOT_DIR / f"{name}_{ts()}.html"
    try:
        path.write_text(page.content(), encoding="utf-8")
        print(f"[INFO] snapshot -> {path}")
    except Exception as e:
        print("[WARN] snapshot failed:", e)

def extract_kv_from_page(page):
    kv = {}
    try:
        # scan table rows for left-right pairs
        tables = page.query_selector_all("table")
        for t in tables:
            rows = t.query_selector_all("tr")
            for r in rows:
                tds = r.query_selector_all("td")
                if len(tds) >= 2:
                    left = (tds[0].inner_text() or "").strip()
                    right = (tds[1].inner_text() or "").strip()
                    if left:
                        key = re.sub(r'[:\-\s]+', ' ', left).strip()
                        kv[key] = right
                elif len(tds) == 1:
                    text = (tds[0].inner_text() or "").strip()
                    if ":" in text:
                        a,b = text.split(":",1)
                        kv[a.strip()] = b.strip()
        # fallback colon pairs in body
        body = page.inner_text("body") or ""
        for m in re.finditer(r'([^\n:]{2,60})\s*[:\-]\s*([^\n]{1,200})', body):
            k = m.group(1).strip()
            v = m.group(2).strip()
            if k not in kv:
                kv[k] = v
    except Exception as e:
        print("[WARN] extract_kv error:", e)
    return kv

def find_owner(kv):
    # look for owner keywords
    owner_keys = ["owner", "owner name", "name", "party", "party name", "मालक", "नाव", "पक्ष"]
    for k,v in kv.items():
        kl = k.lower()
        for w in owner_keys:
            if w in kl:
                return v
    # fallback: first long value
    for k,v in kv.items():
        if len(v) > 3 and any(ch.isalpha() for ch in v):
            return v
    return ""

def remove_overlay(page):
    try:
        page.evaluate("""() => {
            const ids = ['overlay','popup'];
            ids.forEach(id => {
                const el = document.getElementById(id);
                if (el) { el.style.display='none'; el.style.pointerEvents='none'; }
            });
        }""")
    except Exception:
        pass

def collect_detail_pages_from_result(page, context):
    pages = []
    anchors = page.query_selector_all("a")
    base = BASE_URL.rstrip("/")
    for a in anchors:
        try:
            href = (a.get_attribute("href") or "").strip().lower()
            onclick = (a.get_attribute("onclick") or "").lower() if a.get_attribute("onclick") else ""
            text = (a.inner_text() or "").lower()
            # heuristic: HtmlReport.aspx or IndexClick or NewWindowCall
            if "htmlreport.aspx" in href or "indexclick" in href or "htmlreport.aspx" in text or "indexclick" in text or "newwindowcall" in onclick:
                # try click that opens a popup
                try:
                    with context.expect_page(timeout=3000) as new_info:
                        a.click(timeout=3000)
                    newp = new_info.value
                    try:
                        newp.wait_for_load_state("domcontentloaded", timeout=8000)
                    except:
                        pass
                    pages.append(newp)
                    continue
                except Exception:
                    # fallback: construct URL from href or onclick
                    if "htmlreport.aspx" in href and "indexclick=" in href:
                        if href.startswith("/"):
                            url = base + href
                        elif href.startswith("http"):
                            url = href
                        else:
                            url = base + "/" + href
                        try:
                            np = context.new_page()
                            np.goto(url, wait_until="domcontentloaded", timeout=15000)
                            pages.append(np)
                            continue
                        except:
                            pass
                    # onclick like NewWindowCall(123)
                    m = re.search(r'newwindowcall\s*\(\s*(\d+)\s*\)', onclick, re.I)
                    if m:
                        idx = m.group(1)
                        url = f"{base}/HtmlReport.aspx?IndexClick={idx}"
                        try:
                            np = context.new_page()
                            np.goto(url, wait_until="domcontentloaded", timeout=15000)
                            pages.append(np)
                            continue
                        except:
                            pass
        except Exception:
            continue
    # dedupe by url
    unique = {}
    final = []
    for p in pages:
        try:
            u = p.url
        except:
            u = None
        if u and u not in unique:
            unique[u] = True
            final.append(p)
    return final

def interactive_search(playwright):
    browser = playwright.chromium.launch(headless=HEADLESS, args=["--no-sandbox"])
    context = browser.new_context(user_agent=USER_AGENT, viewport={"width":1280,"height":900})
    page = context.new_page()
    page.set_default_timeout(20000)
    print("[INFO] opening start page...")
    page.goto(BASE_URL, wait_until="domcontentloaded")
    save_snapshot(page, "landing")
    remove_overlay(page)

    # select district if element present
    sel = page.query_selector("select#ddlDistrict, select[name='ddlDistrict']")
    if sel:
        try:
            sel.select_option(value=DISTRICT_VALUE)
            print(f"[INFO] Set district to {DISTRICT_VALUE}")
            time.sleep(1.0)
        except Exception as e:
            print("[WARN] Could not set district:", e)

    # Prompt user for area name and property
    area_name = input("Enter Village/Area name (minimum 1 char, English): ").strip()
    prop_no = input("Enter Property No (SurveyNo/CTSNo/PlotNo): ").strip()

    # fill area name (text box) and wait for area dropdown to populate
    txt_area = page.query_selector("input#txtAreaName, input[name='txtAreaName']")
    if not txt_area:
        print("[WARN] Area name input not found on page.")
    else:
        txt_area.fill(area_name)
        # give the page a moment to postback / populate ddlareaname
        time.sleep(1.5)
        # if a dropdown is populated, try to select the first meaningful option (not "-----Select Area----")
        ddl = page.query_selector("select#ddlareaname, select[name='ddlareaname']")
        if ddl:
            options = ddl.query_selector_all("option")
            chosen = None
            for opt in options:
                val = (opt.get_attribute("value") or "").strip()
                text = (opt.inner_text() or "").strip()
                if text and "select" not in text.lower() and len(text) > 1:
                    chosen = val or text
                    break
            if chosen:
                try:
                    ddl.select_option(value=chosen)
                    print(f"[INFO] Selected area option: {chosen}")
                except Exception:
                    try:
                        ddl.select_option(label=text)
                        print(f"[INFO] Selected area label: {text}")
                    except Exception:
                        print("[WARN] Could not select populated area option; continuing.")
        else:
            print("[DEBUG] area select (ddlareaname) not found; continuing.")

    # fill property no
    txt_prop = page.query_selector("input#txtAttributeValue, input[name='txtAttributeValue']")
    if txt_prop:
        txt_prop.fill(prop_no)
        print(f"[INFO] Filled property no: {prop_no}")
    else:
        print("[WARN] Property input not found.")

    # extract and save captcha image
    img = page.query_selector("img#imgCaptcha, img[id*='imgCaptcha']")
    captcha_path = None
    if img:
        src = img.get_attribute("src") or ""
        # Many times src is relative like Handler.ashx?txt=xxx
        # We'll fetch the image via page.goto on a new page and save the response body.
        try:
            # try to get absolute url
            if src.startswith("http"):
                img_url = src
            elif src.startswith("/"):
                img_url = BASE_URL.rstrip("/") + src
            else:
                img_url = BASE_URL.rstrip("/") + "/" + src
            # open new page to download image bytes
            np = context.new_page()
            resp = np.goto(img_url, timeout=10000)
            b = resp.body()
            captcha_path = CAPTCHA_DIR / f"captcha_{ts()}.png"
            captcha_path.write_bytes(b)
            np.close()
            print(f"[INFO] Captcha saved to: {captcha_path}")
        except Exception as e:
            print("[WARN] Could not fetch captcha via URL (will try screenshoting element):", e)
            try:
                captcha_path = CAPTCHA_DIR / f"captcha_elem_{ts()}.png"
                img.screenshot(path=str(captcha_path))
                print(f"[INFO] Captcha element screenshot saved to: {captcha_path}")
            except Exception as e2:
                print("[ERROR] Failed to save captcha image:", e2)
    else:
        print("[WARN] Captcha image element not found on page.")

    # prompt user to open the file and type captcha
    if captcha_path and captcha_path.exists():
        print(f"Open the saved captcha image: {captcha_path} and type the characters below.")
    captcha_value = input("Enter captcha as shown in image (or press Enter to attempt without): ").strip()

    # fill captcha input and click search
    txt_captcha = page.query_selector("input#txtImg, input[name='txtImg']")
    if txt_captcha:
        txt_captcha.fill(captcha_value)
        print("[INFO] Captcha filled.")
    else:
        print("[WARN] Captcha input box not found; attempting submit anyway.")

    # click search button
    btn = page.query_selector("input#btnSearch, input[name='btnSearch'], input[value*='Search']")
    if btn:
        try:
            remove_overlay(page)
            btn.click()
            print("[INFO] Clicked search button.")
        except Exception:
            try:
                page.evaluate("(b) => b.click()", btn)
                print("[INFO] JS-clicked search button.")
            except Exception as e:
                print("[WARN] Could not click search button:", e)
    else:
        print("[WARN] Search button not found - attempting form submit fallback.")
        page.evaluate("""() => {
            const form = document.querySelector('form');
            if (form) form.submit();
            if (typeof __doPostBack === 'function') {
                try { __doPostBack('btnSearch',''); } catch(e) {}
            }
        }""")

    # wait for results to load (results often open in popup windows; give some time)
    time.sleep(2)
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except:
        pass

    save_snapshot(page, "after_search")

    # collect detail pages popups
    detail_pages = collect_detail_pages_from_result(page, context)

    # fallback: find indexclick numbers in page and open HtmlReport.aspx?IndexClick=
    if not detail_pages:
        print("[INFO] No popup details. Trying to find IndexClick ids on page.")
        anchors = page.query_selector_all("a")
        idxs = set()
        for a in anchors:
            try:
                href = (a.get_attribute("href") or "").lower()
                onclick = (a.get_attribute("onclick") or "").lower() if a.get_attribute("onclick") else ""
                m = re.search(r'indexclick\s*=\s*(\d+)', href) or re.search(r'indexclick\s*\(\s*(\d+)\s*\)', onclick) or re.search(r'htmlreport\.aspx\?indexclick=(\d+)', href)
                if m:
                    idxs.add(m.group(1))
            except:
                continue
        for idx in idxs:
            url = f"{BASE_URL.rstrip('/')}/HtmlReport.aspx?IndexClick={idx}"
            try:
                np = context.new_page()
                np.goto(url, wait_until="domcontentloaded", timeout=15000)
                detail_pages.append(np)
                print("[INFO] Opened fallback detail:", url)
            except Exception as e:
                print("[WARN] Failed to open fallback detail:", e)

    rows = []
    # if details pages found, extract from each
    if detail_pages:
        for dp in detail_pages:
            try:
                dp.wait_for_load_state("domcontentloaded", timeout=8000)
            except:
                pass
            save_snapshot(dp, "detail")
            remove_overlay(dp)
            kv = extract_kv_from_page(dp)
            body = dp.inner_text("body") or ""
            phones = extract_phones(body)
            owner = find_owner(kv)
            rows.append({
                "district": DISTRICT_VALUE,
                "searched_property": prop_no,
                "detail_url": dp.url,
                "owner_name": owner,
                "phones": "|".join(phones),
                "raw_kv_json": json.dumps(kv, ensure_ascii=False)
            })
            print(f"[INFO] scraped detail: {dp.url} owner='{owner}' phones={phones}")
    else:
        # fallback: try to extract from main page body
        print("[INFO] No detail pages - extracting KV from main page as fallback")
        kv = extract_kv_from_page(page)
        body = page.inner_text("body") or ""
        phones = extract_phones(body)
        owner = find_owner(kv)
        rows.append({
            "district": DISTRICT_VALUE,
            "searched_property": prop_no,
            "detail_url": page.url,
            "owner_name": owner,
            "phones": "|".join(phones),
            "raw_kv_json": json.dumps(kv, ensure_ascii=False)
        })
        print(f"[INFO] main page fallback owner='{owner}' phones={phones}")

    # close browser
    browser.close()

    # write CSV
    if rows:
        fn = OUTPUT_CSV
        with open(fn, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=["district","searched_property","detail_url","owner_name","phones","raw_kv_json"])
            writer.writeheader()
            for r in rows:
                writer.writerow(r)
        print(f"[INFO] WROTE {len(rows)} rows to {fn}")
    else:
        print("[INFO] No rows scraped.")

if __name__ == "__main__":
    print("[INFO] === START SCRAPE v2 (interactive captcha) ===")
    try:
        with sync_playwright() as pw:
            interactive_search(pw)
    except PWError as e:
        print("[ERROR] Playwright error:", e)
        print("Run: playwright install")
    except KeyboardInterrupt:
        print("\n[INFO] Aborted by user.")
