from __future__ import annotations

from decimal import Decimal

from .cobol_parser import layouts_or_defaults, update_field


def _field_map(layout: dict) -> dict:
    return {field["normalized_name"]: field for field in layout["fields"]}


def _build_record(base: str, layout: dict, values: dict) -> str:
    record = base.rstrip("\r\n").ljust(layout["size"])[: layout["size"]]
    fields = _field_map(layout)
    for name, value in values.items():
        if name in fields:
            record = update_field(record, fields[name], value)
    if len(record) < layout["size"]:
        record = record.ljust(layout["size"])
    elif len(record) > layout["size"]:
        record = record[: layout["size"]]
    return record


def _sample_cases(input_text: str, layout: dict) -> list[dict]:
    records = input_text.splitlines()
    cases = []
    for index, record in enumerate(records, start=1):
        padded = record.ljust(layout["size"])[: layout["size"]]
        acct = padded[0:8].strip() or "(blank)"
        cases.append(
            {
                "id": f"sample-{index:02d}",
                "label": f"Sample {index:02d} · {acct}",
                "input_id": acct,
                "source": "sample",
                "category": "seed",
                "record": padded,
                "rationale": "Uploaded sample record. Seeds baseline behavior and error paths.",
                "derived_from": [],
            }
        )
    return cases


def generate_edge_cases(cobol: str, input_text: str) -> dict:
    """Derive additional records from PIC widths and the COBOL rules.

    These are deterministic and auditable: each edge case records the PIC
    clause and boundary it came from. Gemini is not trusted to invent the
    test oracle.
    """
    layouts = layouts_or_defaults(cobol)
    input_layout = layouts["input"]
    fields = _field_map(input_layout)
    sample_records = input_text.splitlines()
    if sample_records:
        base = sample_records[0].rstrip("\r\n").ljust(input_layout["size"])[: input_layout["size"]]
    else:
        base = " " * input_layout["size"]

    principal_field = fields.get("principal", {})
    rate_field = fields.get("rate", {})
    term_field = fields.get("term_months", {})
    date_field = fields.get("start_date", {})
    tax_field = fields.get("tax_code", {})
    acct_field = fields.get("acct_id", {})
    name_field = fields.get("customer", {})

    def pic_ref(field: dict) -> str:
        if not field:
            return "input layout"
        return f"{field['name']} PIC {field['pic']} (bytes {field['offset'] + 1}-{field['end']})"

    specifications = [
        {
            "id": "edge-half-cent-interest",
            "label": "Half-cent interest tie",
            "category": "rounding",
            "values": {"acct_id": "EDGE0001", "customer": "HALF CENT INTEREST", "principal": "100.00", "rate": "0.0600", "term_months": "1", "start_date": "20240115", "tax_code": "0"},
            "rationale": "100.00 × 0.06% × 1/12 = 0.005 exactly. COBOL ROUNDED goes half-up to 0.01; Python banker's rounding would produce 0.00.",
            "derived_from": [pic_ref(principal_field), pic_ref(rate_field), "R3 rounding rule"],
        },
        {
            "id": "edge-half-cent-tax",
            "label": "Half-cent tax tie",
            "category": "rounding",
            "values": {"acct_id": "EDGE0002", "customer": "HALF CENT TAX", "principal": "2000.00", "rate": "0.3000", "term_months": "1", "start_date": "20240115", "tax_code": "1"},
            "rationale": "Interest is exactly 0.50 and 5% withholding is 0.025. Half-up yields 0.03; half-even yields 0.02.",
            "derived_from": [pic_ref(principal_field), pic_ref(rate_field), pic_ref(tax_field), "R4 rounding rule"],
        },
        {
            "id": "edge-leap-valid",
            "label": "Leap day maturity",
            "category": "date",
            "values": {"acct_id": "EDGE0003", "customer": "LEAP DAY VALID", "principal": "5000.00", "rate": "4.0000", "term_months": "12", "start_date": "20240229", "tax_code": "2"},
            "rationale": "29 Feb 2024 is valid and adding 12 months must clamp to 28 Feb 2025.",
            "derived_from": [pic_ref(date_field), "R2 leap-year rule", "R5 month clamp"],
        },
        {
            "id": "edge-leap-invalid",
            "label": "Invalid leap day",
            "category": "date",
            "values": {"acct_id": "EDGE0004", "customer": "INVALID LEAP DAY", "principal": "5000.00", "rate": "4.0000", "term_months": "12", "start_date": "20230229", "tax_code": "1"},
            "rationale": "2023 is not a leap year. The legacy program must emit ER with error code 2.",
            "derived_from": [pic_ref(date_field), "R2 leap-year rule"],
        },
        {
            "id": "edge-jan-clamp",
            "label": "January month-end clamp",
            "category": "date",
            "values": {"acct_id": "EDGE0005", "customer": "JAN MONTH END", "principal": "8800.00", "rate": "2.7500", "term_months": "1", "start_date": "20240131", "tax_code": "1"},
            "rationale": "31 Jan + 1 month has no 31 Feb, so maturity must clamp to 29 Feb 2024.",
            "derived_from": [pic_ref(date_field), "R5 destination month end"],
        },
        {
            "id": "edge-aug-clamp",
            "label": "August to September clamp",
            "category": "date",
            "values": {"acct_id": "EDGE0006", "customer": "AUG MONTH END", "principal": "12000.00", "rate": "3.0000", "term_months": "1", "start_date": "20240831", "tax_code": "3"},
            "rationale": "31 Aug + 1 month must clamp to 30 Sep, a 30-day destination month.",
            "derived_from": [pic_ref(date_field), "R5 destination month end"],
        },
        {
            "id": "edge-year-clamp",
            "label": "Year-end + 2 months",
            "category": "date",
            "values": {"acct_id": "EDGE0007", "customer": "YEAR END CLAMP", "principal": "15000.00", "rate": "1.9900", "term_months": "2", "start_date": "20231231", "tax_code": "2"},
            "rationale": "31 Dec + 2 months must land on 29 Feb 2024, not 2 Mar or 31 Feb.",
            "derived_from": [pic_ref(date_field), "R2 leap-year rule", "R5 month clamp"],
        },
        {
            "id": "edge-zero-principal",
            "label": "Zero principal",
            "category": "boundary",
            "values": {"acct_id": "EDGE0008", "customer": "ZERO PRINCIPAL", "principal": "0.00", "rate": "5.0000", "term_months": "12", "start_date": "20240101", "tax_code": "0"},
            "rationale": "Zero is the lower bound of PIC 9(7)V99. It must still produce a valid OK row with zero money.",
            "derived_from": [pic_ref(principal_field)],
        },
        {
            "id": "edge-max-principal",
            "label": "Maximum principal & term",
            "category": "boundary",
            "values": {"acct_id": "EDGE0009", "customer": "MAX PRINCIPAL", "principal": "9999999.99", "rate": "50.0000", "term_months": "360", "start_date": "20241231", "tax_code": "2"},
            "rationale": "Upper bounds of PIC 9(7)V99 and business term 360 exercise output width near 9(9)V99 capacity.",
            "derived_from": [pic_ref(principal_field), pic_ref(term_field), "R1 term limit", "R3"],
        },
        {
            "id": "edge-min-rate",
            "label": "Minimum non-zero rate",
            "category": "boundary",
            "values": {"acct_id": "EDGE0010", "customer": "MIN RATE", "principal": "9999999.99", "rate": "0.0001", "term_months": "1", "start_date": "20240101", "tax_code": "0"},
            "rationale": "Smallest positive rate representable by PIC 9(3)V9999 rounds to zero cents.",
            "derived_from": [pic_ref(rate_field), "R3"],
        },
        {
            "id": "edge-max-rate",
            "label": "Maximum allowed rate",
            "category": "boundary",
            "values": {"acct_id": "EDGE0011", "customer": "MAX RATE", "principal": "1.00", "rate": "500.0000", "term_months": "1", "start_date": "20240101", "tax_code": "1"},
            "rationale": "Rate exactly 500 is accepted by R1; 500.0001 is rejected. This pins the inclusive boundary.",
            "derived_from": [pic_ref(rate_field), "R1 rate limit"],
        },
        {
            "id": "edge-term-zero",
            "label": "Zero term rejected",
            "category": "error",
            "values": {"acct_id": "EDGE0012", "customer": "ZERO TERM", "principal": "1000.00", "rate": "5.0000", "term_months": "0", "start_date": "20240101", "tax_code": "1"},
            "rationale": "R1 accepts only 1..360 months. Zero must produce ER / error code 3.",
            "derived_from": [pic_ref(term_field), "R1 term limit"],
        },
        {
            "id": "edge-rate-over",
            "label": "Rate just over limit",
            "category": "error",
            "values": {"acct_id": "EDGE0013", "customer": "RATE OVER LIMIT", "principal": "1000.00", "rate": "500.0001", "term_months": "12", "start_date": "20240101", "tax_code": "1"},
            "rationale": "A single unit in the fourth decimal must trip the >500 rejection.",
            "derived_from": [pic_ref(rate_field), "R1 rate limit"],
        },
        {
            "id": "edge-invalid-date",
            "label": "Month 13 rejected",
            "category": "error",
            "values": {"acct_id": "EDGE0014", "customer": "INVALID MONTH", "principal": "1000.00", "rate": "5.0000", "term_months": "12", "start_date": "20241301", "tax_code": "1"},
            "rationale": "The PIC 9(8) field contains only digits, so month 13 must be caught semantically as error code 2.",
            "derived_from": [pic_ref(date_field), "R2 month range"],
        },
        {
            "id": "edge-invalid-tax",
            "label": "Unknown tax code",
            "category": "error",
            "values": {"acct_id": "EDGE0015", "customer": "UNKNOWN TAX CODE", "principal": "1000.00", "rate": "5.0000", "term_months": "12", "start_date": "20240101", "tax_code": "9"},
            "rationale": "Code 9 is outside the 0..3 schedule. Legacy computes interest first, zeroes tax/net, and preserves the computed interest in the ER row.",
            "derived_from": [pic_ref(tax_field), "R4 tax schedule"],
        },
        {
            "id": "edge-term-max",
            "label": "Maximum 360-month term",
            "category": "boundary",
            "values": {"acct_id": "EDGE0016", "customer": "MAX TERM", "principal": "25000.00", "rate": "8.0000", "term_months": "360", "start_date": "20240131", "tax_code": "2"},
            "rationale": "Thirty-year maturity crosses ten Februarys and must retain the month-end clamp.",
            "derived_from": [pic_ref(term_field), "R5"],
        },
        {
            "id": "edge-april-clamp",
            "label": "30-day destination clamp",
            "category": "date",
            "values": {"acct_id": "EDGE0017", "customer": "APRIL CLAMP", "principal": "3000.00", "rate": "6.5000", "term_months": "1", "start_date": "20240331", "tax_code": "3"},
            "rationale": "31 Mar + 1 month must clamp to 30 Apr.",
            "derived_from": [pic_ref(date_field), "R5 destination month end"],
        },
        {
            "id": "edge-tiny-interest",
            "label": "Sub-cent interest",
            "category": "rounding",
            "values": {"acct_id": "EDGE0018", "customer": "TINY INTEREST", "principal": "1.00", "rate": "0.0100", "term_months": "1", "start_date": "20240101", "tax_code": "0"},
            "rationale": "0.0000083 interest must round down to 0.00, verifying nearby tie behavior.",
            "derived_from": [pic_ref(principal_field), pic_ref(rate_field), "R3"],
        },
    ]

    sample_cases = _sample_cases(input_text, input_layout)
    edge_cases = []
    for spec in specifications:
        record = _build_record(base, input_layout, spec["values"])
        edge_cases.append(
            {
                "id": spec["id"],
                "label": spec["label"],
                "input_id": spec["values"].get("acct_id", ""),
                "source": "edge",
                "category": spec["category"],
                "record": record,
                "rationale": spec["rationale"],
                "derived_from": spec["derived_from"],
            }
        )

    return {
        "layouts": layouts,
        "sample_cases": sample_cases,
        "edge_cases": edge_cases,
        "all_cases": sample_cases + edge_cases,
        "edge_count": len(edge_cases),
        "summary": {
            "rounding": sum(1 for item in edge_cases if item["category"] == "rounding"),
            "date": sum(1 for item in edge_cases if item["category"] == "date"),
            "boundary": sum(1 for item in edge_cases if item["category"] == "boundary"),
            "error": sum(1 for item in edge_cases if item["category"] == "error"),
        },
    }
