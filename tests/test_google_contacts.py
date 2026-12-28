"""Unit tests for Google CSV/vCard import, local contacts DB, and call log."""

from pathlib import Path

from jiocalls.call_log import LocalDatabase, format_phone_for_dial, normalize_phone
from jiocalls.google_contacts import import_contacts_file, parse_google_csv, parse_vcard


def test_normalize_and_format_phone():
    assert normalize_phone("+91 98765-43210") == "9876543210"
    assert normalize_phone("09876543210") == "9876543210"
    assert format_phone_for_dial("9876543210", "+91") == "+919876543210"
    assert format_phone_for_dial("+91 98765 43210", "+91") == "+919876543210"
    assert format_phone_for_dial("04422334455", "+91") == "04422334455"


def test_parse_google_csv():
    csv_text = (
        "\ufeffName,First Name,Last Name,E-mail 1 - Value,Phone 1 - Value,Phone 2 - Value\n"
        "Mom,Mom,,mom@example.com,+91 98765 43210 ::: 04422334455,\n"
        ",Asha,Rao,asha@example.com,,9123456789\n"
    )
    items = parse_google_csv(csv_text)
    assert len(items) == 3
    assert items[0][0] == "Mom"
    assert items[0][2] == "mom@example.com"
    assert items[2][0] == "Asha Rao"


def test_parse_vcard():
    vcf = (
        "BEGIN:VCARD\r\n"
        "VERSION:3.0\r\n"
        "FN:Dr. Kumar\r\n"
        "TEL;TYPE=CELL:+919988776655\r\n"
        "EMAIL:kumar@example.com\r\n"
        "END:VCARD\r\n"
    )
    items = parse_vcard(vcf)
    assert items == [("Dr. Kumar", "+919988776655", "kumar@example.com", "vcard")]


def test_db_import_lookup_and_call_log(tmp_path: Path):
    db = LocalDatabase(tmp_path / "test.db")
    csv_file = tmp_path / "contacts.csv"
    csv_file.write_text("Name,Phone 1 - Value\nDad,+91 90000 11111\n", encoding="utf-8")

    count = import_contacts_file(csv_file, db)
    assert count == 1
    assert db.lookup_name("09000011111") == "Dad"
    assert db.lookup_name("+919000011111") == "Dad"

    db.add_call("incoming", "+919000011111", duration_sec=42, started_at=1000.0)
    db.add_call("missed", "9999900000", started_at=2000.0)
    calls = db.list_calls()
    assert len(calls) == 2
    assert calls[0].direction == "missed"
    assert calls[1].display_name == "Dad"
    assert calls[1].duration_sec == 42
    db.close()
