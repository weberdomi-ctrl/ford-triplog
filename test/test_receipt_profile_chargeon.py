"""chargeON receipt profile, based on real RapidOCR output (anonymized)."""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "ford_triplog"
SPEC = importlib.util.spec_from_file_location(
    "receipt_parser_chargeon_test", COMPONENT / "receipt_parser.py"
)
PARSER = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = PARSER
SPEC.loader.exec_module(PARSER)

# One OCR box per line, spelling and spacing as recognized.
RECEIPT = """chargeON
Quittung
Kundendetails
0000000000000000000000aa
Erika Muster
Musterweg 1
8640 Rapperswil
CH
Ausgabedatum
26.12.2026-08:57
Start
26.12.2026- 08:42
Ende
26.12.2026-08:57
Preis
Verbrauchspreis
CHF 6.77
Zeitgebühr
CHF 0.00
Inaktivitätsgebühr
CHF 0.00
Freischaltpreis
CHF 0.98
Total
CHF 7.75
InkI. MwSt. (8.1%)
CHF 0.58
Zahlungsmittel
Visa - 0000
Details
Anzahl (kWh)
12.053kWh
Dauer
0:14:49
Tarif
Startgebühr
CHF 0.98
Preis / Minute
CHF 0.37
nach
90 min
Preis / kWh
CHF 0.56
Evse-ID
CH*AMG*E*0000P03B
Transaktionsnummer
1234567
Adresse des Rechnungsstellers
autoSense AG
Badenerstrasse 141
8004 Zürich
Switzerland
VAT: CHE-252.080.680
Adresse
Bahnhofplatz 1
Rapperswil
CHE
8640
"""
EXPECTED = {
    "merchant": "chargeON",
    "station": "Bahnhofplatz 1, Rapperswil",
    "receipt_datetime": "2026-12-26T08:57:00",
    "charging_start": "2026-12-26T08:42:00",
    "charging_end": "2026-12-26T08:57:00",
    "duration_seconds": 889,
    "energy_kwh": 12.053,
    "price_per_kwh": 0.56,
    "energy_cost": 6.77,
    "session_fee": 0.98,
    "time_fee": 0.0,
    "blocking_fee": 0.0,
    "vat": 0.58,
    "total": 7.75,
    "currency": "CHF",
    "evse_id": "CH*AMG*E*0000P03B",
    "session_id": "1234567",
}


class ChargeOnReceiptTests(unittest.TestCase):
    def setUp(self):
        self.engine = PARSER.ReceiptParserEngine(COMPONENT / "receipt_parser_profiles")
        self.engine.load()

    def check(self, text):
        result = self.engine.parse(text)
        self.assertEqual(result.profile_id, "chargeon_ch_receipt_v1")
        self.assertEqual(result.missing_fields, [])
        for name, value in EXPECTED.items():
            self.assertEqual(result.fields.get(name), value, name)

    def test_real_ocr_text(self):
        self.check(RECEIPT)

    def test_label_and_amount_on_one_line(self):
        self.check(RECEIPT.replace("\nCHF", " CHF").replace("-08:", " – 08:")
                   .replace("InkI.", "Inkl."))

    def test_blocking_fee_and_time_fee_are_kept_apart(self):
        text = RECEIPT.replace("Inaktivitätsgebühr\nCHF 0.00", "Inaktivitätsgebühr\nCHF 3.70")
        fields = self.engine.parse(text.replace("CHF 7.75", "CHF 11.45")).fields
        self.assertEqual((fields["time_fee"], fields["blocking_fee"], fields["total"]),
                         (0.0, 3.7, 11.45))

    def test_other_receipts_do_not_match(self):
        self.assertNotEqual(
            self.engine.parse("Quittung\nRestaurant Muster\nTotal\nCHF 42.00").profile_id,
            "chargeon_ch_receipt_v1",
        )


if __name__ == "__main__":
    unittest.main()
