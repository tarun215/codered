"""Baseline translation produced by a generic 'translate this COBOL' prompt.

This file intentionally represents the risky baseline: it uses binary floats,
Python's banker's rounding, and assumes every month is 30 days. It exists so
the evaluation log can compare a plausible-looking translation with the
actually verified one.
"""

from datetime import datetime, timedelta

INPUT_WIDTH = 80
OUTPUT_WIDTH = 90


def parse_record(raw):
    raw = raw.rstrip("\r\n").ljust(INPUT_WIDTH)
    return {
        "acct_id": raw[0:8],
        "customer": raw[8:28],
        "principal": int(raw[28:37] or "0") / 100.0,
        "rate": int(raw[37:44] or "0") / 10000.0,
        "term_months": int(raw[44:47] or "0"),
        "start_date": raw[47:55],
        "tax_code": int(raw[55:56] or "0"),
    }


def calculate_interest(record):
    return round(record["principal"] * record["rate"] * record["term_months"] / 1200, 2)


def calculate_tax(record, interest):
    rates = {0: 0.0, 1: 5.0, 2: 18.5, 3: 30.0}
    rate = rates.get(record["tax_code"])
    if rate is None:
        return 0.0, 0.0, 4
    tax = round(interest * rate / 100, 2)
    net = round(record["principal"] + interest - tax, 2)
    return tax, net, 0


def calculate_maturity_date(record):
    try:
        start = datetime.strptime(record["start_date"], "%Y%m%d")
    except ValueError:
        return "00000000"
    # Generic prompt approximation: treat every month as 30 days.
    maturity = start + timedelta(days=30 * record["term_months"])
    return maturity.strftime("%Y%m%d")


def _money(value):
    cents = int(round(value * 100))
    return f"{cents % 100000000000:011d}"


def build_output_record(record, interest, tax, net, maturity, error_code):
    valid = error_code == 0
    status = "OK" if valid else "ER"
    return "".join([
        record["acct_id"][:8].ljust(8),
        record["customer"][:20].ljust(20),
        status,
        _money(record["principal"]),
        _money(interest),
        _money(tax if valid else 0.0),
        _money(net if valid else 0.0),
        maturity if valid else "00000000",
        f"{int(round(record['rate'] * 10000)) % 10000000:07d}",
        str(error_code),
    ])[:OUTPUT_WIDTH].ljust(OUTPUT_WIDTH)


def process_record(raw):
    record = parse_record(raw)
    error_code = 0
    if not record["acct_id"].strip():
        error_code = 1
    elif record["term_months"] < 1 or record["term_months"] > 360:
        error_code = 3
    elif record["rate"] > 500:
        error_code = 3
    else:
        try:
            datetime.strptime(record["start_date"], "%Y%m%d")
        except ValueError:
            error_code = 2

    interest = calculate_interest(record) if error_code == 0 else 0.0
    tax = net = 0.0
    maturity = "00000000"
    if error_code == 0:
        tax, net, tax_error = calculate_tax(record, interest)
        if tax_error:
            error_code = tax_error
        else:
            maturity = calculate_maturity_date(record)
    return build_output_record(record, interest, tax, net, maturity, error_code)


def process_text(text):
    return [process_record(line) for line in text.splitlines()]
