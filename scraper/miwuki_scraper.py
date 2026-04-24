#!/usr/bin/env python3
"""
Miwuki dog adoption scraper for Barcelona.
Extracts all available dogs and tracks changes over time.

Usage:
    pip install playwright
    playwright install chromium
    python miwuki_scraper.py

Output: ../data/dogs.json
"""

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

MIWUKI_URL = "https://petshelter.miwuki.com/perros-en-adopcion/barcelona/"
DATA_FILE = Path(__file__).parent.parent / "data" / "dogs.json"
TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime(TIMESTAMP_FORMAT)


def load_existing_data() -> dict:
    if DATA_FILE.exists():
        with open(DATA_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {"dogs": {}, "scrapes": []}


def save_data(data: dict) -> None:
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"Saved {len(data['dogs'])} dogs to {DATA_FILE}")


def scrape_dogs() -> list[dict]:
    """Scrape all dog listings from Miwuki using Playwright."""
    from playwright.sync_api import sync_playwright

    dogs = []
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-blink-features=AutomationControlled",
                "--disable-dev-shm-usage",
            ],
        )
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 900},
            locale="ca-ES",
        )
        # Mask automation signals
        context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )
        page = context.new_page()

        page_num = 1
        while True:
            url = MIWUKI_URL if page_num == 1 else f"{MIWUKI_URL}?page={page_num}"
            print(f"Fetching page {page_num}: {url}")
            page.goto(url, wait_until="networkidle", timeout=30000)

            # Accept cookies if banner appears
            try:
                page.click("button:has-text('Aceptar')", timeout=3000)
            except Exception:
                pass
            try:
                page.click("button:has-text('Acceptar')", timeout=1000)
            except Exception:
                pass

            # Wait for dog cards to load
            try:
                page.wait_for_selector(
                    "article.animal-card, .pet-card, .animal-item, article[class*='animal'], div[class*='pet-card']",
                    timeout=15000,
                )
            except Exception:
                print(f"No dog cards found on page {page_num}, stopping.")
                break

            page_dogs = _extract_dogs_from_page(page)
            if not page_dogs:
                print(f"No dogs extracted from page {page_num}, stopping.")
                break

            print(f"  Found {len(page_dogs)} dogs on page {page_num}")
            dogs.extend(page_dogs)

            # Check for next page
            next_btn = page.query_selector("a[rel='next'], .pagination .next, a:has-text('Siguiente')")
            if not next_btn:
                break
            page_num += 1

        browser.close()

    return dogs


def _extract_dogs_from_page(page) -> list[dict]:
    """Extract dog data from current page using multiple selector strategies."""
    dogs = []

    # Try different card selectors (Miwuki may use any of these)
    card_selectors = [
        "article.animal-card",
        ".pet-card",
        ".animal-item",
        "article[class*='animal']",
        "div[class*='pet-card']",
        ".col-md-4 article",
        ".animal-list article",
        "a[href*='/perro/'], a[href*='/gos/']",
    ]

    cards = []
    for selector in card_selectors:
        cards = page.query_selector_all(selector)
        if cards:
            print(f"  Using selector: {selector} ({len(cards)} cards)")
            break

    for card in cards:
        try:
            dog = _parse_card(card)
            if dog and dog.get("id"):
                dogs.append(dog)
        except Exception as e:
            print(f"  Warning: could not parse card: {e}")

    return dogs


def _parse_card(card) -> dict | None:
    """Parse a single dog card element."""
    dog = {}

    # URL and ID
    link = card.query_selector("a[href]") or card
    href = link.get_attribute("href") or ""
    if href:
        if not href.startswith("http"):
            href = "https://petshelter.miwuki.com" + href
        dog["url"] = href
        # Extract ID from URL (e.g. /perro/123-nombre or ?id=123)
        id_match = re.search(r"/(\d+)[-/]|[?&]id=(\d+)", href)
        if id_match:
            dog["id"] = id_match.group(1) or id_match.group(2)
        else:
            # Use URL slug as ID fallback
            dog["id"] = re.sub(r"[^a-z0-9-]", "", href.split("/")[-1].lower()) or None

    if not dog.get("id"):
        return None

    # Name
    for sel in ["h2", "h3", ".name", ".animal-name", "[class*='name']", ".card-title"]:
        el = card.query_selector(sel)
        if el:
            dog["name"] = el.inner_text().strip()
            break

    # Image
    img = card.query_selector("img")
    if img:
        dog["image"] = img.get_attribute("src") or img.get_attribute("data-src") or ""

    # Breed, age, gender — often in <span> or <li> elements
    text_content = card.inner_text()
    dog["raw_text"] = text_content.strip()

    # Try structured fields
    for sel in ["[class*='breed']", "[class*='raza']"]:
        el = card.query_selector(sel)
        if el:
            dog["breed"] = el.inner_text().strip()
            break

    for sel in ["[class*='age']", "[class*='edad']"]:
        el = card.query_selector(sel)
        if el:
            dog["age"] = el.inner_text().strip()
            break

    for sel in ["[class*='gender']", "[class*='sexo']", "[class*='sex']"]:
        el = card.query_selector(sel)
        if el:
            dog["gender"] = el.inner_text().strip()
            break

    for sel in ["[class*='shelter']", "[class*='protectora']", "[class*='refugi']"]:
        el = card.query_selector(sel)
        if el:
            dog["shelter"] = el.inner_text().strip()
            break

    return dog


def merge_with_existing(existing: dict, scraped_dogs: list[dict]) -> dict:
    """
    Merge freshly scraped dogs with existing records.
    - New dogs: add with first_seen = now
    - Existing dogs: update last_seen
    - Missing dogs: mark as adopted (no longer listed)
    """
    now = now_utc()
    scraped_ids = {d["id"] for d in scraped_dogs}

    # Update or add scraped dogs
    for dog in scraped_dogs:
        dog_id = dog["id"]
        if dog_id in existing["dogs"]:
            # Preserve first_seen, update rest
            existing["dogs"][dog_id].update(dog)
            existing["dogs"][dog_id]["last_seen"] = now
            existing["dogs"][dog_id]["status"] = "available"
        else:
            dog["first_seen"] = now
            dog["last_seen"] = now
            dog["status"] = "available"
            existing["dogs"][dog_id] = dog

    # Mark dogs no longer in listing
    adopted_count = 0
    for dog_id, dog in existing["dogs"].items():
        if dog_id not in scraped_ids and dog.get("status") == "available":
            dog["status"] = "adopted"
            dog["adopted_date"] = now
            adopted_count += 1

    # Record this scrape run
    existing["scrapes"].append({
        "timestamp": now,
        "found": len(scraped_dogs),
        "new": sum(1 for d in scraped_dogs if d["id"] not in existing["dogs"]
                   or existing["dogs"][d["id"]].get("first_seen") == now),
        "adopted": adopted_count,
        "total_available": len([d for d in existing["dogs"].values() if d.get("status") == "available"]),
    })

    return existing


def print_changes(existing: dict) -> None:
    last_scrape = existing["scrapes"][-1] if existing["scrapes"] else {}
    print(f"\n=== Scrape complete ===")
    print(f"  Total available:  {last_scrape.get('total_available', 0)}")
    print(f"  Newly found:      {last_scrape.get('new', 0)}")
    print(f"  Marked adopted:   {last_scrape.get('adopted', 0)}")
    print(f"  Timestamp:        {last_scrape.get('timestamp', '')}")


def main():
    print("Starting Miwuki scraper...")
    existing = load_existing_data()

    scraped_dogs = scrape_dogs()
    if not scraped_dogs:
        print("ERROR: No dogs scraped. Check selectors or network access.", file=sys.stderr)
        sys.exit(1)

    updated = merge_with_existing(existing, scraped_dogs)
    save_data(updated)
    print_changes(updated)


if __name__ == "__main__":
    main()
