"""Official Bank of Russia exchange rates, cached only in memory."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from http.client import HTTPException
from threading import Lock
from time import monotonic
from urllib.request import build_opener
from xml.etree.ElementTree import ParseError

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from imports import NoRedirect

RATE_SOURCE = "https://www.cbr.ru/scripts/XML_daily.asp"


def fetch_rates():
    today = datetime.now(timezone(timedelta(hours=3))).date()
    url = f"{RATE_SOURCE}?date_req={today:%d/%m/%Y}"
    with build_opener(NoRedirect()).open(url, timeout=5) as response:
        body = response.read(256 * 1024 + 1)
    if len(body) > 256 * 1024:
        raise ValueError("Слишком большой ответ Банка России.")
    root = fromstring(body)
    date = datetime.strptime(root.attrib["Date"], "%d.%m.%Y").date()
    if root.tag != "ValCurs" or date > today:
        raise ValueError("Некорректная дата курса.")
    rates = {}
    for row in root.findall("Valute"):
        nominal = Decimal(row.findtext("Nominal", "0"))
        value = Decimal(row.findtext("Value", "0").replace(",", "."))
        if nominal.is_finite() and value.is_finite() and nominal > 0 and value > 0:
            rates[row.findtext("CharCode")] = value / nominal
    if not rates:
        raise ValueError("Банк России не вернул курсы.")
    return date.isoformat(), rates


class ExchangeRates:
    def __init__(self):
        self.lock = Lock()
        self.snapshot = (None, {})
        self.next_attempt = 0
        self.last_success = float("-inf")
        self.failed = False

    def invalidate(self):
        with self.lock:
            self.next_attempt = 0

    def read(self):
        with self.lock:
            if monotonic() >= self.next_attempt:
                try:
                    self.snapshot = fetch_rates()
                except (OSError, HTTPException, ValueError, KeyError, InvalidOperation, ParseError, DefusedXmlException):
                    self.next_attempt = monotonic() + 60
                    self.failed = True
                else:
                    self.last_success = monotonic()
                    self.next_attempt = self.last_success + 900
                    self.failed = False
            date, rates = self.snapshot if monotonic() - self.last_success <= 72 * 3600 else (None, {})
            return date, rates, self.failed

    def apply(self, rows):
        needs_rate = any(row.get("currency", "RUB") != "RUB" for row in rows)
        date, rates, cached = self.read() if needs_rate else (None, {}, False)
        result = []
        for row in rows:
            currency = row.get("currency", "RUB")
            original = row.get("original_price", row["price"])
            converted = {**row, "original_price": original, "original_currency": currency}
            rate = rates.get(currency)
            if rate:
                price = (Decimal(str(original)) * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                converted.update(price=float(price), currency="RUB", rate=float(rate), rate_date=date,
                                 rate_source=RATE_SOURCE, rate_cached=cached)
            result.append(converted)
        return result
