# Price Tracker (Email Alerts)

Checks product prices, keeps a history in `price_history.csv`, and emails you
when a price drops to or below your target.

## Setup

```bash
cd price_tracker
pip install -r requirements.txt
copy .env.example .env      # Windows  (macOS/Linux: cp .env.example .env)
```

Edit `.env` with your email and a **Gmail App Password**
(Google Account → Security → 2-Step Verification → App passwords).

Check the email settings work:

```bash
python price_tracker.py --test-email
```

## Add products

Edit `products.json`:

```json
{
  "name": "My Headphones",
  "url": "https://example.com/product/123",
  "price_selector": "span.price",
  "target_price": 49.99,
  "use_browser": false
}
```

- **price_selector**: right-click the price on the page → *Inspect* → build a
  CSS selector for that element (e.g. `span.a-price-whole`, `#price`, `.product-price`).
- **use_browser**: set to `true` for sites that load the price with JavaScript
  (uses headless Chrome via Selenium; slower).

## Run

```bash
python price_tracker.py          # check once
python price_tracker.py --loop   # check every CHECK_EVERY_HOURS
```

### Run automatically on Windows (Task Scheduler)

1. Open **Task Scheduler** → *Create Basic Task* → choose a trigger (e.g. daily).
2. Action: *Start a program*
   - Program: `python` (or the full path from `where python`)
   - Arguments: `price_tracker.py`
   - Start in: the full path of this `price_tracker` folder

## How alerts work

- One email lists every product that hit its target in that run.
- You won't get the same alert repeatedly: a product is re-alerted only if the
  price drops **further**, or after it goes back above target and drops again
  (tracked in `alert_state.json`).

## Files

| File | Purpose |
|---|---|
| `price_tracker.py` | the script |
| `products.json` | what to track |
| `.env` | email settings (never share or commit this) |
| `price_history.csv` | every price check |
| `tracker.log` | run log |
