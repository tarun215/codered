"""Verified translation of INTEREST-TAX.

Synthetic sample code, MIT licensed. All monetary arithmetic uses Decimal.
COBOL source line tags are attached to every translated function.
"""

from decimal import Decimal, ROUND_HALF_UP

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
INPUT_WIDTH = 80
OUTPUT_WIDTH = 90


def _implied(value: str, places: int) -> Decimal:
    """Read a COBOL unsigned numeric display field with implied decimals."""
    digits = value.strip()
    if not digits:
        return ZERO
    # COBOL treats fixed-width numeric fields as digits. The caller only
    # passes validated widths; keep this strict so silent corruption is loud.
    if not digits.isdigit():
        raise ValueError(f"non-numeric fixed-width field: {value!r}")
    return Decimal(digits).scaleb(-places)


def _days_in_month(year: int, month: int) -> int:
    if month in (1, 3, 5, 7, 8, 10, 12):
        return 31
    if month in (4, 6, 9, 11):
        return 30
    leap = year % 400 == 0 or (year % 4 == 0 and year % 100 != 0)
    return 29 if leap else 28


def parse_record(raw: str) -> dict:
    """COBOL lines 38-46: parse the 80-byte IN-RECORD by position."""
    record = raw.rstrip("\r\n")
    if len(record) < INPUT_WIDTH:
        record = record.ljust(INPUT_WIDTH)
    return {
        "acct_id": record[0:8],
        "customer": record[8:28],
        "principal": _implied(record[28:37], 2),
        "rate": _implied(record[37:44], 4),
        "term_months": int(record[44:47] or "0"),
        "start_date": record[47:55],
        "tax_code": int(record[55:56] or "0"),
        "raw": record,
    }


def validate_record(record: dict) -> int:
    """COBOL lines 109-187: validate account, limits and calendar date.

    Returns the legacy error code: 0 valid, 1 account, 2 date, 3 term/rate,
    4 tax code. Date parsing lives in calculate_maturity_date so the same
    calendar check is used for both validation and maturity.
    """
    if record["acct_id"].strip() == "":
        return 1
    if record["term_months"] < 1 or record["term_months"] > 360:
        return 3
    if record["rate"] > Decimal("500"):
        return 3
    year, month, day = _date_parts(record["start_date"])
    if not _valid_date(year, month, day):
        return 2
    return 0


def _date_parts(value: str) -> tuple[int, int, int]:
    digits = "".join(ch for ch in value if ch.isdigit())
    if len(digits) != 8:
        return 0, 0, 0
    return int(digits[0:4]), int(digits[4:6]), int(digits[6:8])


def _valid_date(year: int, month: int, day: int) -> bool:
    if month < 1 or month > 12 or day < 1:
        return False
    return day <= _days_in_month(year, month)


def calculate_interest(record: dict) -> Decimal:
    """COBOL lines 189-193: fixed-point interest, half-up to cents."""
    raw_interest = record["principal"] * record["rate"] * record["term_months"] / Decimal("1200")
    return raw_interest.quantize(CENT, rounding=ROUND_HALF_UP)


def calculate_tax(record: dict, interest: Decimal) -> tuple[Decimal, Decimal, int]:
    """COBOL lines 195-209: withholding tax and net payout.

    Returns (tax, net, error_code). Legacy COBOL computes interest before it
    discovers an unknown tax code, so the caller must keep that interest in
    the error output even though tax and net are zeroed.
    """
    tax_rates = {
        0: Decimal("0"),
        1: Decimal("5"),
        2: Decimal("18.50"),
        3: Decimal("30"),
    }
    if record["tax_code"] not in tax_rates:
        return ZERO, ZERO, 4
    tax = (interest * tax_rates[record["tax_code"]] / Decimal("100")).quantize(
        CENT, rounding=ROUND_HALF_UP
    )
    net = record["principal"] + interest - tax
    return tax, net, 0


def calculate_maturity_date(record: dict) -> str:
    """COBOL lines 211-239: add months and clamp to destination month end."""
    year, month, day = _date_parts(record["start_date"])
    if not _valid_date(year, month, day):
        return "00000000"
    total_months = year * 12 + (month - 1) + record["term_months"]
    new_year, month_zero = divmod(total_months, 12)
    new_month = month_zero + 1
    new_day = min(day, _days_in_month(new_year, new_month))
    return f"{new_year:04d}{new_month:02d}{new_day:02d}"


def calculate_late_penalty(principal: Decimal) -> Decimal:
    """COBOL lines 241-245: inactive 2% late-settlement paragraph.

    The batch path never calls this function, so the verifier must show it
    as UNTESTED rather than silently claiming it is verified.
    """
    return (principal * Decimal("2") / Decimal("100")).quantize(
        CENT, rounding=ROUND_HALF_UP
    )


def _money11(value: Decimal) -> str:
    cents = int(value.quantize(CENT, rounding=ROUND_HALF_UP) * 100)
    # PIC 9(9)V99 carries 11 displayed digits.
    return f"{cents % 100000000000:011d}"


def _rate7(value: Decimal) -> str:
    units = int((value * Decimal("10000")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return f"{units % 10000000:07d}"


def build_output_record(record: dict, interest: Decimal, tax: Decimal, net: Decimal, maturity: str, error_code: int) -> str:
    """COBOL lines 145-158: status plus fixed-width output rendering."""
    valid = error_code == 0
    status = "OK" if valid else "ER"
    # COBOL line 153 re-moves WS-INTEREST after the error branch zeroed
    # OUT-INTEREST, so computed interest survives an invalid tax code.
    shown_interest = interest
    shown_tax = tax if valid else ZERO
    shown_net = net if valid else ZERO
    shown_maturity = maturity if valid else "00000000"
    fields = [
        record["acct_id"][:8].ljust(8),
        record["customer"][:20].ljust(20),
        status,
        _money11(record["principal"]),
        _money11(shown_interest),
        _money11(shown_tax),
        _money11(shown_net),
        shown_maturity,
        _rate7(record["rate"]),
        str(error_code),
    ]
    return "".join(fields)[:OUTPUT_WIDTH].ljust(OUTPUT_WIDTH)


def process_record(raw: str) -> str:
    """COBOL lines 110-158: end-to-end processing of one fixed-width row."""
    record = parse_record(raw)
    error_code = validate_record(record)
    interest = ZERO
    tax = ZERO
    net = ZERO
    maturity = "00000000"
    if error_code == 0:
        interest = calculate_interest(record)
        tax, net, tax_error = calculate_tax(record, interest)
        if tax_error:
            error_code = tax_error
        else:
            maturity = calculate_maturity_date(record)
    return build_output_record(record, interest, tax, net, maturity, error_code)


def process_text(text: str) -> list[str]:
    return [process_record(line) for line in text.splitlines()]
