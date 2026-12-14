"""One-shot imports of price lists, without crawling storefronts."""
import json
import re
from io import BytesIO
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile

import xlrd
from openpyxl import load_workbook

from catalog import MAX_FEED_BYTES, csv_rows, yml_rows

KNS_URL = "https://www.kns.ru/linkpics/news/knsrussia.zip"
OFFICIAL = {KNS_URL: ("KNS", "Общий прайс KNS", "kns")}
FILE_FORMATS = {"csv", "json", "xlsx", "xml", "yml", "kns"}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_file(stream):
    data = stream.read(MAX_FEED_BYTES + 1)
    if len(data) > MAX_FEED_BYTES:
        raise ValueError("Размер прайса превышает 8 МБ.")
    return data


def download(url):
    if url not in OFFICIAL:
        raise ValueError("Выберите опубликованный прайс из списка доступных URL.")
    request = Request(url, headers={"User-Agent": "RAM-Price-Monitor/1.0"})
    with build_opener(NoRedirect()).open(request, timeout=15) as response:
        return read_file(response)


def xlsx_rows(data):
    with ZipFile(BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 1024 or sum(entry.file_size for entry in entries) > 64 * 1024**2:
            raise ValueError("Слишком большой XLSX после распаковки.")
    book = load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)
    try:
        sheet = book.active
        if sheet is None or (sheet.max_row or 0) > 100001 or (sheet.max_column or 0) > 32:
            raise ValueError("Не поддерживается размер листа XLSX.")
        values = sheet.iter_rows(max_col=32, max_row=sheet.max_row or 100001, values_only=True)
        header = [str(cell or "").strip().lower() for cell in next(values, ())]
        if not {"name", "price"}.issubset(header):
            raise ValueError("В XLSX ожидаются столбцы name и price.")
        for row in values:
            yield dict(zip(header, row))
    finally:
        book.close()


def kns_rows(data):
    with ZipFile(BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) != 1 or entries[0].filename.lower() != "knsrussia.xls" or entries[0].file_size > 32 * 1024**2:
            raise ValueError("Ожидается официальный ZIP KNS с файлом knsrussia.xls.")
        workbook = xlrd.open_workbook(file_contents=archive.read(entries[0]), on_demand=True)
    try:
        sheet = workbook.sheet_by_index(0)
        for index in range(min(sheet.nrows, 30)):
            columns = sheet.row_values(index)
            if {"Номенклатура", "Розн", "Валюта"}.issubset(columns):
                break
        else:
            raise ValueError("В прайсе KNS не найдены колонки розничной цены.")
        label, retail, currency = (columns.index(key) for key in ("Номенклатура", "Розн", "Валюта"))
        for index in range(index + 1, sheet.nrows):
            row = sheet.row_values(index)
            title, _, details = str(row[label]).strip().partition(" || ")
            ddr = re.match(r"(DDR[345])\b", details, re.IGNORECASE)
            if not ddr:
                continue
            speed = re.search(r"частота:\s*(\d+)\s*(?:MHz|МГц)", details, re.IGNORECASE)
            capacity = re.search(r"(\d+)\s*модул\S*\s*на\s*(\d+)\s*(?:GB|ГБ)", details, re.IGNORECASE)
            yield {
                "name": title, "price": row[retail], "currency": row[currency],
                "ddr": ddr.group(1).upper(), "form_factor": details,
                "manufacturer": title.partition(" ")[0],
                "capacity": int(capacity[1]) * int(capacity[2]) if capacity else None,
                "speed": speed[1] if speed else None,
            }
    finally:
        workbook.release_resources()


def import_rows(data, format_name):
    if format_name == "json":
        rows = json.loads(data)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Ожидается JSON-массив объектов.")
        return rows
    return {
        "csv": csv_rows, "xml": yml_rows, "yml": yml_rows,
        "xlsx": xlsx_rows, "kns": kns_rows,
    }[format_name](data)
