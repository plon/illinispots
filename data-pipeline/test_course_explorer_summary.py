import json
import unittest
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import audit_building_metadata as audit
from filter_buildings import BuildingDataFilter
from one_shot_scraper import scrape_sections, write_scrape_summary


class CourseExplorerSummaryTest(unittest.TestCase):
    def test_filter_and_audit_report_excluded_buildings_from_their_own_inputs(self):
        with TemporaryDirectory() as directory, patch.dict("os.environ", {"PIPELINE_SUMMARY_DIR": directory}):
            root = Path(directory)
            five_rooms = {str(number): [{}] for number in range(101, 106)}
            building = {
                "rooms": five_rooms,
                "total_sections": 5,
                "coordinates": {"latitude": 40, "longitude": -88},
                "hours": {day: {} for day in audit.REQUIRED_HOURS_KEYS},
            }
            data = {
                "last_updated": "2026-11-29",
                "buildings": {
                    "Chemistry Annex": building,
                    "Small | Hall": {"rooms": {"101": [{}]}, "total_sections": 1},
                    "No Sunday Hours": {**building, "hours": {day: {} for day in audit.REQUIRED_HOURS_KEYS - {"sunday"}}},
                    "Open Hall": building,
                },
            }
            filtered = BuildingDataFilter().filter_buildings(data)
            self.assertEqual(set(filtered["buildings"]), {"No Sunday Hours", "Open Hall"})
            enriched = root / "enriched.json"
            canonical = root / "canonical.json"
            enriched.write_text(json.dumps(filtered))
            with patch.multiple(audit, ENRICHED_FILE=enriched, CANONICAL_FILE=canonical):
                audit.main()

            self.assertEqual(set(json.loads(canonical.read_text())["buildings"]), {"Open Hall"})
            filter_report = (root / "course-filter.md").read_text()
            audit_report = (root / "course-audit.md").read_text()
            self.assertIn("| Chemistry Annex | On the building exclusion list | 5 | 5 |", filter_report)
            self.assertIn("| Small &#124; Hall | Below the 5-room minimum (found 1) | 1 | 1 |", filter_report)
            self.assertIn("| No Sunday Hours | missing hours for: sunday | 5 | 5 |", audit_report)
            self.assertIn("| No Sunday Hours | 101, 102, 103, 104, 105 |", audit_report)

    def test_scrape_summary_counts_skips_and_keeps_parse_failure_locations(self):
        rows = []
        for time, location in (
            ("ARRANGED", "101 Test Hall"),
            ("9:00 AM - 9:50 AM", "Location pending"),
            ("bad time", "102 Test Hall"),
            ("10:00 AM - 10:50 AM", "103 Test Hall"),
        ):
            rows.append(
                "<tr>" + "<td></td>" * 6
                + f"<td>{time}</td><td>MWF</td><td>{location}</td><td></td>"
                + "<td><dl><dt>Date Range</dt><dd>08/24/2026 - 12/09/2026</dd></dl></td></tr>"
            )
        html = '<table id="schedule-course-table"><tbody>' + "".join(rows) + "</tbody></table>"
        skips = Counter()
        sections = scrape_sections(html, course="CHEM 101", skipped=skips)
        self.assertEqual([section.location.room for section in sections], ["103"])
        with TemporaryDirectory() as directory, patch.dict("os.environ", {"PIPELINE_SUMMARY_DIR": directory}):
            write_scrape_summary(skips)
            summary = (Path(directory) / "course-scrape.md").read_text()
        self.assertIn("| Arranged meeting | 1 |", summary)
        self.assertIn("| Location pending | 1 |", summary)
        self.assertIn("| CHEM 101 | 102 Test Hall | Invalid meeting time | 1 |", summary)
