"""
Price Tracker with Email Alerts
-------------------------------
Checks product prices, saves every check to price_history.csv, and emails
you when a price drops to (or below) your target price.

Usage:
    python price_tracker.py               # check all products once
    python price_tracker.py --loop        # keep checking every N hours
    python price_tracker.py --test-email  # send a test email and exit

Products are listed in products.json. Email settings live in .env.
"""

import argparse
import csv
import json
import logging
import os
import re
import smtplib
import time
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

# ---------------------------------------------------------------
# Paths and settings
# ---------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
PRODUCTS_FILE = BASE_DIR / "products.json"
HISTORY_FILE = BASE_DIR / "price_history.csv"
ALERT_STATE_FILE = BASE_DIR / "alert_state.json"
LOG_FILE = BASE_DIR / "tracker.log"

REQUEST_TIMEOUT = 15      # seconds to wait for a page
RETRIES = 3               # attempts per product before giving up
PAUSE_BETWEEN = 2         # seconds between products (be polite)
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    handlers=[logging.FileHandler(LOG_FILE, encoding="utf-8"), logging.StreamHandler()],
)
log = logging.getLogger("price_tracker")

load_dotenv(BASE_DIR / ".env")
SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "465"))
EMAIL_SENDER = os.getenv("EMAIL_SENDER")
EMAIL_PASSWORD = os.getenv("EMAIL_APP_PASSWORD")
EMAIL_RECEIVER = os.getenv("EMAIL_RECEIVER") or EMAIL_SENDER
CHECK_EVERY_HOURS = float(os.getenv("CHECK_EVERY_HOURS", "6"))


# ---------------------------------------------------------------
# Loading config / state
# ---------------------------------------------------------------
def load_products():
    """Read and validate products.json."""
    with open(PRODUCTS_FILE, encoding="utf-8") as f:
        products = json.load(f)

    required = {"name", "url", "price_selector", "target_price"}
    for p in products:
        missing = required - p.keys()
        if missing:
            raise ValueError(f"Product {p.get('name', '?')} is missing: {', '.join(missing)}")
        p["target_price"] = float(p["target_price"])
        p.setdefault("use_browser", False)
    return products


def load_alert_state():
    """Which products were already alerted (so you don't get the same email every run)."""
    if ALERT_STATE_FILE.exists():
        return json.loads(ALERT_STATE_FILE.read_text(encoding="utf-8"))
    return {}


def save_alert_state(state):
    ALERT_STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


# ---------------------------------------------------------------
# Fetching prices
# ---------------------------------------------------------------
def parse_price(text):
    """Turn text like '£51.77', '₹1,299.00' or '$ 19.99' into a float."""
    match = re.search(r"\d[\d,]*(?:\.\d+)?", text or "")
    if not match:
        return None
    return float(match.group().replace(",", ""))


def fetch_html_requests(url):
    resp = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    resp.encoding = resp.apparent_encoding  # fixes symbols like £ showing as Â£
    return resp.text


def fetch_html_browser(url, selector):
    """For JavaScript-heavy sites. Needs Selenium + Chrome installed."""
    from selenium import webdriver
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    options = webdriver.ChromeOptions()
    options.add_argument("--headless=new")
    options.add_argument("--window-size=1920,1080")
    driver = webdriver.Chrome(options=options)
    try:
        driver.get(url)
        WebDriverWait(driver, REQUEST_TIMEOUT).until(
            EC.visibility_of_element_located((By.CSS_SELECTOR, selector))
        )
        return driver.page_source
    finally:
        driver.quit()


def get_price(product):
    """Return the current price for a product, or None if it can't be read."""
    for attempt in range(1, RETRIES + 1):
        try:
            if product["use_browser"]:
                html = fetch_html_browser(product["url"], product["price_selector"])
            else:
                html = fetch_html_requests(product["url"])

            element = BeautifulSoup(html, "html.parser").select_one(product["price_selector"])
            if element is None:
                log.error("'%s': price element not found. Check price_selector.", product["name"])
                return None

            price = parse_price(element.get_text(strip=True))
            if price is None:
                log.error("'%s': no number in '%s'", product["name"], element.get_text(strip=True))
            return price

        except Exception as e:
            log.warning("'%s': attempt %d/%d failed: %s", product["name"], attempt, RETRIES, e)
            if attempt < RETRIES:
                time.sleep(2 * attempt)
    return None


# ---------------------------------------------------------------
# History
# ---------------------------------------------------------------
def save_to_history(product, price):
    is_new = not HISTORY_FILE.exists()
    with open(HISTORY_FILE, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if is_new:
            writer.writerow(["date_time", "product", "price", "target_price"])
        writer.writerow([
            datetime.now().strftime("%Y-%m-%d %H:%M"),
            product["name"],
            f"{price:.2f}",
            f"{product['target_price']:.2f}",
        ])


def lowest_seen(product_name):
    """Lowest price ever recorded for this product (from the CSV)."""
    if not HISTORY_FILE.exists():
        return None
    with open(HISTORY_FILE, encoding="utf-8") as f:
        prices = [float(r["price"]) for r in csv.DictReader(f) if r["product"] == product_name]
    return min(prices) if prices else None


# ---------------------------------------------------------------
# Email
# ---------------------------------------------------------------
def send_email(subject, text_body, html_body=None):
    if not (EMAIL_SENDER and EMAIL_PASSWORD):
        log.warning("EMAIL_SENDER / EMAIL_APP_PASSWORD missing in .env - no email sent.")
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = EMAIL_SENDER
    msg["To"] = EMAIL_RECEIVER
    msg.set_content(text_body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")

    try:
        if SMTP_PORT == 465:
            with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30) as server:
                server.login(EMAIL_SENDER, EMAIL_PASSWORD)
                server.send_message(msg)
        else:  # e.g. port 587 (Outlook, most other providers)
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30) as server:
                server.starttls()
                server.login(EMAIL_SENDER, EMAIL_PASSWORD)
                server.send_message(msg)
        log.info("Email sent to %s", EMAIL_RECEIVER)
        return True
    except smtplib.SMTPAuthenticationError:
        log.error("Email login failed. For Gmail, use an App Password, not your normal password.")
    except Exception as e:
        log.error("Email failed: %s", e)
    return False


def send_deal_alert(deals):
    text = ["Good news! These products reached your target price:\n"]
    rows = []
    for product, price in deals:
        saved = product["target_price"] - price
        text += [
            f"- {product['name']}",
            f"  Now: {price:.2f}  (target: {product['target_price']:.2f}, {saved:.2f} under)",
            f"  {product['url']}\n",
        ]
        rows.append(
            f"<tr><td style='padding:8px'><a href='{product['url']}'>{product['name']}</a></td>"
            f"<td style='padding:8px'><b style='color:#15803d'>{price:.2f}</b></td>"
            f"<td style='padding:8px'>{product['target_price']:.2f}</td></tr>"
        )

    html = f"""
    <html><body style="font-family:Arial,sans-serif">
      <h2>Price drop alert</h2>
      <p>These products reached your target price:</p>
      <table border="1" cellspacing="0" style="border-collapse:collapse">
        <tr style="background:#f3f4f6">
          <th style="padding:8px">Product</th><th style="padding:8px">Now</th>
          <th style="padding:8px">Target</th>
        </tr>
        {''.join(rows)}
      </table>
      <p style="color:#6b7280;font-size:12px">Sent by your price tracker on
      {datetime.now():%Y-%m-%d %H:%M}</p>
    </body></html>
    """
    return send_email(f"Price drop alert: {len(deals)} product(s)", "\n".join(text), html)


# ---------------------------------------------------------------
# Main job
# ---------------------------------------------------------------
def check_prices():
    products = load_products()
    state = load_alert_state()
    log.info("---- Checking %d product(s) ----", len(products))
    deals = []

    for i, product in enumerate(products):
        price = get_price(product)
        if price is None:
            continue

        previous_low = lowest_seen(product["name"])
        save_to_history(product, price)
        note = ""
        if previous_low is not None and price < previous_low:
            note = f"  <-- new lowest (was {previous_low:.2f})"
        log.info("%s: %.2f (target %.2f)%s", product["name"], price, product["target_price"], note)

        name = product["name"]
        if price <= product["target_price"]:
            # Alert only if not alerted yet, or if the price dropped further since.
            last_alerted = state.get(name)
            if last_alerted is None or price < last_alerted:
                deals.append((product, price))
            else:
                log.info("  already alerted at %.2f - skipping repeat email", last_alerted)
        elif name in state:
            # Price went back above target: reset so you'll be alerted next time.
            del state[name]

        if i < len(products) - 1:
            time.sleep(PAUSE_BETWEEN)

    if deals:
        if send_deal_alert(deals):
            for product, price in deals:
                state[product["name"]] = price
    else:
        log.info("No new price drops this time.")

    save_alert_state(state)


def main():
    parser = argparse.ArgumentParser(description="Track product prices and get email alerts.")
    parser.add_argument("--loop", action="store_true", help=f"repeat every CHECK_EVERY_HOURS ({CHECK_EVERY_HOURS}h)")
    parser.add_argument("--test-email", action="store_true", help="send a test email and exit")
    args = parser.parse_args()

    if args.test_email:
        ok = send_email("Price tracker test", "Your price tracker email settings work!")
        raise SystemExit(0 if ok else 1)

    if args.loop:
        log.info("Checking every %s hours. Press Ctrl+C to stop.", CHECK_EVERY_HOURS)
        try:
            while True:
                try:
                    check_prices()
                except Exception:
                    log.exception("Check failed; will try again next round.")
                time.sleep(CHECK_EVERY_HOURS * 3600)
        except KeyboardInterrupt:
            log.info("Stopped.")
    else:
        check_prices()


if __name__ == "__main__":
    main()
