import csv
import json
import logging
import os
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from io import StringIO
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree.ElementTree import ParseError

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

DDR_TYPES = ("DDR3", "DDR4", "DDR5")
MAX_FEED_BYTES = 8 * 1024 * 1024
LOGGER = logging.getLogger(__name__)


def http_url(value, *, https_only=False):
    try:
        parsed = urlsplit(value)
        schemes = ("https",) if https_only else ("http", "https")
        return parsed.scheme in schemes and bool(parsed.hostname) and parsed.username is None
    except ValueError:
        return False


def load_sources():
    sources = json.loads(os.environ.get("RAM_SOURCES", "[]"))
    if not isinstance(sources, list) or len(sources) > 16:
        raise ValueError("RAM_SOURCES: ожидается массив не более чем из 16 источников.")
    names = set()
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError("RAM_SOURCES: ожидается объект источника.")
        name, url = source.get("name"), source.get("url")
        region = source.get("region", "")
        if (
            not isinstance(name, str) or not name.strip()
            or not isinstance(url, str) or not http_url(url, https_only=True)
            or source.get("format") not in ("csv", "yml")
            or not isinstance(region, str)
        ):
            raise ValueError("RAM_SOURCES: нужны имя, HTTPS URL и формат csv/yml.")
        key = (name.strip().casefold(), region.strip().casefold())
        if key in names:
            raise ValueError("RAM_SOURCES: имя магазина должно быть уникальным в пределах города.")
        names.add(key)
        source.update(name=name.strip(), region=region.strip())
    return sources


def normalize(row, source, fetched_at):
    def field(name):
        value = row.get(name)
        return str(value).strip() if value is not None else ""

    def integer(name, units):
        match = re.fullmatch(rf"([1-9]\d{{0,7}})\s*(?:{units})?", field(name), re.IGNORECASE)
        return int(match.group(1)) if match else None

    name, url, ddr = field("name"), field("url"), field("ddr").upper()
    if not ddr:
        match = re.search(r"\bDDR[345]\b", name, re.IGNORECASE)
        ddr = match.group().upper() if match else ""
    if not name or (not http_url(url) and not (source.get("imported") and not url)) or ddr not in DDR_TYPES:
        return None
    currency = field("currency").upper()
    if currency not in ("", "RUB", "RUR") and not re.fullmatch(r"[A-Z]{3}", currency):
        return None
    try:
        price = Decimal(field("price").replace(",", "."))
    except InvalidOperation:
        return None
    if not price.is_finite() or not 0 < price <= 100_000_000:
        return None
    manufacturer, sku = field("manufacturer"), field("sku")
    form_factor = field("form_factor") or field("форм-фактор")
    form_match = re.search(r"\b(SO[ -]?DIMM|DIMM)\b", form_factor or name, re.IGNORECASE)
    image = field("image_url")
    return {
        "store": source["name"], "name": name, "url": url,
        "manufacturer": manufacturer, "sku": sku, "ddr": ddr,
        "capacity": integer("capacity", "ГБ|GB"),
        "speed": integer("speed", "MT/s|МТ/с|MHz|МГц"),
        "price": float(price), "availability": field("availability"),
        "currency": "RUB" if currency in ("", "RUB", "RUR") else currency,
        "original_price": str(price),
        "form_factor": form_match.group().upper().replace(" ", "").replace("-", "").replace("SODIMM", "SO-DIMM") if form_match else "",
        "image_url": image if http_url(image, https_only=True) else "",
        "region": source.get("region", ""), "fetched_at": fetched_at,
        "comparison_key": [manufacturer.casefold(), sku.casefold()] if manufacturer and sku else None,
    }


def yml_rows(data):
    root = fromstring(data)
    if root.tag != "yml_catalog" or root.find("./shop/offers") is None:
        raise ValueError("Некорректный каталог YML.")
    for offer in root.findall("./shop/offers/offer"):
        params = {
            param.get("name", "").strip().casefold(): (param.text or "").strip()
            for param in offer.findall("param")
        }
        yield {
            "name": offer.findtext("name") or offer.findtext("model"),
            "url": offer.findtext("url"),
            "manufacturer": offer.findtext("vendor"),
            "sku": offer.findtext("vendorCode"),
            "price": offer.findtext("price"),
            "currency": offer.findtext("currencyId"),
            "ddr": params.get("тип памяти"),
            "capacity": params.get("общий объем памяти") or params.get("объем комплекта"),
            "speed": params.get("частота памяти"),
            "availability": offer.get("available"),
            "form_factor": params.get("форм-фактор") or params.get("форм-фактор памяти"),
            "image_url": offer.findtext("picture"),
        }


def csv_rows(data):
    reader = csv.DictReader(StringIO(data.decode("utf-8-sig"), newline=""))
    if not {"name", "url", "price"}.issubset(reader.fieldnames or []):
        raise ValueError("Некорректный заголовок CSV.")
    yield from reader


class HTTPSRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not http_url(newurl, https_only=True):
            raise ValueError("Перенаправление фида на URL без HTTPS.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(source):
    request = Request(source["url"], headers={"User-Agent": "RAM-Price-Monitor/1.0"})
    with build_opener(HTTPSRedirectHandler()).open(request, timeout=5) as response:
        data = response.read(MAX_FEED_BYTES + 1)
    if len(data) > MAX_FEED_BYTES:
        raise ValueError("Размер фида превышает лимит.")
    rows = csv_rows(data) if source["format"] == "csv" else yml_rows(data)
    fetched_at = datetime.now(timezone.utc).isoformat()
    offers = {}
    for row in rows:
        offer = normalize(row, source, fetched_at)
        if offer is not None:
            current = offers.get(offer["url"])
            if current is None or offer["price"] < current["price"]:
                offers[offer["url"]] = offer
    return list(offers.values()), fetched_at


class SourceCache:
    def __init__(self, source):
        self.source = source
        self.lock = Lock()
        self.snapshot = ([], None)
        self.last_success = float("-inf")
        self.last_failure = float("-inf")

    def read(self):
        with self.lock:
            now = monotonic()
            if now - self.last_success < 300:
                return self.result("ok")
            if now - self.last_failure >= 30:
                try:
                    self.snapshot = fetch(self.source)
                except (OSError, HTTPException, ValueError, csv.Error, ParseError, DefusedXmlException) as error:
                    LOGGER.warning("Ошибка источника %s: %s", self.source["name"], type(error).__name__)
                    self.last_failure = monotonic()
                else:
                    self.last_success = monotonic()
                    return self.result("ok")
            status = "stale" if monotonic() - self.last_success < 1800 else "unavailable"
            return self.result(status)

    def result(self, status):
        rows, fetched_at = ([], None) if status == "unavailable" else self.snapshot
        return [{**row, "stale": status == "stale"} for row in rows], {
            "store": self.source["name"], "status": status, "fetched_at": fetched_at,
        }


class ImportedSource(SourceCache):
    def __init__(self, source, rows, timestamp):
        super().__init__(source)
        self.snapshot = (rows, timestamp)

    def read(self):
        return self.result("imported")


class Catalog:
    def __init__(self, sources):
        self.sources = [SourceCache(source) for source in sources]
        self.imports = {}
        self.import_lock = Lock()

    def save_import(self, source, rows, timestamp):
        cache = ImportedSource(source, rows, timestamp)
        key = (source["name"], source["region"])
        with self.import_lock:
            if key not in self.imports and len(self.imports) >= 8:
                raise ValueError("Можно хранить не более восьми импортированных прайсов.")
            if any((item.source["name"], item.source.get("region", "")) == key for item in self.sources):
                raise ValueError("Такой магазин и город уже настроены оператором.")
            self.imports[key] = cache

    def list_imports(self):
        with self.import_lock:
            return [{"name": name, "region": region, "count": len(cache.snapshot[0]),
                     "fetched_at": cache.snapshot[1]} for (name, region), cache in self.imports.items()]

    def remove_import(self, name, region):
        with self.import_lock:
            self.imports.pop((name, region), None)

    def all_sources(self):
        with self.import_lock:
            return [*self.sources, *self.imports.values()]

    def stores(self, city):
        return list(self.city_sources(city))

    def city_sources(self, city):
        matching = {}
        for source in self.all_sources():
            region = source.source.get("region", "").strip().casefold()
            name = source.source["name"]
            if region == city.casefold() or (not region and name not in matching):
                matching[name] = source
        return matching

    def cities(self):
        return list(dict.fromkeys(["Омск", *(
            source.source.get("region", "").strip() for source in self.all_sources()
            if source.source.get("region", "").strip()
        )]))

    def read(self, city, selected):
        offers, statuses = [], []
        for name, source in self.city_sources(city).items():
            if selected and name not in selected:
                continue
            rows, status = source.read()
            offers.extend(rows)
            statuses.append(status)
        return offers, statuses

    def refresh_feeds(self):
        for cache in self.sources:
            with cache.lock:
                cache.last_success = min(cache.last_success, monotonic() - 300)
                cache.last_failure = float("-inf")
