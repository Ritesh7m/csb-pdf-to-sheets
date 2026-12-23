"""Read ECCS shipping bills as data. PDF content is never executed."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
import re

import pdfplumber
import pycountry

HEADERS = [
    "AWB_NO", "RECIPIENT_NAME", "RECIPIENT_COUNTRY", "PIECES", "WEIGHT_KGS",
    "COMMODITY_DESCRIPTION", "CLASS", "INVOICE_NUMBER", "INVOICE_DATE",
    "VALUE_OF_THE_SHIPMENT_IN_INR", "SB NUMBER", "SHIPPING BILL NO", "SB_DATE",
    "EGM NUMBER", "EGM_DATE",
]


class ExtractionError(ValueError):
    pass


def shipping_bill_fields(sb_number: str) -> dict[str, str]:
    """Derive the bill number and DDMM text from the final CSB segments."""
    match = re.fullmatch(r"CSB(?:IV|V)_[A-Z]+_\d{4}-\d{4}_(\d{4})_(\d+)", sb_number)
    if not match:
        raise ExtractionError(f"Unrecognized CSB number: {sb_number}")
    return {"SHIPPING BILL NO": match[2], "SB_DATE": match[1]}


def clean(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def label(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (value or "").lower())


@dataclass
class Shipment:
    values: dict

    def row(self) -> list:
        return [self.values[h] for h in HEADERS]


def number(value: str, field: str, integer: bool = False):
    try:
        parsed = Decimal(value.replace(",", "").strip())
        if not parsed.is_finite() or parsed < 0 or (integer and parsed != parsed.to_integral_value()):
            raise InvalidOperation
        return int(parsed) if integer else float(parsed)
    except (InvalidOperation, ValueError):
        raise ExtractionError(f"Invalid {field}: {value!r}") from None


def date(value: str) -> str:
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d", "%d/%m/%y"):
        try:
            return datetime.strptime(clean(value), fmt).strftime("%d-%m-%Y")
        except ValueError:
            continue
    raise ExtractionError(f"Unrecognized date: {value!r}")


def country(address: str) -> str:
    text = clean(address).upper()
    aliases = {"UNITED STATES OF AMERICA": "US", "UNITED STATES": "US", "USA": "US",
               "U.S.A.": "US", "UNITED KINGDOM": "GB", "UK": "GB", "UAE": "AE"}
    candidates = dict(aliases)
    for item in pycountry.countries:
        for name in (item.name, getattr(item, "official_name", ""), getattr(item, "common_name", "")):
            if name:
                candidates.setdefault(name.upper(), item.alpha_2)
    # Longest country names first; suffix may contain a postal code.
    for name in sorted(candidates, key=len, reverse=True):
        postal_suffix = r"(?:[\s,\d-]*|[\s,]+(?=[A-Z0-9 -]{0,16}$)(?=[A-Z0-9 -]*\d)[A-Z0-9 -]+)$"
        if re.search(r"(?<![A-Z])" + re.escape(name) + r"(?![A-Z])" + postal_suffix, text):
            return candidates[name]
    code = re.search(r"(?:^|[,(\s])([A-Z]{2})\)?(?:[\s,\d-]*)$", text)
    if code and pycountry.countries.get(alpha_2=code[1]):
        return code[1]
    raise ExtractionError("Cannot identify the consignee country in the address.")


def extract_pdf(data: bytes) -> Shipment:
    if not data.startswith(b"%PDF-"):
        raise ExtractionError("This file is not a PDF.")
    pairs: dict[str, list[str]] = {}
    tables = []
    text = []
    try:
        with pdfplumber.open(BytesIO(data)) as pdf:
            if len(pdf.pages) > 200:
                raise ExtractionError("PDF exceeds the 200-page limit.")
            for page in pdf.pages:
                text.append(page.extract_text(x_tolerance=1) or "")
                for table in page.extract_tables({"text_x_tolerance": 1}):
                    tables.append(table)
                    for row in table:
                        for index, cell in enumerate(row[:-1]):
                            if cell and row[index + 1]:
                                pairs.setdefault(label(cell), []).append(clean(row[index + 1]))
    except ExtractionError:
        raise
    except Exception as exc:
        raise ExtractionError("Cannot read PDF; check that it is valid and not password-protected.") from exc
    if not clean(" ".join(text)):
        raise ExtractionError("Scanned PDF has no readable text. OCR is required before import.")

    def get(*names: str) -> str:
        values = list(dict.fromkeys(v for name in names for v in pairs.get(label(name), []) if v))
        if not values:
            raise ExtractionError(f"Required field not found: {names[0]}")
        if len(values) > 1:
            raise ExtractionError(f"Multiple values for {names[0]}; review this PDF separately.")
        return values[0]

    sb = re.sub(r"\s+", "", get("CSB Number")).replace("\\", "")
    sb_fields = shipping_bill_fields(sb)

    # Invoice and goods are column tables, unlike the label/value tables above.
    def column_values(name: str) -> list[str]:
        found = []
        for table in tables:
            for row_index, row in enumerate(table):
                indexes = [i for i, cell in enumerate(row) if label(cell) == label(name)
                           and (i + 1 == len(row) or not row[i + 1])]
                for index in indexes:
                    for following in table[row_index + 1:]:
                        occupied = [cell for cell in following if cell]
                        if len(occupied) <= 1 or any(":" in cell for cell in occupied):
                            break
                        if index < len(following) and following[index]:
                            value = clean(following[index])
                            if value and label(value) != label(name):
                                found.append(value)
        return list(dict.fromkeys(found))

    def single_column(name: str) -> str:
        values = column_values(name)
        if not values:
            return get(name)
        if len(values) != 1:
            raise ExtractionError(f"Multiple {name} values; review this PDF separately.")
        return values[0]

    descriptions = list(dict.fromkeys(pairs.get(label("Goods Description"), [])))
    if not descriptions:
        descriptions = [get("Goods Description")]
    values = {
        "AWB_NO": get("HAWB Number", "H AWB Number"),
        "RECIPIENT_NAME": get("Name of the Consignee"),
        "RECIPIENT_COUNTRY": country(get("Address of the Consignee")),
        "PIECES": number(get("Number of Packages / Pieces / Bags / ULD"), "pieces", True),
        "WEIGHT_KGS": number(get("Declared Weight(in Kgs)"), "weight"),
        "COMMODITY_DESCRIPTION": "; ".join(descriptions),
        "CLASS": "CSB4" if sb.startswith("CSBIV_") else "CSB5",
        "INVOICE_NUMBER": single_column("Invoice Number"),
        "INVOICE_DATE": date(single_column("Invoice Date")),
        "VALUE_OF_THE_SHIPMENT_IN_INR": number(get("FOB Value (In INR)"), "FOB value"),
        "SB NUMBER": sb,
        **sb_fields,
        "EGM NUMBER": get("EGM Number"),
        "EGM_DATE": date(get("EGM Date")),
    }
    if not re.fullmatch(r"[A-Za-z0-9-]+", values["AWB_NO"]):
        raise ExtractionError("Unrecognized AWB number.")
    return Shipment(values)
