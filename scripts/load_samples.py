"""Load data/sample_tickets.json into a running server, optionally smoke-testing it.

Usage:
    python scripts/load_samples.py [--base-url URL] [--check]
"""

import argparse
import json
import sys
from pathlib import Path

import httpx

SAMPLES_PATH = Path(__file__).resolve().parent.parent / "data" / "sample_tickets.json"


def load_tickets(client: httpx.Client, tickets: list[dict]) -> bool:
    ok = True
    for ticket in tickets:
        response = client.post("/tickets", json=ticket)
        outcome = {202: "created", 200: "already existed"}.get(response.status_code, "FAILED")
        print(f"{ticket['id']}: {response.status_code} {outcome}")
        ok = ok and response.status_code in (200, 202)
    return ok


def item_ids(response: httpx.Response) -> list[str]:
    return [item["id"] for item in response.json()["items"]]


def total(client: httpx.Client) -> int:
    return client.get("/tickets").json()["total"]


def run_checks(client: httpx.Client, tickets: list[dict]) -> bool:
    original = next(t for t in tickets if t["id"] == "t-1001")

    def unknown_id_is_404() -> bool:
        response = client.get("/tickets/t-9999")
        return response.status_code == 404 and response.json()["error"]["code"] == "ticket_not_found"

    def list_all() -> bool:
        response = client.get("/tickets")
        return response.status_code == 200 and response.json()["total"] >= 10

    def second_page_does_not_overlap() -> bool:
        first = item_ids(client.get("/tickets", params={"limit": 3}))
        second = item_ids(client.get("/tickets", params={"limit": 3, "offset": 3}))
        return len(second) == 3 and set(first).isdisjoint(second)

    def repost_is_idempotent() -> bool:
        before = total(client)
        response = client.post("/tickets", json=original)
        return response.status_code == 200 and total(client) == before

    checks = [
        ("GET /tickets/t-1001 -> 200",
         lambda: client.get("/tickets/t-1001").status_code == 200),
        ("GET /tickets/t-9999 -> 404 ticket_not_found", unknown_id_is_404),
        ("GET /tickets -> 200, total >= 10", list_all),
        ("GET /tickets?limit=3 -> 3 items",
         lambda: len(item_ids(client.get("/tickets", params={"limit": 3}))) == 3),
        ("GET /tickets?limit=3&offset=3 -> 3 new items", second_page_does_not_overlap),
        ("GET /tickets?category=urgent -> 422",
         lambda: client.get("/tickets", params={"category": "urgent"}).status_code == 422),
        ("Re-POST t-1001 unchanged -> 200, no duplicate", repost_is_idempotent),
        ("POST t-1001 with different body -> 409",
         lambda: client.post("/tickets", json={**original, "body": "changed"}).status_code == 409),
    ]

    passed = 0
    for name, check in checks:
        try:
            ok = check()
        except (KeyError, TypeError, ValueError):  # response wasn't the expected shape
            ok = False
        passed += ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")

    print(f"\n{passed}/{len(checks)} checks passed")
    return passed == len(checks)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--check", action="store_true", help="smoke-test the read endpoints after loading")
    args = parser.parse_args()

    tickets = json.loads(SAMPLES_PATH.read_text())

    try:
        with httpx.Client(base_url=args.base_url, timeout=5) as client:
            ok = load_tickets(client, tickets)
            if args.check:
                print()
                ok = run_checks(client, tickets) and ok
    except httpx.TransportError as exc:
        print(f"Could not reach {args.base_url} ({exc}).", file=sys.stderr)
        print("Is the server running? Start it with: uvicorn app.main:app", file=sys.stderr)
        return 1

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
