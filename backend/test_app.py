from __future__ import annotations

import unittest
from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.main import DATA_DIR, app, validate_select_sql


ROOT = Path(__file__).resolve().parents[1]
SAMPLE_CSV = ROOT / "sample_data" / "sales.csv"


class NaturalLanguageSqlTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)
        with SAMPLE_CSV.open("rb") as handle:
            response = self.client.post("/upload", files={"file": ("sales.csv", handle, "text/csv")})
        self.assertEqual(response.status_code, 200)
        self.connection = response.json()

    def tearDown(self) -> None:
        connection_id = self.connection["connection_id"]
        for suffix in (".csv", ".sqlite"):
            path = DATA_DIR / f"{connection_id}{suffix}"
            if path.exists():
                path.unlink()

    def query(self, question: str, enable_chart: bool = False) -> dict:
        response = self.client.post(
            "/query",
            json={
                "connection_id": self.connection["connection_id"],
                "question": question,
                "llm_model": "missing-local-model",
                "allowed_tables": ["uploaded_data"],
                "safe_mode": True,
                "enable_chart": enable_chart,
                "row_limit": 50,
                "timeout_seconds": 5,
            },
        )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_row_count_returns_scalar_sql_answer_without_chart(self) -> None:
        result = self.query("How many rows are in uploaded_data?")

        self.assertEqual(result["sql"], 'SELECT COUNT(*) AS row_count FROM "uploaded_data"')
        self.assertEqual(result["chart_type"], "table")
        self.assertEqual(result["rows"], [{"row_count": 12}])

    def test_charts_are_disabled_by_default(self) -> None:
        result = self.query("Show revenue by product")

        self.assertIn("GROUP BY", result["sql"].upper())
        self.assertEqual(result["chart_type"], "table")
        self.assertFalse(result["chart_enabled"])

    def test_chart_type_is_returned_when_enabled(self) -> None:
        result = self.query("Show revenue by product", enable_chart=True)

        self.assertIn("GROUP BY", result["sql"].upper())
        self.assertEqual(result["chart_type"], "bar")
        self.assertTrue(result["chart_enabled"])
        self.assertGreater(len(result["rows"]), 0)

    def test_numeric_filter_generates_where_clause(self) -> None:
        result = self.query("Find orders where revenue is greater than 1500")

        self.assertIn('WHERE "revenue" > 1500', result["sql"])
        self.assertTrue(all(row["revenue"] > 1500 for row in result["rows"]))


class CustomerFilterPromptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)
        csv = (
            "Index,Customer Id,First Name,Last Name,Phone 1,Phone 2,Email,Country\n"
            "1,abc,Sheryl,Baxter,555-1212,555-2222,zunigavanessa@smith.info,Chile\n"
            "2,def,Preston,Lozano,555-0109,555-3333,vmata@colon.biz,Djibouti\n"
            "3,ghi,Roy,Berry,555-4444,555-9999,beckycarr@hogan.com,Antigua and Barbuda\n"
            "4,jkl,Anna,Smith,555-7777,555-8888,anna@widgets.biz,United States\n"
        ).encode()
        response = self.client.post("/upload", files={"file": ("customers.csv", BytesIO(csv), "text/csv")})
        self.assertEqual(response.status_code, 200)
        self.connection = response.json()

    def tearDown(self) -> None:
        connection_id = self.connection["connection_id"]
        for suffix in (".csv", ".sqlite"):
            path = DATA_DIR / f"{connection_id}{suffix}"
            if path.exists():
                path.unlink()

    def test_email_suffix_filter_returns_matching_customer_rows(self) -> None:
        for question in (
            'Find every customer where the email ends in ".biz"',
            "Find every customer where the email ends in .biz",
        ):
            with self.subTest(question=question):
                response = self.client.post(
                    "/query",
                    json={
                        "connection_id": self.connection["connection_id"],
                        "question": question,
                        "llm_model": "missing-local-model",
                        "allowed_tables": ["uploaded_data"],
                        "safe_mode": True,
                        "enable_chart": False,
                        "row_limit": 50,
                        "timeout_seconds": 5,
                    },
                )

                self.assertEqual(response.status_code, 200)
                result = response.json()
                self.assertEqual(
                    result["sql"],
                    'SELECT * FROM "uploaded_data" WHERE LOWER(CAST("email" AS TEXT)) LIKE LOWER(\'%.biz\') LIMIT 50',
                )
                self.assertEqual(result["chart_type"], "table")
                self.assertEqual([row["email"] for row in result["rows"]], ["vmata@colon.biz", "anna@widgets.biz"])

    def test_phone_number_suffix_filter_searches_all_phone_columns(self) -> None:
        response = self.client.post(
            "/query",
            json={
                "connection_id": self.connection["connection_id"],
                "question": "Find customers whose phone numbers end with a 9",
                "llm_model": "missing-local-model",
                "allowed_tables": ["uploaded_data"],
                "safe_mode": True,
                "enable_chart": False,
                "row_limit": 50,
                "timeout_seconds": 5,
            },
        )

        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(
            result["sql"],
            'SELECT * FROM "uploaded_data" WHERE (LOWER(CAST("phone_1" AS TEXT)) LIKE LOWER(\'%9\')) OR (LOWER(CAST("phone_2" AS TEXT)) LIKE LOWER(\'%9\')) LIMIT 50',
        )
        self.assertEqual([row["email"] for row in result["rows"]], ["vmata@colon.biz", "beckycarr@hogan.com"])

    def test_common_text_filters_generate_where_clauses(self) -> None:
        cases = [
            ("Find customers where first name starts with Ann", ["anna@widgets.biz"]),
            ("Find customers where country is Chile", ["zunigavanessa@smith.info"]),
            ("Find customers where last name contains err", ["beckycarr@hogan.com"]),
        ]
        for question, expected_emails in cases:
            with self.subTest(question=question):
                response = self.client.post(
                    "/query",
                    json={
                        "connection_id": self.connection["connection_id"],
                        "question": question,
                        "llm_model": "missing-local-model",
                        "allowed_tables": ["uploaded_data"],
                        "safe_mode": True,
                        "enable_chart": False,
                        "row_limit": 50,
                        "timeout_seconds": 5,
                    },
                )

                self.assertEqual(response.status_code, 200)
                result = response.json()
                self.assertIn(" WHERE ", result["sql"])
                self.assertEqual([row["email"] for row in result["rows"]], expected_emails)


class SqlSecurityValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.connection = {
            "dialect": "sqlite",
            "schema": [{"name": "uploaded_data", "columns": [{"name": "revenue", "type": "INTEGER"}]}],
        }

    def test_allows_select_and_cte_queries(self) -> None:
        validate_select_sql('SELECT COUNT(*) AS row_count FROM "uploaded_data"', self.connection)
        validate_select_sql(
            'WITH totals AS (SELECT SUM("revenue") AS revenue FROM "uploaded_data") SELECT revenue FROM totals',
            self.connection,
        )

    def test_blocks_destructive_keywords(self) -> None:
        unsafe_queries = [
            'DROP TABLE "uploaded_data"',
            'DELETE FROM "uploaded_data"',
            'UPDATE "uploaded_data" SET revenue = 0',
            'INSERT INTO "uploaded_data" (revenue) VALUES (1)',
            'ALTER TABLE "uploaded_data" ADD COLUMN bad TEXT',
        ]

        for sql in unsafe_queries:
            with self.subTest(sql=sql):
                with self.assertRaises(ValueError):
                    validate_select_sql(sql, self.connection)

    def test_blocks_stacked_statements_comments_and_hidden_tables(self) -> None:
        unsafe_queries = [
            'SELECT * FROM "uploaded_data"; DROP TABLE "uploaded_data"',
            'SELECT * FROM "uploaded_data" -- hide a second intent',
            'SELECT * FROM sqlite_master',
        ]

        for sql in unsafe_queries:
            with self.subTest(sql=sql):
                with self.assertRaises(ValueError):
                    validate_select_sql(sql, self.connection)


if __name__ == "__main__":
    unittest.main()
