import csv
import os
from datetime import datetime, timezone
from http.client import HTTPException
from io import StringIO
from threading import Event, Lock, Thread
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError

from flask import Flask, Response, jsonify, render_template, request
from jinja2 import TemplateNotFound

from defusedxml.common import DefusedXmlException
from openpyxl.utils.exceptions import InvalidFileException
from xlrd.biffh import XLRDError

from catalog import Catalog, DDR_TYPES, MAX_FEED_BYTES, load_sources, normalize
from imports import FILE_FORMATS, KNS_URL, OFFICIAL, download, import_rows, read_file
from rates import ExchangeRates

CSV_FIELDS = (
    "store", "name", "url", "manufacturer", "sku", "ddr", "capacity",
    "speed", "form_factor", "price", "currency", "availability", "region", "fetched_at", "stale",
    "original_price", "original_currency", "rate", "rate_date", "rate_source", "rate_cached",
)
IMPORT_ERRORS = (ValueError, KeyError, TypeError, csv.Error, ParseError, DefusedXmlException,
                 XLRDError, BadZipFile, InvalidFileException, IndexError, OSError, HTTPException)


def make_filters(args):
    filters = {key: args.get(key, "").strip() for key in ("q", "ddr", "manufacturer", "sort", "form_factor")}
    filters["form_factor"] = filters["form_factor"].upper()
    if filters["form_factor"] not in ("", "DIMM", "SO-DIMM"):
        raise ValueError("Укажите DIMM или SO-DIMM.")
    filters["ddr"] = filters["ddr"].upper()
    if filters["ddr"] and filters["ddr"] not in DDR_TYPES:
        raise ValueError("Укажите DDR3, DDR4 или DDR5.")
    if filters["sort"] not in ("", "price_asc", "price_desc"):
        raise ValueError("Неизвестная сортировка.")
    for key in ("capacity", "speed", "min_price", "max_price"):
        raw = args.get(key, "").strip()
        if raw and not (raw.isascii() and raw.isdecimal() and len(raw) <= 10):
            raise ValueError("Числовые фильтры должны быть неотрицательными целыми числами.")
        filters[key] = int(raw) if raw else None
    low, high = filters["min_price"], filters["max_price"]
    if low is not None and high is not None and low > high:
        raise ValueError("Минимальная цена больше максимальной.")
    return filters


def matches(offer, filters):
    query = filters["q"].casefold()
    if query and not any(query in offer[field].casefold() for field in ("name", "sku")):
        return False
    for key in ("ddr", "capacity", "speed", "form_factor"):
        if filters[key] not in ("", None) and filters[key] != offer.get(key):
            return False
    if filters["manufacturer"] and filters["manufacturer"].casefold() != offer["manufacturer"].casefold():
        return False
    low, high = filters["min_price"], filters["max_price"]
    if (low is not None or high is not None) and offer.get("currency", "RUB") != "RUB":
        return False
    return (low is None or low <= offer["price"]) and (high is None or offer["price"] <= high)


def csv_cell(value):
    if isinstance(value, str) and (
        value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@"))
    ):
        return "'" + value
    return value


def create_app(config=None):
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAX_FEED_BYTES + 65536
    app.config.update(config or {})
    sources = app.config.get("RAM_SOURCES")
    catalog = Catalog(load_sources() if sources is None else sources)
    exchange = ExchangeRates()
    kns_lock = Lock()
    startup_pending = Event()

    def save_snapshot(data, name, region, format_name):
        source = dict(name=name, region=region, imported=True)
        timestamp = datetime.now(timezone.utc).isoformat()
        rows = {}
        for record in import_rows(data, format_name):
            row = normalize(record, source, timestamp)
            if row:
                key = (row["url"] or row["name"], row["currency"])
                if key not in rows or row["price"] < rows[key]["price"]:
                    rows[key] = row
                if len(rows) > 10000:
                    raise ValueError("Слишком много предложений в прайсе.")
        if not rows:
            raise ValueError("В прайсе не найдены подходящие предложения DDR3, DDR4 или DDR5.")
        catalog.save_import(source, list(rows.values()), timestamp)
        return len(rows)

    def refresh_kns():
        with kns_lock:
            return save_snapshot(download(KNS_URL), *OFFICIAL[KNS_URL])

    def startup_load():
        try:
            refresh_kns()
        except IMPORT_ERRORS as error:
            app.logger.warning("Не удалось загрузить прайс KNS: %s", type(error).__name__)
        finally:
            startup_pending.clear()

    if app.config.get("KNS_AUTOLOAD", os.getenv("RAM_KNS_AUTOLOAD") == "1"):
        startup_pending.set()
        Thread(target=startup_load, name="kns-startup", daemon=True).start()

    def local_imports():
        host = request.host.lower()
        return request.remote_addr in ("127.0.0.1", "::1") and (
            host.split(":", 1)[0] in ("localhost", "127.0.0.1")
            or host == "[::1]" or host.startswith("[::1]:")
        )

    @app.post("/api/refresh")
    def refresh_prices():
        if not local_imports() or request.headers.get("X-RAM-Import") != "1":
            return jsonify(error="Обновление доступно только из локального интерфейса."), 403
        catalog.refresh_feeds()
        exchange.invalidate()
        try:
            count = refresh_kns()
        except IMPORT_ERRORS:
            return jsonify(error="Не удалось обновить KNS. Предыдущий прайс сохранён, если он был загружен."), 502
        return jsonify(count=count, region=OFFICIAL[KNS_URL][1], imports=catalog.list_imports())

    @app.route("/api/imports", methods=["GET", "POST", "DELETE"])
    def manage_imports():
        if not local_imports():
            return jsonify(error="Управление импортом доступно только локально."), 403
        if request.method == "GET":
            return jsonify(imports=catalog.list_imports(), official=[
                {"url": url, "name": name, "region": region}
                for url, (name, region, _) in OFFICIAL.items()
            ])
        if request.headers.get("X-RAM-Import") != "1":
            return jsonify(error="Требуется запрос из интерфейса приложения."), 403
        if request.method == "DELETE":
            body = request.get_json()
            if not isinstance(body, dict) or not all(isinstance(body.get(key), str) for key in ("name", "region")):
                return jsonify(error="Некорректный источник."), 400
            catalog.remove_import(body["name"], body["region"])
            return jsonify(imports=catalog.list_imports())
        try:
            if bool(request.form.get("url")) == bool(request.files.get("file")):
                raise ValueError("Укажите один URL или один файл.")
            url = request.form.get("url", "").strip()
            if url:
                if url != KNS_URL:
                    raise ValueError("Выберите опубликованный прайс из списка доступных URL.")
                count, region = refresh_kns(), OFFICIAL[url][1]
            else:
                file = request.files.get("file")
                name = request.form.get("name", "").strip()
                region = request.form.get("region", "").strip() or "Омск"
                format_name = request.form.get("format", "")
                if not file or not name or len(name) > 80 or len(region) > 80 or format_name not in FILE_FORMATS:
                    raise ValueError("Укажите файл, формат, магазин и город.")
                data = read_file(file.stream)
                count = save_snapshot(data, name, region, format_name)
        except ValueError as error:
            return jsonify(error=str(error)), 400
        except (KeyError, TypeError, csv.Error, ParseError, DefusedXmlException,
                XLRDError, BadZipFile, InvalidFileException, IndexError):
            return jsonify(error="Не удалось разобрать прайс. Проверьте формат, поля и наличие розничных цен DDR3–DDR5."), 400
        except (OSError, HTTPException):
            return jsonify(error="Источник не ответил. Попробуйте загрузить официальный файл вручную."), 502
        return jsonify(count=count, region=region, imports=catalog.list_imports()), 201

    @app.get("/api/options")
    def options():
        return jsonify(cities=[{"name": city, "stores": catalog.stores(city)} for city in catalog.cities()],
                       startup_pending=startup_pending.is_set())

    @app.get("/")
    def index():
        try:
            return render_template("index.html")
        except TemplateNotFound as error:
            if error.name != "index.html":
                raise
            return '<html lang="ru"><title>RAM Price Monitor</title><a href="/api/offers">Предложения</a></html>'

    @app.get("/api/offers")
    @app.get("/api/offers.csv")
    def offers():
        try:
            filters = make_filters(request.args)
        except ValueError as error:
            return jsonify(error=str(error)), 400
        city = request.args.get("city", "Омск").strip() or "Омск"
        selected = set(request.args.getlist("store"))
        rows, statuses = catalog.read(city, selected)
        if statuses and all(source["status"] == "unavailable" for source in statuses):
            return jsonify(error="Магазины недоступны.", offers=[], sources=statuses), 503
        facets = {
            key: sorted({offer[key] for offer in rows if offer.get(key)})
            for key in ("manufacturer", "capacity", "speed")
        }
        rows = [offer for offer in exchange.apply(rows) if matches(offer, filters)]
        rows.sort(key=lambda offer: offer["price"], reverse=filters["sort"] == "price_desc")
        rows.sort(key=lambda offer: offer.get("currency", "RUB") != "RUB")
        if request.path.endswith(".csv"):
            output = StringIO(newline="")
            writer = csv.writer(output)
            writer.writerow(CSV_FIELDS)
            writer.writerows([csv_cell(offer.get(field)) for field in CSV_FIELDS] for offer in rows)
            return Response(
                "\ufeff" + output.getvalue(),
                content_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": 'attachment; filename="ram-offers.csv"'},
            )
        payload = dict(offers=rows, sources=statuses, configured=bool(statuses))
        if statuses:
            payload["facets"] = facets
            payload["last_updated_at"] = max((source["fetched_at"] for source in statuses if source["fetched_at"]), default=None)
        return jsonify(payload)

    return app
