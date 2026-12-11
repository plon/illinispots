import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

import load_to_postgres as loader


class CourseExplorerPublishTest(unittest.TestCase):
    def test_loader_stages_batches_before_publishing_and_refreshing_cache(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / "data"
            data.mkdir()
            (data / "buildings_enriched.json").write_text(json.dumps({
                "buildings": {
                    "Test Hall": {
                        "coordinates": {"latitude": 40, "longitude": -88},
                        "hours": {
                            day: {"open": "09:00", "close": "17:00"} for day in (
                                "monday", "tuesday", "wednesday", "thursday", "friday",
                                "saturday", "sunday",
                            )
                        },
                        "rooms": {"101": [{
                            "course": "CS 101",
                            "title": "Testing",
                            "time": {"start": "09:00", "end": "10:00"},
                            "days": ["M", "W"],
                            "start_date": "2026-08-24",
                            "end_date": "2026-12-09",
                        }]},
                    },
                },
            }))
            (data / "academic_calendar.json").write_text(json.dumps([{
                "academic_year": "2026", "term": "fall", "part_of_term": "A",
                "start_date": "2026-08-24", "end_date": "2026-12-09",
            }]))
            supabase = Mock()
            insert = supabase.table.return_value.insert
            counts = {"buildings": 2, "rooms": 3, "class_schedule_rows": 2, "academic_terms": 1}

            def rpc(name, arguments):
                if name == "publish_course_explorer_snapshot":
                    self.assertEqual(insert.return_value.execute.call_count, 5)
                return Mock(execute=Mock(return_value=Mock(data=counts)))

            supabase.rpc.side_effect = rpc
            with (
                patch.object(loader, "__file__", str(root / "load_to_postgres.py")),
                patch.object(loader, "get_supabase_client", return_value=supabase),
                patch.object(loader, "CHUNK_SIZE", 1),
                patch.object(loader, "write_summary") as summary,
                patch.object(loader, "emit_gauges"),
            ):
                loader.main()

        staged = [invocation.args[0] for invocation in insert.call_args_list]
        load_id = staged[0]["load_id"]
        self.assertEqual({batch["load_id"] for batch in staged}, {load_id})
        self.assertEqual(
            [(batch["dataset"], batch["batch_number"]) for batch in staged],
            [("buildings", 0), ("rooms", 0), ("class_schedule", 0),
             ("class_schedule", 1), ("academic_terms", 0)],
        )
        self.assertEqual([batch["payload"][0]["day_of_week"] for batch in staged[2:4]], ["M", "W"])
        self.assertEqual(supabase.rpc.call_args_list, [
            call("publish_course_explorer_snapshot", {
                "p_load_id": load_id,
                "p_expected_counts": {
                    "buildings": 1, "rooms": 1, "class_schedule": 2, "academic_terms": 1,
                },
            }),
            call("refresh_room_availability_cache", {}),
        ])
        self.assertIn("| Class schedules inserted | 2 |", summary.call_args.args[1])
        supabase.table.return_value.delete.assert_not_called()

    def test_failed_publish_cleans_up_only_its_own_upload(self):
        supabase = Mock()
        supabase.rpc.return_value.execute.side_effect = RuntimeError("publish failed")
        with self.assertRaisesRegex(RuntimeError, "publish failed"):
            loader.publish_course_snapshot(supabase, {"buildings": [{"name": "Test Hall"}]})

        batches = supabase.table.return_value
        load_id = batches.insert.call_args.args[0]["load_id"]
        self.assertEqual(supabase.table.call_args_list, [call("course_explorer_load_batches")] * 2)
        batches.delete.return_value.eq.assert_called_once_with("load_id", load_id)
        batches.delete.return_value.eq.return_value.execute.assert_called_once()
