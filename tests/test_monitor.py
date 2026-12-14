import csv
import io
from http.client import IncompleteRead

import pytest

import catalog
import run
from app import create_app


STORE = {"name": "Магазин", "url": "https://example.com/feed.csv", "format": "csv"}
TIMESTAMP = "2026-01-01T00:00:00+00:00"


def test_index_without_sources():
    client = create_app({"RAM_SOURCES": []}).test_client()
    assert b"/static/monitor.js" in client.get("/").data
    assert client.get("/static/monitor.js").status_code == 200
    assert client.get("/api/offers").json == {"configured": False, "offers": [], "sources": []}


@pytest.mark.parametrize("query", ["ddr=DDR9", "capacity=-2", "sort=bad", "min_price=2&max_price=1"])
def test_invalid_filters(query):
    client = create_app({"RAM_SOURCES": []}).test_client()
    assert client.get("/api/offers?" + query).status_code == 400


def test_filtering_sorting_and_csv(monkeypatch):
    data = (
        "name,url,price,ddr,capacity,speed,manufacturer,sku\n"
        "=16 GB,https://example.com/a,2500,DDR4,16,3200,Kingston,ABC\n"
        "Kingston DDR4,https://example.com/b,2000,DDR4,16,3200,Kingston,XYZ\n"
        "Kingston DDR5,https://example.com/c,5000,DDR5,32,5600,Kingston,DEF\n"
    ).encode()
    rows = [catalog.normalize(row, STORE, TIMESTAMP) for row in catalog.csv_rows(data)]
    monkeypatch.setattr(catalog, "fetch", lambda source: (rows, TIMESTAMP))
    client = create_app({"RAM_SOURCES": [STORE]}).test_client()
    query = "?ddr=DDR4&capacity=16&speed=3200&manufacturer=kingston&max_price=3000&sort=price_desc"
    response = client.get("/api/offers" + query)
    assert [offer["sku"] for offer in response.json["offers"]] == ["ABC", "XYZ"]
    export = client.get("/api/offers.csv" + query)
    assert export.status_code == 200
    rows = list(csv.DictReader(io.StringIO(export.data.decode("utf-8-sig"))))
    assert [row["sku"] for row in rows] == ["ABC", "XYZ"]
    assert rows[0]["name"] == "'=16 GB"


@pytest.mark.parametrize("error", [OSError("offline"), IncompleteRead(b"partial")])
def test_cache_fresh_stale_and_unavailable(monkeypatch, error):
    current_time = [0]
    calls = []

    def fetch(source):
        calls.append(source)
        if len(calls) > 1:
            raise error
        return [], TIMESTAMP

    monkeypatch.setattr(catalog, "monotonic", lambda: current_time[0])
    monkeypatch.setattr(catalog, "fetch", fetch)
    client = create_app({"RAM_SOURCES": [STORE]}).test_client()
    assert client.get("/api/offers").json["sources"][0]["status"] == "ok"
    current_time[0] = 299
    assert client.get("/api/offers").json["sources"][0]["status"] == "ok"
    assert len(calls) == 1
    current_time[0] = 300
    assert client.get("/api/offers").json["sources"][0]["status"] == "stale"
    current_time[0] = 1800
    response = client.get("/api/offers")
    assert response.status_code == 503
    assert response.json["sources"][0]["status"] == "unavailable"


def test_city_stores_and_form_factor(monkeypatch):
    sources = [
        dict(STORE, name="Омский", region="Омск"),
        dict(STORE, name="Томский", region="Томск"),
        dict(STORE, name="Онлайн", region=""),
    ]
    calls = []

    def fetch(source):
        calls.append(source["name"])
        row = dict(name="Модуль DDR5", url="https://example.com/ram", price="3200",
                   form_factor="SODIMM", image_url="https://example.com/ram.webp")
        return [catalog.normalize(row, source, TIMESTAMP)], TIMESTAMP

    monkeypatch.setattr(catalog, "fetch", fetch)
    client = create_app({"RAM_SOURCES": sources}).test_client()
    options = client.get("/api/options").json["cities"]
    assert options == [
        {"name": "Омск", "stores": ["Омский", "Онлайн"]},
        {"name": "Томск", "stores": ["Томский", "Онлайн"]},
    ]
    assert client.get("/api/offers?form_factor=DIMM").json["offers"] == []
    assert calls == ["Омский", "Онлайн"]
    rows = client.get("/api/offers", query_string=[
        ("city", "Томск"), ("store", "Томский"), ("store", "Онлайн"), ("form_factor", "SO-DIMM"),
    ]).json["offers"]
    assert [row["store"] for row in rows] == ["Томский", "Онлайн"]
    assert all(row["image_url"] == "https://example.com/ram.webp" for row in rows)


def test_busy_port(monkeypatch, capsys):
    monkeypatch.setenv("RAM_PORT", "8080")

    def busy(*args, **kwargs):
        raise OSError("address in use")

    monkeypatch.setattr(run, "bind_server", busy)
    assert run.main() == 1
    assert "8080" in capsys.readouterr().err


def test_opens_browser_only_after_http_response(monkeypatch):
    calls = []

    class Response:
        status = 200

        def __enter__(self):
            calls.append("ready")
            return self

        def __exit__(self, *exc):
            pass

    class Opener:
        def open(self, url, timeout):
            assert url == "http://127.0.0.1:8080/"
            return Response()

    monkeypatch.setattr(run, "build_opener", lambda handler: Opener())
    monkeypatch.setattr(run.webbrowser, "open", lambda url: calls.append("browser") or True)
    run.open_when_ready("http://127.0.0.1:8080/")
    assert calls == ["ready", "browser"]
