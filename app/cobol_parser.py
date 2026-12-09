from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal


@dataclass
class PicField:
    name: str
    pic: str
    offset: int
    size: int
    digits: int = 0
    decimals: int = 0
    alphanumeric: bool = False

    @property
    def normalized_name(self) -> str:
        return normalize_field_name(self.name)

    @property
    def end(self) -> int:
        return self.offset + self.size

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "normalized_name": self.normalized_name,
            "pic": self.pic,
            "offset": self.offset,
            "size": self.size,
            "digits": self.digits,
            "decimals": self.decimals,
            "alphanumeric": self.alphanumeric,
            "end": self.end,
        }


@dataclass
class RecordLayout:
    name: str
    fields: list[PicField] = field(default_factory=list)
    size: int = 0

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "size": self.size,
            "fields": [item.as_dict() for item in self.fields],
        }


_PIC_RE = re.compile(r"PIC\s+(?:IS\s+)?([A-Z0-9()VSPX]+)", re.IGNORECASE)
_LEVEL_RE = re.compile(r"^\s*(\d{1,2})\s+([A-Z0-9-]+)(?:\s+(.*?))?\.?\s*$", re.IGNORECASE)


def normalize_field_name(name: str) -> str:
    cleaned = name.upper()
    for prefix in ("IN-", "OUT-", "WS-"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix):]
            break
    return cleaned.lower().replace("-", "_")


def parse_pic(pic: str) -> tuple[int, int, bool]:
    """Return (display_size, decimal_places, alphanumeric)."""
    value = pic.upper().replace(" ", "")
    if value.startswith("X"):
        total = 0
        for match in re.finditer(r"X(?:\((\d+)\))?", value):
            total += int(match.group(1) or 1)
        return total or len(value), 0, True
    if value.startswith("9") or value.startswith("S9"):
        value = value.lstrip("S")
        integer_digits = 0
        decimals = 0
        for match in re.finditer(r"9(?:\((\d+)\))?", value):
            count = int(match.group(1) or 1)
            if "V" in value[: match.start()]:
                decimals += count
            else:
                integer_digits += count
        if "V" in value:
            after = value.split("V", 1)[1]
            decimals = 0
            for match in re.finditer(r"9(?:\((\d+)\))?", after):
                decimals += int(match.group(1) or 1)
            before = value.split("V", 1)[0].lstrip("S")
            integer_digits = 0
            for match in re.finditer(r"9(?:\((\d+)\))?", before):
                integer_digits += int(match.group(1) or 1)
        else:
            integer_digits = sum(
                int(match.group(1) or 1)
                for match in re.finditer(r"9(?:\((\d+)\))?", value.lstrip("S"))
            )
        return integer_digits + decimals, decimals, False
    return 1, 0, True


def _clean_cobol_line(line: str) -> str:
    if ">>SOURCE" in line.upper():
        return ""
    if line.lstrip().startswith("*>"):
        return ""
    # Fixed-format comments in column 7.
    if len(line) >= 7 and line[6] == "*":
        return ""
    return line.rstrip()


def find_record_layout(cobol: str, record_name: str) -> RecordLayout | None:
    lines = [_clean_cobol_line(line) for line in cobol.splitlines()]
    start = None
    for index, line in enumerate(lines):
        if re.search(rf"\b01\s+{re.escape(record_name)}\b", line, re.IGNORECASE):
            start = index
            break
    if start is None:
        return None
    layout = RecordLayout(name=record_name)
    offset = 0
    for line in lines[start + 1 :]:
        stripped = line.strip()
        if not stripped:
            continue
        level_match = re.match(r"^(\d{1,2})\s+", stripped)
        if level_match and int(level_match.group(1)) <= 1:
            break
        pic_match = _PIC_RE.search(line)
        if not pic_match:
            continue
        field_match = _LEVEL_RE.match(stripped)
        if not field_match:
            continue
        field_name = field_match.group(2).upper()
        pic = pic_match.group(1).upper()
        size, decimals, alpha = parse_pic(pic)
        layout.fields.append(
            PicField(
                name=field_name,
                pic=pic,
                offset=offset,
                size=size,
                digits=0 if alpha else size,
                decimals=decimals,
                alphanumeric=alpha,
            )
        )
        offset += size
    layout.size = offset
    return layout if layout.fields else None


def parse_layouts(cobol: str) -> dict:
    input_layout = find_record_layout(cobol, "IN-RECORD")
    output_layout = find_record_layout(cobol, "OUT-RECORD-GROUP")
    return {
        "input": input_layout.as_dict() if input_layout else None,
        "output": output_layout.as_dict() if output_layout else None,
    }


DEFAULT_INPUT_LAYOUT = {
    "name": "IN-RECORD",
    "size": 80,
    "fields": [
        {"name": "IN-ACCT-ID", "normalized_name": "acct_id", "pic": "X(8)", "offset": 0, "size": 8, "digits": 0, "decimals": 0, "alphanumeric": True, "end": 8},
        {"name": "IN-CUSTOMER", "normalized_name": "customer", "pic": "X(20)", "offset": 8, "size": 20, "digits": 0, "decimals": 0, "alphanumeric": True, "end": 28},
        {"name": "IN-PRINCIPAL", "normalized_name": "principal", "pic": "9(7)V99", "offset": 28, "size": 9, "digits": 9, "decimals": 2, "alphanumeric": False, "end": 37},
        {"name": "IN-RATE", "normalized_name": "rate", "pic": "9(3)V9999", "offset": 37, "size": 7, "digits": 7, "decimals": 4, "alphanumeric": False, "end": 44},
        {"name": "IN-TERM-MONTHS", "normalized_name": "term_months", "pic": "9(3)", "offset": 44, "size": 3, "digits": 3, "decimals": 0, "alphanumeric": False, "end": 47},
        {"name": "IN-START-DATE", "normalized_name": "start_date", "pic": "9(8)", "offset": 47, "size": 8, "digits": 8, "decimals": 0, "alphanumeric": False, "end": 55},
        {"name": "IN-TAX-CODE", "normalized_name": "tax_code", "pic": "9(1)", "offset": 55, "size": 1, "digits": 1, "decimals": 0, "alphanumeric": False, "end": 56},
        {"name": "FILLER", "normalized_name": "filler", "pic": "X(24)", "offset": 56, "size": 24, "digits": 0, "decimals": 0, "alphanumeric": True, "end": 80},
    ],
}

DEFAULT_OUTPUT_LAYOUT = {
    "name": "OUT-RECORD-GROUP",
    "size": 90,
    "fields": [
        {"name": "OUT-ACCT-ID", "normalized_name": "acct_id", "pic": "X(8)", "offset": 0, "size": 8, "digits": 0, "decimals": 0, "alphanumeric": True, "end": 8},
        {"name": "OUT-CUSTOMER", "normalized_name": "customer", "pic": "X(20)", "offset": 8, "size": 20, "digits": 0, "decimals": 0, "alphanumeric": True, "end": 28},
        {"name": "OUT-STATUS", "normalized_name": "status", "pic": "X(2)", "offset": 28, "size": 2, "digits": 0, "decimals": 0, "alphanumeric": True, "end": 30},
        {"name": "OUT-PRINCIPAL", "normalized_name": "principal", "pic": "9(9)V99", "offset": 30, "size": 11, "digits": 11, "decimals": 2, "alphanumeric": False, "end": 41},
        {"name": "OUT-INTEREST", "normalized_name": "interest", "pic": "9(9)V99", "offset": 41, "size": 11, "digits": 11, "decimals": 2, "alphanumeric": False, "end": 52},
        {"name": "OUT-TAX", "normalized_name": "tax", "pic": "9(9)V99", "offset": 52, "size": 11, "digits": 11, "decimals": 2, "alphanumeric": False, "end": 63},
        {"name": "OUT-NET", "normalized_name": "net", "pic": "9(9)V99", "offset": 63, "size": 11, "digits": 11, "decimals": 2, "alphanumeric": False, "end": 74},
        {"name": "OUT-MATURITY", "normalized_name": "maturity", "pic": "9(8)", "offset": 74, "size": 8, "digits": 8, "decimals": 0, "alphanumeric": False, "end": 82},
        {"name": "OUT-RATE", "normalized_name": "rate", "pic": "9(3)V9999", "offset": 82, "size": 7, "digits": 7, "decimals": 4, "alphanumeric": False, "end": 89},
        {"name": "OUT-ERROR-CODE", "normalized_name": "error_code", "pic": "9(1)", "offset": 89, "size": 1, "digits": 1, "decimals": 0, "alphanumeric": False, "end": 90},
    ],
}


def layouts_or_defaults(cobol: str) -> dict:
    layouts = parse_layouts(cobol)
    if not layouts.get("input") or layouts["input"]["size"] < 40:
        layouts["input"] = DEFAULT_INPUT_LAYOUT
    if not layouts.get("output") or layouts["output"]["size"] < 40:
        layouts["output"] = DEFAULT_OUTPUT_LAYOUT
    return layouts


def _display_from_cents(value: Decimal, decimals: int, size: int) -> str:
    scaled = int(value.scaleb(decimals).to_integral_value())
    return f"{scaled:0{size}d}"


def update_field(record: str, field: dict, value) -> str:
    """Write a logical value into a fixed-width PIC slice."""
    width = field["size"]
    if field.get("alphanumeric"):
        text = str(value)[:width].ljust(width)
    elif field["normalized_name"] in {"start_date", "maturity"}:
        text = str(value)[:width].rjust(width, "0")
    else:
        decimal_value = Decimal(str(value))
        text = _display_from_cents(decimal_value, int(field.get("decimals", 0)), width)
        if len(text) > width:
            text = text[-width:]
    record = record.ljust(field["offset"] + width)
    return record[: field["offset"]] + text + record[field["offset"] + width :]


def render_numeric(value, field: dict) -> str:
    """Human display of a fixed-width numeric field (inserts the decimal point)."""
    raw = str(value).strip()
    if field.get("alphanumeric"):
        return raw.rstrip()
    if raw == "":
        return ""
    decimals = int(field.get("decimals", 0))
    digits = raw.rjust(field["size"], "0")
    if field["normalized_name"] in {"start_date", "maturity"}:
        if len(digits) == 8 and digits.isdigit():
            return f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]}"
        return digits
    if decimals <= 0:
        return digits
    return f"{digits[:-decimals]}.{digits[-decimals:]}"


def parse_output_record(line: str, layout: dict) -> dict:
    value = line.rstrip("\r\n").ljust(layout["size"])
    return {
        field["normalized_name"]: value[field["offset"] : field["end"]]
        for field in layout["fields"]
    }
