import json
import unittest
from collections import Counter
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import audit_building_metadata as audit
import one_shot_scraper as scraper
from filter_buildings import BuildingDataFilter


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
        sections = scraper.scrape_sections(html, course="CHEM 101", skipped=skips)
        self.assertEqual([section.location.room for section in sections], ["103"])
        with TemporaryDirectory() as directory, patch.dict("os.environ", {"PIPELINE_SUMMARY_DIR": directory}):
            scraper.write_scrape_summary(skips)
            summary = (Path(directory) / "course-scrape.md").read_text()
        self.assertIn("| Arranged meeting | 1 |", summary)
        self.assertIn("| Location pending | 1 |", summary)
        self.assertIn("| CHEM 101 | 102 Test Hall | Invalid meeting time | 1 |", summary)

    def test_resumed_scrape_preserves_current_skip_counts_on_fail_fast(self):
        response = Mock(text="fixture")

        def parse_first_course(html, *, course, skipped):
            skipped[("Invalid meeting time", course, "102 Test Hall")] += 1
            return []

        with (
            TemporaryDirectory() as directory,
            patch.dict("os.environ", {"PIPELINE_SUMMARY_DIR": directory}),
            patch.object(scraper, "resolve_active_schedule", return_value=(2026, "fall")),
            patch.object(scraper, "load_progress", return_value={
                "completed_subjects": {"MATH": {"courses": []}},
            }),
            patch.object(scraper, "scrape_subjects", return_value=[
                scraper.Subject("MATH", "Math"), scraper.Subject("CHEM", "Chemistry"),
            ]),
            patch.object(scraper, "scrape_courses", return_value=[
                scraper.Course("CHEM 101", "First course"),
                scraper.Course("CHEM 102", "Second course"),
            ]),
            patch.object(scraper, "scrape_sections", side_effect=parse_first_course),
            patch.object(scraper.requests, "get", side_effect=[
                response, response, response, RuntimeError("course fetch failed"),
            ]),
        ):
            with self.assertRaisesRegex(RuntimeError, "course fetch failed"):
                scraper.scrape_all_data(skip_errors=False, proxy_retries=1)
            summary = (Path(directory) / "course-scrape.md").read_text()

        self.assertIn("Counts cover only subjects scraped in this invocation.", summary)
        self.assertIn("| CHEM 101 | 102 Test Hall | Invalid meeting time | 1 |", summary)

    def test_resolve_active_schedule_uses_end_year_for_winter(self):
        for current, expected in (
            (date(2026, 12, 5), (2026, "fall")),
            (date(2026, 12, 13), (2027, "winter")),
            (date(2026, 12, 26), (2027, "winter")),
            (date(2027, 1, 5), (2027, "winter")),
            (date(2027, 1, 17), (2027, "spring")),
        ):
            with self.subTest(current=current):
                self.assertEqual(
                    scraper.resolve_active_schedule(current_date=current),
                    expected,
                )

    def test_empty_winter_scrape_skips_load_when_all_rows_are_non_in_person(self):
        response = Mock(text="fixture")

        def parse_arranged(html, *, course, skipped):
            skipped[("Arranged meeting", "", "")] += 1
            return []

        with TemporaryDirectory() as directory:
            root = Path(directory)
            github_output = root / "github_output"
            with (
                patch.dict(
                    "os.environ",
                    {
                        "PIPELINE_SUMMARY_DIR": directory,
                        "GITHUB_OUTPUT": str(github_output),
                    },
                ),
                patch.object(scraper, "resolve_active_schedule", return_value=(2027, "winter")),
                patch.object(scraper, "clear_progress") as clear_progress,
                patch.object(scraper, "save_progress"),
                patch.object(scraper, "save_subject_data") as save_subject_data,
                patch.object(scraper, "scrape_subjects", return_value=[scraper.Subject("ADV", "Advertising")]),
                patch.object(scraper, "scrape_courses", return_value=[scraper.Course("ADV 150", "Intro")]),
                patch.object(scraper, "scrape_sections", side_effect=parse_arranged),
                patch.object(scraper.requests, "get", return_value=response),
            ):
                result = scraper.scrape_all_data(skip_errors=False, proxy_retries=1, fresh=True)

            self.assertEqual(result, [])
            save_subject_data.assert_not_called()
            self.assertEqual(clear_progress.call_count, 2)
            self.assertEqual(github_output.read_text(), "has_sections=false\n")
            self.assertIn(
                "No in-person sections found for Winter 2027; existing database schedules were left unchanged.",
                (root / "course-load.md").read_text(),
            )

    def test_empty_scrape_still_fails_on_structural_skips_or_non_winter_terms(self):
        response = Mock(text="fixture")
        cases = (
            ("winter", ("Incomplete section row", "ADV 150", "")),
            ("winter", None),
            ("fall", ("Arranged meeting", "", "")),
        )
        for term, skip_key in cases:
            with self.subTest(term=term, skip_key=skip_key), TemporaryDirectory() as directory:
                def parse_case(html, *, course, skipped, _key=skip_key):
                    if _key is not None:
                        skipped[_key] += 1
                    return []

                with (
                    patch.dict("os.environ", {"PIPELINE_SUMMARY_DIR": directory}),
                    patch.object(scraper, "resolve_active_schedule", return_value=(2027, term)),
                    patch.object(scraper, "clear_progress"),
                    patch.object(scraper, "save_progress"),
                    patch.object(scraper, "save_subject_data") as save_subject_data,
                    patch.object(scraper, "scrape_subjects", return_value=[scraper.Subject("ADV", "Advertising")]),
                    patch.object(scraper, "scrape_courses", return_value=[scraper.Course("ADV 150", "Intro")]),
                    patch.object(scraper, "scrape_sections", side_effect=parse_case),
                    patch.object(scraper.requests, "get", return_value=response),
                ):
                    with self.assertRaisesRegex(
                        RuntimeError,
                        "Course Explorer scrape produced no sections",
                    ):
                        scraper.scrape_all_data(skip_errors=False, proxy_retries=1, fresh=True)
                    save_subject_data.assert_not_called()

    def test_empty_winter_requires_complete_tables_and_current_subjects(self):
        subject = "<tr><td>ADV</td><td>Advertising</td></tr>"
        course = "<tr><td>ADV 150</td><td>Intro</td></tr>"
        arranged = (
            '<table id="schedule-course-table"><tbody><tr>' + "<td></td>" * 6
            + "<td>ARRANGED</td><td>n.a.</td><td>n.a.</td><td></td>"
            + "<td><dl><dt>Date Range</dt><dd>12/21/2026 - 01/15/2027</dd></dl></td>"
            + "</tr></tbody></table>"
        )
        second_course = "<tr><td>ADV 151</td><td>Topics</td></tr>"
        for page in (
            "<html>Unavailable</html>",
            '<table id="schedule-course-table"></table>',
            '<table id="schedule-course-table"><tbody></tbody></table>',
        ):
            with self.subTest(page=page):
                self.assert_incomplete_winter([
                    Mock(text=subject), Mock(text=course + second_course),
                    Mock(text=arranged), Mock(text=page),
                ])

        with self.subTest(checkpoint="stale subject"):
            self.assert_incomplete_winter([
                Mock(text=subject + "<tr><td>CS</td><td>Computer Science</td></tr>"),
                Mock(text=course), Mock(text=arranged), RuntimeError("CS unavailable"),
            ], completed={"OLD": {"courses": []}})

    def assert_incomplete_winter(self, responses, completed=None):
        with (
            TemporaryDirectory() as directory,
            patch.dict("os.environ", {"PIPELINE_SUMMARY_DIR": directory}),
            patch.object(scraper, "resolve_active_schedule", return_value=(2027, "winter")),
            patch.object(scraper, "load_progress", return_value={"completed_subjects": completed or {}}),
            patch.object(scraper, "save_progress"),
            patch.object(scraper, "clear_progress") as clear_progress,
            patch.object(scraper, "write_github_output") as output,
            patch.object(scraper.requests, "get", side_effect=responses),
        ):
            with self.assertRaisesRegex(RuntimeError, "Course Explorer scrape produced no sections"):
                scraper.scrape_all_data(skip_errors=completed is not None, proxy_retries=1)
            clear_progress.assert_not_called()
            output.assert_not_called()
