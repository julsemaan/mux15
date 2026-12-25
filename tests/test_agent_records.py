import json
import tempfile
import unittest
from pathlib import Path

from mux15 import agent_records


class AgentRecordsTests(unittest.TestCase):
    def test_valid_minimal_record(self):
        payload = {
            "schema_version": agent_records.SCHEMA_VERSION,
            "agent_id": "pi-1",
            "agent_name": "pi",
            "runtime": {
                "lifecycle": "running",
                "updated_at": "2026-06-20T16:45:00Z",
            },
        }
        self.assertEqual(agent_records.validate_payload(payload), [])

    def test_valid_full_record(self):
        payload = {
            "schema_version": agent_records.SCHEMA_VERSION,
            "agent_id": "pi-1",
            "agent_name": "pi",
            "runtime": {
                "lifecycle": "running",
                "updated_at": "2026-06-20T16:45:00Z",
                "last_activity_at": "2026-06-20T16:44:52Z",
                "pid": 123,
                "workspace": "/tmp/project",
            },
            "goal": {
                "summary": "session intent",
                "updated_at": "2026-06-20T16:44:50Z",
                "source": "initial-prompt",
            },
            "task": {
                "id": "task-1",
                "context_id": "ctx-1",
                "state": "working",
                "summary": "do work",
                "status_timestamp": "2026-06-20T16:44:55Z",
            },
            "a2a": {
                "agent_card_url": "http://127.0.0.1:8711/.well-known/agent-card.json",
                "service_url": "http://127.0.0.1:8711/a2a",
            },
            "x_meta": {"branch": "main"},
        }
        self.assertEqual(agent_records.validate_payload(payload), [])

    def test_missing_required_field_fails(self):
        payload = {
            "schema_version": agent_records.SCHEMA_VERSION,
            "agent_name": "pi",
            "runtime": {"lifecycle": "running"},
        }
        errors = agent_records.validate_payload(payload)
        self.assertTrue(any("agent_id" in error for error in errors))
        self.assertTrue(any("runtime.updated_at" in error for error in errors))

    def test_invalid_runtime_lifecycle_fails(self):
        payload = {
            "schema_version": agent_records.SCHEMA_VERSION,
            "agent_id": "pi-1",
            "agent_name": "pi",
            "runtime": {"lifecycle": "broken", "updated_at": "2026-06-20T16:45:00Z"},
        }
        errors = agent_records.validate_payload(payload)
        self.assertTrue(any("invalid runtime.lifecycle" in error for error in errors))

    def test_invalid_goal_timestamp_fails(self):
        payload = {
            "schema_version": agent_records.SCHEMA_VERSION,
            "agent_id": "pi-1",
            "agent_name": "pi",
            "runtime": {"lifecycle": "running", "updated_at": "2026-06-20T16:45:00Z"},
            "goal": {"summary": "intent", "updated_at": "bad", "source": "initial-prompt"},
        }
        errors = agent_records.validate_payload(payload)
        self.assertTrue(any("goal.updated_at" in error for error in errors))

    def test_runtime_started_at_validation(self):
        def errors_for(started_at):
            return agent_records.validate_payload({
                "schema_version": agent_records.SCHEMA_VERSION,
                "agent_id": "pi-1",
                "agent_name": "pi",
                "runtime": {"lifecycle": "running", "updated_at": "2026-06-20T16:45:00Z", "started_at": started_at},
            })

        self.assertEqual(errors_for("2026-06-20T16:30:00Z"), [])
        for bad in ("bad", "2026-06-20T16:30:00", 123, ""):
            with self.subTest(started_at=bad):
                self.assertTrue(any("runtime.started_at" in error for error in errors_for(bad)))

    def test_partial_goal_rejected(self):
        payload = {
            "schema_version": agent_records.SCHEMA_VERSION,
            "agent_id": "pi-1",
            "agent_name": "pi",
            "runtime": {"lifecycle": "running", "updated_at": "2026-06-20T16:45:00Z"},
            "goal": {"summary": "intent"},
        }
        errors = agent_records.validate_payload(payload)
        self.assertTrue(any("goal.updated_at" in error for error in errors))
        self.assertTrue(any("goal.source" in error for error in errors))

    def test_full_goal_accepted(self):
        payload = {
            "schema_version": agent_records.SCHEMA_VERSION,
            "agent_id": "pi-1",
            "agent_name": "pi",
            "runtime": {"lifecycle": "running", "updated_at": "2026-06-20T16:45:00Z"},
            "goal": {
                "summary": "intent",
                "updated_at": "2026-06-20T16:44:50Z",
                "source": "initial-prompt",
            },
        }
        self.assertEqual(agent_records.validate_payload(payload), [])

    def test_invalid_task_state_fails(self):
        payload = {
            "schema_version": agent_records.SCHEMA_VERSION,
            "agent_id": "pi-1",
            "agent_name": "pi",
            "runtime": {"lifecycle": "running", "updated_at": "2026-06-20T16:45:00Z"},
            "task": {"state": "idle"},
        }
        errors = agent_records.validate_payload(payload)
        self.assertTrue(any("invalid task.state" in error for error in errors))

    def test_idle_inference(self):
        record = {
            "schema_version": agent_records.SCHEMA_VERSION,
            "agent_id": "pi-1",
            "agent_name": "pi",
            "runtime": {"lifecycle": "running", "updated_at": "2999-06-20T16:45:00Z"},
        }
        self.assertEqual(agent_records.derive_state(record), "idle")

    def test_stale_detection(self):
        record = {
            "schema_version": agent_records.SCHEMA_VERSION,
            "agent_id": "pi-1",
            "agent_name": "pi",
            "runtime": {"lifecycle": "running", "updated_at": "2000-06-20T16:45:00Z"},
        }
        self.assertEqual(agent_records.derive_state(record), "stale")

    def test_atomic_write_output_parseable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pi-1.json"
            payload = {
                "schema_version": agent_records.SCHEMA_VERSION,
                "agent_id": "pi-1",
                "agent_name": "pi",
                "runtime": {"lifecycle": "running", "updated_at": "2026-06-20T16:45:00Z"},
            }
            for index in range(10):
                payload["runtime"]["updated_at"] = f"2026-06-20T16:45:{index:02d}Z"
                agent_records.atomic_write_json(path, payload)
                loaded = json.loads(path.read_text())
                self.assertEqual(loaded["runtime"]["updated_at"], payload["runtime"]["updated_at"])

    def test_list_ordering_newest_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            older = Path(tmp) / "older.json"
            newer = Path(tmp) / "newer.json"
            agent_records.atomic_write_json(
                older,
                {
                    "schema_version": agent_records.SCHEMA_VERSION,
                    "agent_id": "older",
                    "agent_name": "pi",
                    "runtime": {"lifecycle": "running", "updated_at": "2026-06-20T16:45:00Z"},
                },
            )
            agent_records.atomic_write_json(
                newer,
                {
                    "schema_version": agent_records.SCHEMA_VERSION,
                    "agent_id": "newer",
                    "agent_name": "pi",
                    "runtime": {"lifecycle": "running", "updated_at": "2026-06-20T16:46:00Z"},
                },
            )
            records = agent_records.load_status_dir(Path(tmp))
            self.assertEqual([record["agent_id"] for record in records], ["newer", "older"])

    def test_unknown_extra_fields_tolerated(self):
        payload = {
            "schema_version": agent_records.SCHEMA_VERSION,
            "agent_id": "pi-1",
            "agent_name": "pi",
            "runtime": {
                "lifecycle": "running",
                "updated_at": "2026-06-20T16:45:00Z",
                "x_future": True,
            },
            "x_future_top": {"anything": [1, 2, 3]},
        }
        self.assertEqual(agent_records.validate_payload(payload), [])

    def test_display_sort_key_buckets_and_recency(self):
        now = agent_records.parse_timestamp("2026-06-20T16:50:00Z")

        def record(agent_id, updated_at, lifecycle="running", task_state=None):
            item = {
                "schema_version": agent_records.SCHEMA_VERSION,
                "agent_id": agent_id,
                "agent_name": "pi",
                "runtime": {"lifecycle": lifecycle, "updated_at": updated_at},
            }
            if task_state is not None:
                item["task"] = {"state": task_state}
            return item

        records = [
            record("idle-newer", "2026-06-20T16:49:00Z"),
            record("working-older", "2026-06-20T16:49:10Z", task_state="working"),
            record("working-newer", "2026-06-20T16:49:30Z", task_state="working"),
            record("stopped", "2026-06-20T16:49:45Z", lifecycle="stopped"),
            record("stale", "2026-06-20T16:47:30Z"),
        ]

        ordered = sorted(
            records,
            key=lambda rec: agent_records.display_sort_key(rec, now=now),
        )

        self.assertEqual(
            [record["agent_id"] for record in ordered],
            ["working-newer", "working-older", "stopped", "idle-newer", "stale"],
        )

    def test_idle_sort_uses_last_activity_at(self):
        """Idle agents sort by last_activity_at, not heartbeat updated_at."""
        now = agent_records.parse_timestamp("2026-06-20T16:50:00Z")

        def idle_record(agent_id, updated_at, last_activity_at):
            return {
                "schema_version": agent_records.SCHEMA_VERSION,
                "agent_id": agent_id,
                "agent_name": "pi",
                "runtime": {
                    "lifecycle": "running",
                    "updated_at": updated_at,
                    "last_activity_at": last_activity_at,
                },
            }

        # Agent A: recent heartbeat but old activity
        # Agent B: older heartbeat but recent activity
        records = [
            idle_record("agent-a", "2026-06-20T16:49:50Z", "2026-06-20T16:40:00Z"),
            idle_record("agent-b", "2026-06-20T16:49:00Z", "2026-06-20T16:48:00Z"),
        ]

        ordered = sorted(
            records,
            key=lambda rec: agent_records.display_sort_key(rec, now=now),
        )
        # Agent B had more recent activity, should appear first despite older heartbeat
        self.assertEqual([r["agent_id"] for r in ordered], ["agent-b", "agent-a"])

    def test_idle_sort_stable_tie_break_by_agent_id(self):
        """Idle agents with equal timestamps sort stably by agent_id."""
        now = agent_records.parse_timestamp("2026-06-20T16:50:00Z")

        def idle_record(agent_id, updated_at, last_activity_at):
            return {
                "schema_version": agent_records.SCHEMA_VERSION,
                "agent_id": agent_id,
                "agent_name": "pi",
                "runtime": {
                    "lifecycle": "running",
                    "updated_at": updated_at,
                    "last_activity_at": last_activity_at,
                },
            }

        records = [
            idle_record("zz-agent", "2026-06-20T16:49:00Z", "2026-06-20T16:48:00Z"),
            idle_record("aa-agent", "2026-06-20T16:49:00Z", "2026-06-20T16:48:00Z"),
            idle_record("mm-agent", "2026-06-20T16:49:00Z", "2026-06-20T16:48:00Z"),
        ]

        ordered = sorted(
            records,
            key=lambda rec: agent_records.display_sort_key(rec, now=now),
        )
        self.assertEqual(
            [r["agent_id"] for r in ordered],
            ["aa-agent", "mm-agent", "zz-agent"],
        )

    def test_invalid_json_file_ignored_with_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "good.json"
            bad = Path(tmp) / "bad.json"
            agent_records.atomic_write_json(
                good,
                {
                    "schema_version": agent_records.SCHEMA_VERSION,
                    "agent_id": "pi-1",
                    "agent_name": "pi",
                    "runtime": {"lifecycle": "running", "updated_at": "2026-06-20T16:45:00Z"},
                },
            )
            bad.write_text("{ nope ")
            warnings = []
            records = agent_records.load_status_dir(Path(tmp), warnings=warnings)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["agent_id"], "pi-1")
            self.assertEqual(len(warnings), 1)
            self.assertIn("ignored invalid JSON", warnings[0])

    def test_prune_removes_old_stale_and_stopped_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            status_dir = Path(tmp)
            stale_path = status_dir / "stale.json"
            stopped_path = status_dir / "stopped.json"
            fresh_path = status_dir / "fresh.json"
            agent_records.atomic_write_json(
                stale_path,
                {
                    "schema_version": agent_records.SCHEMA_VERSION,
                    "agent_id": "stale",
                    "agent_name": "pi",
                    "runtime": {"lifecycle": "running", "updated_at": "2026-06-18T16:45:00Z"},
                },
            )
            agent_records.atomic_write_json(
                stopped_path,
                {
                    "schema_version": agent_records.SCHEMA_VERSION,
                    "agent_id": "stopped",
                    "agent_name": "pi",
                    "runtime": {"lifecycle": "stopped", "updated_at": "2026-06-18T16:45:00Z"},
                },
            )
            agent_records.atomic_write_json(
                fresh_path,
                {
                    "schema_version": agent_records.SCHEMA_VERSION,
                    "agent_id": "fresh",
                    "agent_name": "pi",
                    "runtime": {"lifecycle": "running", "updated_at": "2026-06-20T16:44:45Z"},
                },
            )

            removed = agent_records.prune_status_dir(
                status_dir,
                now=agent_records.parse_timestamp("2026-06-20T16:45:00Z"),
            )

            self.assertEqual({path.name for path in removed}, {"stale.json", "stopped.json"})
            self.assertFalse(stale_path.exists())
            self.assertFalse(stopped_path.exists())
            self.assertTrue(fresh_path.exists())

    def testhuman_age(self):
        now = agent_records.parse_timestamp("2026-06-22T12:00:00Z")
        self.assertEqual(agent_records.human_age("2026-06-22T11:59:50Z", now), "10s ago")
        self.assertEqual(agent_records.human_age("2026-06-22T11:58:00Z", now), "2m ago")
        self.assertEqual(agent_records.human_age("2026-06-22T10:00:00Z", now), "2h ago")
        self.assertEqual(agent_records.human_age("2026-06-20T12:00:00Z", now), "2d ago")


if __name__ == "__main__":
    unittest.main()
