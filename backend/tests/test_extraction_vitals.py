import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.models import CaseContext
from app.services.extraction import extract_with_llm
from app.services.mode_logic import get_missing_and_questions


class TestVitalSignExtraction(unittest.TestCase):
    def _extract(self, text: str):
        with patch.dict("os.environ", {"OPENAI_API_KEY": "", "GEMINI_API_KEY": ""}, clear=False):
            return extract_with_llm(text, openai_api_key="")

    def test_temperature_natural_language_variants(self):
        cases = [
            ("Temperature is 98.4 degrees Fahrenheit", "98.4"),
            ("Temperature was 98.4 F", "98.4"),
            ("Temp: 98.4", "98.4"),
            ("98.4°F", "98.4"),
            ("Temperature is 98.4", "98.4"),
            ("37.2°C", "37.2"),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                summary = self._extract(text)
                self.assertEqual(summary.vitalSigns.temperature.value, expected)
                self.assertTrue(summary.vitalSigns.temperature.filled)

    def test_heart_rate_respiratory_rate_and_spo2_variants(self):
        for text, expected in [
            ("Heart rate is 82", "82 bpm"),
            ("Heart rate was 82 bpm", "82 bpm"),
            ("Pulse is 82", "82 bpm"),
        ]:
            with self.subTest(text=text):
                summary = self._extract(text)
                self.assertEqual(summary.vitalSigns.heartRate.value, expected)
                self.assertTrue(summary.vitalSigns.heartRate.filled)

        rr_summary = self._extract("Respiratory rate is 16")
        self.assertEqual(rr_summary.vitalSigns.respiratoryRate.value, "16/min")
        self.assertTrue(rr_summary.vitalSigns.respiratoryRate.filled)

        spo2_summary = self._extract("Oxygen saturation is 99%")
        self.assertEqual(spo2_summary.vitalSigns.oxygenSaturation.value, "99%")
        self.assertTrue(spo2_summary.vitalSigns.oxygenSaturation.filled)

    def test_multiple_vitals_in_one_transcript_and_followup_questions(self):
        txt = (
            "Heart rate is 82. Temperature is 98.4 degrees Fahrenheit. "
            "Respiratory rate is 16 and oxygen saturation is 99% on room air."
        )
        summary = self._extract(txt)
        self.assertEqual(summary.vitalSigns.heartRate.value, "82 bpm")
        self.assertEqual(summary.vitalSigns.temperature.value, "98.4")
        self.assertEqual(summary.vitalSigns.respiratoryRate.value, "16/min")
        self.assertEqual(summary.vitalSigns.oxygenSaturation.value, "99%")

        with patch.dict("os.environ", {"OPENAI_API_KEY": "", "GEMINI_API_KEY": ""}, clear=False):
            mode_res = get_missing_and_questions(CaseContext.non_emergency, summary, txt, openai_api_key="")
        self.assertNotIn("vitalSigns_temperature", mode_res["missing_fields"])
        self.assertNotIn("vitalSigns_heartRate", mode_res["missing_fields"])
        self.assertNotIn("vitalSigns_respiratoryRate", mode_res["missing_fields"])
        self.assertNotIn("vitalSigns_oxygenSaturation", mode_res["missing_fields"])
        self.assertIn("vitalSigns_bloodPressure", mode_res["missing_fields"])

    def test_avoids_incorrect_extraction_from_ambiguous_or_unrelated_numbers(self):
        # Ambiguous fragment must not become 98.4
        frag = self._extract("98% 4 degrees Fahrenheit")
        self.assertEqual(frag.vitalSigns.temperature.value, "")
        self.assertFalse(frag.vitalSigns.temperature.filled)

        # Unrelated percentage must not become temperature
        pct = self._extract("Oxygen saturation is 99% on room air.")
        self.assertEqual(pct.vitalSigns.temperature.value, "")
        self.assertFalse(pct.vitalSigns.temperature.filled)

        # BP must not be confused with heart rate
        bp_only = self._extract("BP 120/80.")
        self.assertEqual(bp_only.vitalSigns.bloodPressure.value, "120/80")
        self.assertEqual(bp_only.vitalSigns.heartRate.value, "")

        bp_and_hr = self._extract("BP 120/80, heart rate is 82.")
        self.assertEqual(bp_and_hr.vitalSigns.bloodPressure.value, "120/80")
        self.assertEqual(bp_and_hr.vitalSigns.heartRate.value, "82 bpm")

    def test_missing_vitals_remain_empty(self):
        summary = self._extract("Patient complains of mild headache for two days.")
        self.assertEqual(summary.vitalSigns.temperature.value, "")
        self.assertFalse(summary.vitalSigns.temperature.filled)
        self.assertEqual(summary.vitalSigns.heartRate.value, "")
        self.assertEqual(summary.vitalSigns.respiratoryRate.value, "")
        self.assertEqual(summary.vitalSigns.oxygenSaturation.value, "")


if __name__ == "__main__":
    unittest.main()
