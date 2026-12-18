from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import requests


MODULE_PATH = Path(__file__).with_name("superset_query.py")
SPEC = importlib.util.spec_from_file_location("superset_query_under_test", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


class ReadOnlyValidationTests(unittest.TestCase):
    def test_allows_select_with_and_explain(self):
        accepted = [
            "SELECT 1;",
            "WITH x AS (SELECT 1 AS n) SELECT n FROM x",
            "EXPLAIN SELECT * FROM some_table",
            "-- comment\nSELECT ';' AS semicolon_in_string",
        ]
        for sql in accepted:
            with self.subTest(sql=sql):
                self.assertTrue(MODULE.validate_readonly_sql(sql))

    def test_rejects_writes_metadata_commands_and_multiple_statements(self):
        rejected = [
            "CREATE TABLE x AS SELECT 1",
            "WITH x AS (SELECT 1) DELETE FROM y",
            "SHOW TABLES",
            "DESCRIBE some_table",
            "SELECT 1; SELECT 2",
            "VALUES (1)",
        ]
        for sql in rejected:
            with self.subTest(sql=sql):
                with self.assertRaises(ValueError):
                    MODULE.validate_readonly_sql(sql)

    def test_ignores_keywords_inside_strings_and_comments(self):
        sql = "SELECT 'DROP TABLE x' AS message /* DELETE is documentation */"
        self.assertEqual(MODULE.validate_readonly_sql(sql), sql)


class ErrorClassificationTests(unittest.TestCase):
    def test_policy_error_keeps_query_id(self):
        info = MODULE.classify_error(500, {"query_id": 123, "error": "Only SELECT statements are allowed against this database"})
        self.assertEqual(info.category, "policy")
        self.assertEqual(info.query_id, 123)
        self.assertFalse(info.retryable)

    def test_object_and_permission_are_distinct(self):
        self.assertEqual(MODULE.classify_error(500, {"error": "Table a.b does not exist"}).category, "object")
        self.assertEqual(MODULE.classify_error(500, {"error": "Access Denied: cannot select"}).category, "permission")
        self.assertEqual(
            MODULE.classify_error(403, {"error": "You do not have permission to access this database.", "status": "403"}).category,
            "permission",
        )

    def test_only_transient_server_status_is_retryable(self):
        self.assertTrue(MODULE.classify_error(503, {}, "unavailable").retryable)
        self.assertFalse(MODULE.classify_error(500, {}, "internal error").retryable)


class RetryLimitTests(unittest.TestCase):
    def test_execute_never_retries_more_than_once(self):
        profile = MODULE.Profile(
            base_url="https://example.invalid", username="user", database_id="1", schema="default"
        )
        client = MODULE.SupersetClient(profile=profile, password_loader=lambda: "unused")
        client._ensure_session = lambda: None
        attempts = 0

        def fail_query(_sql):
            nonlocal attempts
            attempts += 1
            raise requests.ConnectionError("temporary network failure")

        client._post_query = fail_query
        with patch.object(MODULE.time, "sleep", return_value=None):
            with self.assertRaises(MODULE.SupersetServerError):
                client.execute("SELECT 1", max_retries=999)
        self.assertEqual(attempts, 2)


class CompatibilityTests(unittest.TestCase):
    def test_client_accepts_old_database_and_schema_overrides(self):
        profile = MODULE.Profile(
            base_url="https://example.invalid", username="user", database_id="1", schema="default"
        )
        client = MODULE.SupersetClient(
            profile=profile, password_loader=lambda: "unused", database_id=2, schema="custom", timeout=9
        )
        self.assertEqual(client.profile.database_id, "2")
        self.assertEqual(client.profile.schema, "custom")
        self.assertEqual(client.profile.query_timeout_seconds, 9)


if __name__ == "__main__":
    unittest.main()
