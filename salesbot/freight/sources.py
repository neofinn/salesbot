"""Free government records that name companies with truckload or container freight."""

from __future__ import annotations

import asyncio
import os
import re
import struct
import zipfile
from collections import defaultdict
from collections.abc import AsyncIterator
from datetime import date, timedelta
from typing import Any

import httpx

FMCSA = "https://data.transportation.gov/resource/az4n-8mr2.json"
USASPENDING = "https://api.usaspending.gov/api/v2/"
CANADA = "https://ised-isde.canada.ca/site/ised/sites/default/files/documents/"
CANADA_IMPORTERS = "cid-bdic-majorimportersbyhs6bycountry2024.xls"
CANADA_PRODUCTS = "cid-bdic-hs6description2024.xls"
PAGE = 500

# What a company may tell the US truck regulator its own trucks carry: search word -> (column, likely trailer).
CARGO = {
    "food": ("crgo_coldfood", "reefer"), "produce": ("crgo_produce", "reefer"), "meat": ("crgo_meat", "reefer"),
    "beverages": ("crgo_beverages", "dry van"), "paper": ("crgo_paperprod", "dry van"),
    "metal": ("crgo_metalsheet", "flatbed"), "building materials": ("crgo_bldgmat", "flatbed"),
    "lumber": ("crgo_logpole", "flatbed"), "machinery": ("crgo_machlrg", "flatbed"),
    "chemicals": ("crgo_chem", "tank or dry van"), "bulk": ("crgo_drybulk", "bulk"),
    "grain": ("crgo_grainfeed", "bulk"), "farm supplies": ("crgo_farmsupp", "dry van"),
    "containers": ("crgo_intermodal", "container"), "general freight": ("crgo_genfreight", "dry van"),
}
PROVINCES = {
    "Alberta": "AB", "British Columbia": "BC", "Manitoba": "MB", "New Brunswick": "NB", "Newfoundland and Labrador": "NL",
    "Newfoundland": "NL", "Northwest Territories": "NT", "Nova Scotia": "NS", "Nunavut": "NU", "Ontario": "ON",
    "Prince Edward Island": "PE", "Quebec": "QC", "Saskatchewan": "SK", "Yukon": "YT", "Yukon Territory": "YT",
}
# Other freight companies are competitors, and these others rarely buy truckloads.
SKIP = re.compile(
    r"\b(logistics?|logistique|freight|forward(ers?|ing)|customs?|courier|cargo|shipping|transport(ation)?|trucking|"
    r"truckway|brokers?|fedex|ups|dhl|purolator|leasing|rental|truck (center|sales)|university|college|school|county|"
    r"city of|state of|salvation army|church|power|energy|telephone|verizon|electric (co|company|llc))\b", re.I)


class SourceError(Exception):
    """A search that cannot run, in words the owner can act on."""


async def _get(client: httpx.AsyncClient, method: str, url: str, **kwargs: Any) -> httpx.Response:
    for wait in (4, 8, 16, None):  # these free services often ask callers to slow down
        try:
            resp = await client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise SourceError(f"Could not reach {httpx.URL(url).host}: {type(exc).__name__}") from exc
        if resp.status_code != 429 or wait is None:
            break
        await asyncio.sleep(wait)
    if resp.status_code >= 400:
        raise SourceError(f"{httpx.URL(url).host} answered {resp.status_code}. Try again in a few minutes.")
    return resp


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=90, follow_redirects=True)


async def us_fleets(product: str, state: str, data_dir: str) -> AsyncIterator[dict[str, Any]]:
    """US companies hauling their own goods with 10 or more trucks, biggest fleet first."""
    if product not in CARGO:
        raise SourceError(f"For us_fleets the product is one of: {', '.join(CARGO)}")
    column, trailer = CARGO[product]
    where = ("status_code='A' AND carrier_operation='A' AND classdef='PRIVATE PROPERTY' AND phy_country='US' "
             f"AND {column}='X' AND crgo_utility IS NULL AND crgo_construct IS NULL AND crgo_passengers IS NULL "
             "AND power_units::number BETWEEN 10 AND 5000" + (f" AND phy_state='{state}'" if state else ""))
    async with _client() as client:
        for page in range(20):
            rows = (await _get(client, "GET", FMCSA, params={
                "$where": where, "$order": "power_units::number DESC, dot_number", "$limit": PAGE,
                "$offset": page * PAGE})).json()
            for row in rows:
                yield {
                    "company": row["legal_name"], "country": "US", "state": row.get("phy_state", ""),
                    "city": row.get("phy_city", "").title(), "phone": row.get("phone", ""),
                    "email": row.get("email_address", "").lower(), "products": product, "trailer": trailer,
                    "size": f"{row['power_units']} own trucks",
                    "reason": f"I saw in the federal carrier records that {{company}} hauls its own {product}.",
                    "source": f"FMCSA company census, DOT {row.get('dot_number', '')}",
                    "notes": f"Officer on file: {row['company_officer_1'].title()} (the email may not be theirs)"
                             if row.get("company_officer_1") else ""}
            if len(rows) < PAGE:
                return


async def usda_suppliers(product: str, state: str, data_dir: str) -> AsyncIterator[dict[str, Any]]:
    """Companies USDA's buying agency paid in the last year, largest first. No phone or email in these records."""
    if len(product) < 3:
        raise SourceError("Use a food word of three letters or more, such as beef or cheese.")
    today = date.today()
    async with _client() as client:
        rows = (await _get(client, "POST", f"{USASPENDING}search/spending_by_category/recipient/", json={
            "filters": {"time_period": [{"start_date": str(today - timedelta(days=365)), "end_date": str(today)}],
                        "award_type_codes": ["A", "B", "C", "D"], "keywords": [product],
                        "agencies": [{"type": "awarding", "tier": "subtier", "name": "Agricultural Marketing Service"}]},
            "limit": 100, "page": 1})).json()["results"]
        for row in rows:
            if row["amount"] <= 0 or not row["recipient_id"]:
                continue
            place = (await _get(client, "GET", f"{USASPENDING}recipient/{row['recipient_id']}/")).json()["location"]
            if place.get("country_code") == "USA" and state in ("", place.get("state_code")):
                yield {
                    "company": row["name"], "country": "US", "state": place.get("state_code") or "",
                    "city": (place.get("city_name") or "").title(), "products": product, "trailer": "",
                    "size": f"${row['amount']:,.0f} of USDA orders in a year",
                    "reason": f"I saw that {{company}} supplies {product} to the USDA.",
                    "source": "USAspending.gov, USDA AMS contracts"}


async def canada_importers(product: str, state: str, data_dir: str) -> AsyncIterator[dict[str, Any]]:
    """Canadian companies importing a product from the US, most product lines first. No phone or email."""
    folder = os.path.join(data_dir, "freight")
    os.makedirs(folder, exist_ok=True)
    async with _client() as client:
        for name in (CANADA_IMPORTERS, CANADA_PRODUCTS):
            path = os.path.join(folder, name)
            if not os.path.exists(path):
                data = (await _get(client, "GET", CANADA + name)).content
                with open(path + ".part", "wb") as fh:
                    fh.write(data)
                os.replace(path + ".part", path)
    for item in await asyncio.to_thread(_canada, folder, product.lower(), state):
        yield item


def _canada(folder: str, product: str, state: str) -> list[dict[str, Any]]:
    names = {r["HS6-SH6"]: r["DESCRIPTION_ENG"] for r in read_sheet(os.path.join(folder, CANADA_PRODUCTS))}
    codes = {c for c, text in names.items()
             if (c.startswith(product) if product.isdigit() else all(w in text.lower() for w in product.split()))}
    if not codes:
        raise SourceError(f"No customs product matches {product!r}. Try one plain word, or the start of an HS code.")
    lines: dict[str, set[str]] = defaultdict(set)
    places: dict[str, tuple[str, str]] = {}
    for row in read_sheet(os.path.join(folder, CANADA_IMPORTERS)):
        if row["COUNTRY"] == "United States" and row["HS6-SH6"] in codes:
            company = row["COMPANY-ENTREPRISE"]
            lines[company].add(row["HS6-SH6"])
            places[company] = (row.get("CITY-VILLE", ""), PROVINCES.get(row.get("PROVINCE_ENG", ""), ""))
    word = "goods" if product.isdigit() else product
    return [{
        "company": company, "country": "CA", "state": places[company][1], "city": places[company][0],
        "products": "; ".join(names[c] for c in sorted(lines[company])[:3])[:300], "trailer": "",
        "size": f"{len(lines[company])} product lines from the US",
        "reason": f"I saw that {{company}} imports {word} from the US.",
        "source": "Canadian Importers Database 2024"}
        for company in sorted(lines, key=lambda c: (-len(lines[c]), c))
        if places[company][1] and state in ("", places[company][1])]


def _records(data: bytes):
    """Split a binary Excel sheet into (type, body) records."""
    at = 0
    while at < len(data):
        kind = data[at]
        at += 1
        if kind & 0x80:
            kind = kind & 0x7F | (data[at] & 0x7F) << 7
            at += 1
        size = shift = 0
        while True:
            byte = data[at]
            at += 1
            size |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                break
        yield kind, data[at:at + size]
        at += size


def read_sheet(path: str):
    """Rows of the first sheet by column title. The government files are binary Excel with inline text."""
    row: dict[int, str] = {}
    titles: dict[int, str] | None = None
    with zipfile.ZipFile(path) as book:
        data = book.read("xl/worksheets/sheet1.bin")
    for kind, body in _records(data + b"\x00\x00"):  # the added empty row closes the last one
        if kind == 0:
            if row and titles is None:
                titles = row
            elif row and titles:
                yield {titles[column]: text for column, text in row.items()}
            row = {}
        elif kind == 62:
            column, length = struct.unpack_from("<I", body)[0], struct.unpack_from("<I", body, 9)[0]
            row[column] = body[13:13 + 2 * length].decode("utf-16-le")


SOURCES = {"us_fleets": us_fleets, "usda_suppliers": usda_suppliers, "canada_importers": canada_importers}
