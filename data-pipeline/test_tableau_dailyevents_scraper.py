import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

import pandas as pd

from cron import tableau_dailyevents_scraper as scraper


class TableauDailyEventsTest(unittest.TestCase):
    def test_empty_csv_snapshot_clears_events_and_refreshes_cache(self):
        response = Mock(
            status_code=200,
            headers={"Content-Type": "text/csv; charset=utf-8"},
            text="\r\n",
        )
        supabase = Mock()
        supabase.table.return_value.select.return_value.execute.return_value.data = []
        supabase.rpc.return_value.execute.return_value.data = "SUCCESS:0"
        with (
            patch.object(scraper.requests, "get", side_effect=[response, response]) as get,
            patch.object(scraper.time, "sleep"),
            patch.object(scraper, "get_supabase_client", return_value=supabase),
            patch.object(scraper, "write_summary") as summary,
            patch.object(scraper, "emit_gauges"),
        ):
            scraper.main()

        self.assertEqual(get.call_count, 2)
        supabase.table.assert_called_once_with("rooms")
        self.assertEqual(supabase.rpc.call_args_list, [
            call("update_daily_events", {"events_data": []}),
            call("refresh_room_availability_cache", {}),
        ])
        summary.assert_called_once()
        self.assertIn("| Inserted daily events | 0 |", summary.call_args.args[1])
        self.assertIn("| Total skipped | 0 |", summary.call_args.args[1])

    def test_summary_preserves_skip_details_across_database_and_cache_failures(self):
        response = Mock(
            status_code=200,
            headers={"Content-Type": "text/csv"},
            text=(
                "EndTime,Measure Values,Open/Close,CustomerContact,Measure Names,"
                "StartDate,StartTime,Building,Customer,EventName,Room\n"
                "11/26/2026 02:00:00 PM,,,,,11/26/2026,11/26/2026 01:00:00 PM,Armory,,Meeting,A101\n"
                "11/26/2026 02:00:00 PM,,,,,11/26/2026,11/26/2026 01:00:00 PM,Business Instructional Facility,Sensitive occupant,Sensitive event,A210\n"
                "11/26/2026 03:00:00 PM,,,,,11/26/2026,11/26/2026 02:00:00 PM,Business Instructional Facility,,Meeting,A210\n"
                "bad,,,,,11/26/2026,11/26/2026 01:00:00 PM,Armory,,Meeting,A104\n"
                "11/26/2026 02:00:00 PM,,,,,11/26/2026,11/26/2026 01:00:00 PM,Armory,,Meeting,\n"
                "11/26/2026 02:00:00 PM,,,,,11/26/2026,11/26/2026 01:00:00 PM,,,Meeting,A104\n"
            ),
        )
        for failure, expected_status, inserted in (
            (None, "Availability cache refreshed", "1"),
            ("rpc error", "Failed stage:** Load daily events into Supabase", "—"),
            ("wrong count", "Failed stage:** Load daily events into Supabase", "—"),
            ("request error", "Failed stage:** Load daily events into Supabase", "—"),
            ("cache", "Failed stage:** Refresh room availability cache", "1"),
        ):
            with self.subTest(failure=failure), TemporaryDirectory() as directory:
                supabase = Mock()
                table = supabase.table.return_value
                table.select.return_value.execute.return_value.data = [
                    {"building_name": "Armory", "room_number": "A101"}
                ]
                replace = Mock()
                refresh = Mock()
                supabase.rpc.side_effect = lambda name, params: {
                    "update_daily_events": replace,
                    "refresh_room_availability_cache": refresh,
                }[name]
                replace.execute.return_value.data = "SUCCESS:1"
                if failure == "rpc error":
                    replace.execute.return_value.data = "ERROR:insert failed"
                if failure == "wrong count":
                    replace.execute.return_value.data = "SUCCESS:0"
                if failure == "request error":
                    replace.execute.side_effect = RuntimeError("request failed")
                if failure == "cache":
                    refresh.execute.side_effect = RuntimeError("cache failed")
                with (
                    patch.dict("os.environ", {"PIPELINE_SUMMARY_DIR": directory}),
                    patch.object(scraper.requests, "get", return_value=response),
                    patch.object(scraper, "get_supabase_client", return_value=supabase),
                    patch.object(scraper, "emit_gauges"),
                ):
                    if failure:
                        with self.assertRaises(RuntimeError):
                            scraper.main()
                    else:
                        scraper.main()

                supabase.table.assert_called_once_with("rooms")
                expected_calls = [call("update_daily_events", {"events_data": [{
                    "building_name": "Armory",
                    "room_number": "A101",
                    "event_name": "Meeting",
                    "start_time": "2026-11-26T13:00:00-06:00",
                    "end_time": "2026-11-26T14:00:00-06:00",
                    "occupant": "",
                }]})]
                if failure in (None, "cache"):
                    expected_calls.append(call("refresh_room_availability_cache", {}))
                self.assertEqual(supabase.rpc.call_args_list, expected_calls)
                summary = (Path(directory) / "tableau.md").read_text()
                self.assertIn(expected_status, summary)
                self.assertIn(f"| Inserted daily events | {inserted} |", summary)
                self.assertIn("| Invalid timestamps | 1 |", summary)
                self.assertIn("| Rejected during load validation | 4 |", summary)
                self.assertIn("| Business Instructional Fac | Business Instructional Facility | A210 | Building and room pair missing from Supabase | 2 |", summary)
                self.assertIn("| Armory | — | A104 | Invalid end timestamp | 1 |", summary)
                self.assertIn("| Armory | — | — | Missing room number | 1 |", summary)
                self.assertIn("| — | — | A104 | Missing building | 1 |", summary)
                self.assertNotIn("Sensitive", summary)

    def test_transient_empty_csv_uses_data_from_retry(self):
        empty = Mock(status_code=200, headers={"Content-Type": "text/csv"}, text="\r\n")
        populated = Mock(
            status_code=200,
            headers={"Content-Type": "text/csv"},
            text=(
                "EndTime,Measure Values,Open/Close,CustomerContact,Measure Names,"
                "StartDate,StartTime,Building,Customer,EventName,Room\n"
                "11/26/2026 02:00:00 PM,,,,,11/26/2026,11/26/2026 01:00:00 PM,Armory,,Meeting,101\n"
            ),
        )
        with (
            patch.object(scraper.requests, "get", side_effect=[empty, populated]),
            patch.object(scraper.time, "sleep") as sleep,
        ):
            events = scraper.get_events_df()

        self.assertEqual(events["event_name"].tolist(), ["Meeting"])
        sleep.assert_called_once()

    def test_unrecognized_empty_responses_fail(self):
        for status, content_type, body in [
            (200, "text/csv", ""),
            (200, "text/html", "\r\n"),
            (204, "text/csv", "\r\n"),
        ]:
            with self.subTest(status=status, content_type=content_type, body=body):
                response = Mock(
                    status_code=status,
                    headers={"Content-Type": content_type},
                    text=body,
                )
                with patch.object(scraper.requests, "get", return_value=response):
                    with self.assertRaises(pd.errors.EmptyDataError):
                        scraper.get_events_df()
