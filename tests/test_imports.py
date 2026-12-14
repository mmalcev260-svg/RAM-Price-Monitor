from io import BytesIO
from decimal import Decimal

import pytest
from openpyxl import Workbook

from app import create_app
import rates

HEADERS = {"X-RAM-Import": "1"}


def sample_file(format_name):
    if format_name == "csv":
        return b"name,url,price,ddr\nExample,https://example.test/ram,2500,DDR4\n"
    if format_name == "json":
        return b'[{"name":"Example","price":25,"currency":"USD","ddr":"DDR4"}]'
    workbook = Workbook()
    workbook.active.append(["name", "price", "ddr"])
    workbook.active.append(["Example", 2500, "DDR4"])
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


@pytest.mark.parametrize("format_name", ["csv", "json", "xlsx"])
def test_import_and_remove(format_name, monkeypatch):
    monkeypatch.setattr(rates, "fetch_rates", lambda: ("2026-01-01", {"USD": Decimal("81.123")}))
    client = create_app({"RAM_SOURCES": []}).test_client()

    def upload(data):
        return client.post("/api/imports", headers=HEADERS, data={
            "file": (BytesIO(data), f"prices.{format_name}"),
            "format": format_name, "name": "Магазин", "region": "Омск",
        })

    assert upload(sample_file(format_name)).status_code == 201
    assert upload(b"broken").status_code == 400
    offers = client.get("/api/offers?ddr=DDR4").json["offers"]
    assert len(offers) == 1
    assert offers[0]["currency"] == "RUB"
    if format_name == "json":
        assert offers[0]["price"] == 2028.08
        assert offers[0]["original_currency"] == "USD"
        assert offers[0]["original_price"] == "25"
        assert offers[0]["rate_date"] == "2026-01-01"
        assert offers[0]["rate_source"] == rates.RATE_SOURCE
        assert not client.get("/api/offers?min_price=2029").json["offers"]
    assert client.delete("/api/imports", headers=HEADERS, json={
        "name": "Магазин", "region": "Омск",
    }).status_code == 200
    assert client.get("/api/offers").json["offers"] == []


def test_import_rejects_non_local_and_unlisted_url():
    client = create_app({"RAM_SOURCES": []}).test_client()
    assert client.get("/api/imports", base_url="http://example.test").status_code == 403
    assert client.post("/api/imports").status_code == 403
    response = client.post("/api/imports", headers=HEADERS, data={"url": "https://example.test/price"})
    assert response.status_code == 400
    assert client.get("/api/imports").json["imports"] == []
