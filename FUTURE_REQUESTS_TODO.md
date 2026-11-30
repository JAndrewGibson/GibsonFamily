# FUTURE_REQUESTS_TODO.md — Purchase Requests Expansion Blueprint (For Future AI Agent)

This specification outlines the next planned expansion for **Partner Purchase Requests** (`backend/modules/requests_and_plans.py`, `backend/database.py`, `backend/app.py`, and `frontend/src/modules/RequestsModule.jsx`).

Remember the **99% Mobile Usage Mandate** in `AGENTS.md`: all multi-item option builders, scraped Amazon product thumbnails, and partner comparison/selection cards must stack cleanly on mobile viewports (`<= 768px`), keep `<input>` / `<select>` / `<textarea>` at `font-size: 16px !important`, prevent horizontal overflow, and support both Dark Mode and Light Mode.

---

## Goal Overview

Expand Purchase Requests with two tightly integrated capabilities:
1. **Amazon Product Image Scraping**: Whenever a product URL on a request (or one of its candidate item options) is an Amazon link (`amazon.com`, `www.amazon.*`, `a.co`, `amzn.to`), automatically extract the product image URL (when available) and render it cleanly on the request card template.
2. **Multi-Link / Multi-Price Item Options for Partner Selection**: Allow a requester to attach **multiple candidate links/prices/titles** to a single purchase request (e.g., three different espresso machines or TV models at different price points) so the reviewing partner can compare the options side-by-side and choose which specific item to approve or build a savings timeline around.

---

## 1. Database Schema & Migrations (`backend/database.py`)

### 1.1 Update `purchase_requests` Table
Add two nullable columns in both `CREATE TABLE IF NOT EXISTS purchase_requests` and `_ensure_schema_migrations(db)`:
- `image_url TEXT` — Primary product thumbnail URL (either scraped from `url` or synced from the chosen option).
- `selected_option_id INTEGER REFERENCES purchase_request_options(id) ON DELETE SET NULL` — Tracks which candidate item option was chosen by the reviewing partner (or pre-highlighted by the requester).

### 1.2 Create `purchase_request_options` Table
Create a child table (both in schema initialization and `_ensure_schema_migrations(db)`):
```sql
CREATE TABLE IF NOT EXISTS purchase_request_options (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id INTEGER NOT NULL,
    label TEXT NOT NULL,
    price REAL NOT NULL,
    url TEXT,
    image_url TEXT,
    notes TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_selected INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (request_id) REFERENCES purchase_requests (id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_purchase_request_options_req ON purchase_request_options (request_id, sort_order, id);
```

### 1.3 Backward Compatibility Rules
- Single-item requests (where the user only fills out the top-level `title`, `amount`, and optional `url`) must continue to work identically without requiring `options`.
- When `options` (`len >= 2`) ARE supplied on creation:
  - Top-level `purchase_requests.amount` should default to either the requester's starred/default option price or the minimum/median option price until the reviewing partner selects a winning option, and the UI should display a price range badge (e.g., `$189.00 – $349.00 · 3 options`) while `selected_option_id IS NULL`.
  - Once an option is selected (`is_selected = 1`, `selected_option_id = option.id`), sync `purchase_requests.amount = option.price`, `purchase_requests.url = option.url`, and `purchase_requests.image_url = option.image_url` so `_compute_timeline_metrics(...)` and any linked `future_purchases` roadmap item reflect the exact chosen price.

---

## 2. Amazon Product Image Scraper (`backend/modules/requests_and_plans.py`)

### 2.1 URL Detection & SSRF Hardening (CRITICAL SECURITY REQUIREMENT)
Implement a dedicated helper `_fetch_amazon_product_metadata(raw_url: str) -> dict`:
- **Allowed Hostnames Only**:
  - Parse `urllib.parse.urlparse(raw_url)`. Only proceed if scheme is `https` (or `http` upgraded to `https`) and hostname matches known Amazon domains: `amazon.com` (and regional `amazon.co.uk`, `amazon.ca`, etc., `*.amazon.com`), `a.co`, or `amzn.to`.
  - **SSRF Protection**: Before making any outbound request (and after resolving short-link redirects from `a.co` / `amzn.to`), validate that the target hostname resolves only to public IP addresses (`ipaddress.ip_address(ip).is_global`) and still belongs to an allowed Amazon domain (`allow_redirects=False` manual hop loop up to 3 hops max).
  - Enforce a strict timeout (`timeout=(2.5, 4.0)`) and response size cap (read at most the first `512 KB` of HTML via `iter_content`) so creating a request never hangs or exhausts memory.

### 2.2 Multi-Strategy Image Extraction (Ordered Fallbacks)
Amazon pages vary by category and bot heuristics; extract the image URL in this priority order (using `re` or `BeautifulSoup` if installed, without requiring heavy browser dependencies):
1. **OpenGraph / Twitter Meta Tags**:
   - `<meta property="og:image" content="https://m.media-amazon.com/images/I/..." />`
   - `<meta name="twitter:image" content="..." />`
2. **Amazon `#landingImage` / `#imgBlkFront` Attributes**:
   - `data-old-hires="https://m.media-amazon.com/images/I/..."`
   - `data-a-dynamic-image="{&quot;https://m.media-amazon.com/images/I/...&quot;:[...]}"` (unescape HTML entities, parse JSON keys, pick the highest-resolution `https://` image URL).
   - `src="https://m.media-amazon.com/images/I/..."`
3. **JSON-LD Product Schema**:
   - `<script type="application/ld+json">` where `@type == "Product"` -> `image` string or first element of `image` list.
4. **ASIN Fallback Check**:
   - Extract the 10-character ASIN from `/dp/<ASIN>`, `/gp/product/<ASIN>`, or `/d/<ASIN>` so if scraping is rate-limited or Captcha-gated, the function fails gracefully (`image_url = None`) in `< 4s` without blocking request creation. **Never** attempt to solve or bypass anti-bot/CAPTCHA challenges — simply return `{"image_url": None}` when unavailable.
5. **Image Host Validation**:
   - Only store `image_url` if it is a valid `https://` URL on trusted Amazon CDN hosts (`*.media-amazon.com`, `*.ssl-images-amazon.com`, `*.images-amazon.com`).

### 2.3 Content-Security-Policy Update (`backend/app.py`)
Check the `Content-Security-Policy` header in `backend/app.py` (`@app.after_request`):
- Ensure `img-src` allows external `https:` product thumbnails (e.g., `img-src 'self' data: blob: https:;`) so scraped Amazon CDN images render in the browser without CSP violations.

---

## 3. Backend API Endpoints (`backend/modules/requests_and_plans.py`)

- [ ] **`POST /api/requests/preview-link`** *(Optional UX helper)*:
  - Accepts `{"url": "https://www.amazon.com/..."}` and returns `{"is_amazon": bool, "image_url": str | None, "suggested_title": str | None}` so the `"New Request"` modal can show a live thumbnail preview as soon as a partner pastes an Amazon link.
- [ ] **`POST /api/requests`**:
  - Accept optional `options: list[{label, price, url, notes, image_url?}]`.
  - For top-level `url` (and each option's `url` if `image_url` wasn't already prefetched via `/preview-link`), if it is an Amazon URL, call `_fetch_amazon_product_metadata(url)` to populate `image_url`.
  - Insert rows into `purchase_request_options` when `options` is provided.
- [ ] **`GET /api/requests` (`_hydrate_request`)**:
  - Attach `r["options"] = [...]` ordered by `sort_order ASC, id ASC`, plus `r["is_multi_option"] = len(options) > 1` and `r["price_min"]` / `r["price_max"]`.
- [ ] **`POST /api/requests/<int:req_id>/select-option`** & **`POST /api/requests/<int:req_id>/decision`**:
  - Allow `selected_option_id` to be passed either standalone (`select-option`) or directly inside `decision` (`status = 'approved' | 'budget_planned' | 'under_review'`).
  - Mark the chosen row `is_selected = 1` (and others `0`), update `purchase_requests` (`selected_option_id`, `amount`, `url`, `image_url`), update any linked `future_purchases` target amount if `status == 'budget_planned'`, and send a notification to the requester (e.g., `"{Reviewer} selected '{Option Label}' ($X.XX) on '{Request Title}'"`).

---

## 4. Frontend UX & Mobile-First UI (`frontend/src/modules/RequestsModule.jsx` & `styles.css`)

- [ ] **New Request Modal — Single vs. Multi-Option Builder**:
  - Keep single-item entry effortless by default, and add an **`+ Add Another Option to Compare`** button that expands into an itemized candidate list (`Option Title / Variant`, `Price ($)`, `Product Link`, `Optional Note`, plus live Amazon image preview thumb if available, and remove row button).
  - When 2+ options are present, replace the single `Estimated Cost ($)` field with an automatic price-range summary (`2–6 options · $X.XX – $Y.YY`).
- [ ] **Request Card Template — Amazon Product Image Rendering**:
  - For single-item requests with `req.image_url`: display a clean rounded thumbnail (`72px × 72px` on mobile, `88px × 88px` on desktop, `object-fit: contain; background: #fff; padding: 6px; border-radius: 12px;`) beside the request title and badges, with an `onError` handler that hides broken images gracefully.
- [ ] **Request Card Template — Multi-Item Partner Selection Grid**:
  - When `req.options?.length > 1`, render a responsive option comparison list inside the request card:
    - Each option card shows its scraped Amazon thumbnail (if available), label, formatted price (`$X.XX`), external `"View Item"` link, optional note, and a **`Select This Option`** radio/button for the reviewing partner (or a green **`✓ Chosen Option`** badge once selected).
    - Tapping **`Approve`** or **`Plan Timeline`** when `req.options.length > 1` and no option is selected yet should prompt the reviewer to pick which option they want to approve/plan, pre-filling `planMonthly` from the selected option's price.

---

## 5. Automated Test Checklist (`backend/tests/test_api.py`)

- [ ] Mock `requests.get` in pytest (never make live network calls to Amazon in unit tests!) and test `_fetch_amazon_product_metadata` with:
  1. HTML containing `og:image` / `#landingImage` `data-old-hires` -> extracts expected `https://m.media-amazon.com/...` URL.
  2. Blocked/non-200 or non-Amazon URL -> returns `image_url = None` cleanly without failing `POST /api/requests`.
  3. SSRF guard test (`http://127.0.0.1/...` or redirect to private IP `192.168.1.1`) -> rejected safely.
- [ ] Test creating a multi-option request (`3` candidate links/prices), verifying `GET /api/requests` returns `options`, `price_min`, and `price_max`.
- [ ] Test reviewing partner selecting Option #2 and approving / creating a `budget_planned` timeline -> verifies `purchase_requests.amount`, `selected_option_id`, `timeline`, and partner notification all update accurately.
- [ ] Run full backend pytest suite + `npm run build --prefix frontend`.
