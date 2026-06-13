from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import sqlglot
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine


ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(exist_ok=True)

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "sqlcoder")
OLLAMA_KEEP_ALIVE = os.getenv("OLLAMA_KEEP_ALIVE", "30m")
MAX_RESULT_ROWS = 500

app = FastAPI(title="AI SQL Data Explorer")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5173",
        "http://127.0.0.1:5174",
        "http://localhost:5173",
        "http://localhost:5174",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

CONNECTIONS: dict[str, dict[str, Any]] = {}


class ConnectRequest(BaseModel):
    name: str = "Database"
    kind: str
    sqlite_path: str | None = None
    postgres_url: str | None = None


class QueryRequest(BaseModel):
    connection_id: str
    question: str
    llm_model: str | None = None
    allowed_tables: list[str] | None = None
    safe_mode: bool = True
    enable_chart: bool = False
    row_limit: int = 500
    timeout_seconds: int = 10


class EvalRequest(BaseModel):
    connection_id: str
    llm_model: str | None = None
    allowed_tables: list[str] | None = None
    safe_mode: bool = True


class ContextUpdateRequest(BaseModel):
    connection_id: str
    column_descriptions: dict[str, str] = {}
    business_definitions: dict[str, str] = {}


class TableSelectionRequest(BaseModel):
    connection_id: str
    question: str
    llm_model: str | None = None


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "llm": "ollama", "model": OLLAMA_MODEL}


@app.get("/llm/status")
def llm_status() -> dict[str, Any]:
    try:
        response = httpx.get(f"{OLLAMA_URL}/api/tags", timeout=2)
        response.raise_for_status()
        models = [model["name"] for model in response.json().get("models", [])]
        return {
            "available": True,
            "url": OLLAMA_URL,
            "default_model": OLLAMA_MODEL,
            "model": OLLAMA_MODEL,
            "model_installed": is_model_installed(models, OLLAMA_MODEL),
            "models": models,
        }
    except Exception as exc:
        return {
            "available": False,
            "url": OLLAMA_URL,
            "default_model": OLLAMA_MODEL,
            "model": OLLAMA_MODEL,
            "model_installed": False,
            "error": str(exc),
        }


@app.post("/connect")
def connect_database(request: ConnectRequest) -> dict[str, Any]:
    if request.kind == "sqlite":
        if not request.sqlite_path:
            raise HTTPException(status_code=400, detail="Provide a SQLite database path.")
        path = Path(request.sqlite_path).expanduser().resolve()
        if not path.exists():
            raise HTTPException(status_code=400, detail="SQLite file does not exist.")
        db_url = f"sqlite:///{path}"
        dialect = "sqlite"
    elif request.kind == "postgres":
        if not request.postgres_url:
            raise HTTPException(status_code=400, detail="Provide a PostgreSQL connection URL.")
        db_url = request.postgres_url
        dialect = "postgres"
    else:
        raise HTTPException(status_code=400, detail="Choose sqlite or postgres.")

    engine = create_engine(db_url)
    try:
        schema = inspect_database(engine)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not inspect database: {exc}") from exc

    connection = register_connection(
        name=request.name.strip() or "Database",
        source_type=request.kind,
        db_url=db_url,
        dialect=dialect,
        schema=schema,
    )
    return public_connection(connection)


@app.post("/upload")
async def upload_csv(file: UploadFile = File(...)) -> dict[str, Any]:
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Upload a CSV file.")

    connection_id = uuid.uuid4().hex
    table_name = "uploaded_data"
    db_path = DATA_DIR / f"{connection_id}.sqlite"
    csv_path = DATA_DIR / f"{connection_id}.csv"

    contents = await file.read()
    csv_path.write_bytes(contents)

    try:
        df = pd.read_csv(csv_path)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not parse CSV: {exc}") from exc

    if df.empty:
        raise HTTPException(status_code=400, detail="CSV has no rows.")

    df.columns = [normalize_column(column) for column in df.columns]
    engine = create_engine(f"sqlite:///{db_path}")
    df.to_sql(table_name, engine, if_exists="replace", index=False)
    schema = inspect_database(engine)
    engine.dispose()

    connection = register_connection(
        name=file.filename,
        source_type="csv",
        db_url=f"sqlite:///{db_path}",
        dialect="sqlite",
        schema=schema,
    )
    return public_connection(connection)


@app.post("/query")
def query_database(request: QueryRequest) -> dict[str, Any]:
    connection = CONNECTIONS.get(request.connection_id)
    if not connection:
        raise HTTPException(status_code=404, detail="Connection not found. Connect again.")

    llm_model = request.llm_model or OLLAMA_MODEL
    scoped_connection = scope_connection(connection, request.allowed_tables)
    row_limit = clamp_int(request.row_limit, 1, MAX_RESULT_ROWS)
    timeout_seconds = clamp_int(request.timeout_seconds, 1, 60)

    contextual_question = build_followup_question(connection, request.question)
    ai = generate_ai_response(scoped_connection, contextual_question, llm_model, row_limit, request.enable_chart)
    sql = ai["sql"]
    was_corrected = False
    failed_sql = None
    correction_error = None
    try:
        validate_select_sql(sql, scoped_connection, request.safe_mode)
        rows = run_sql(connection, sql, row_limit, timeout_seconds)
    except Exception as exc:
        failed_sql = sql
        correction_error = str(exc)
        ai = correct_sql(scoped_connection, request.question, sql, str(exc), llm_model, row_limit, request.enable_chart)
        sql = ai["sql"]
        validate_select_sql(sql, scoped_connection, request.safe_mode)
        rows = run_sql(connection, sql, row_limit, timeout_seconds)
        was_corrected = True

    columns = list(rows[0].keys()) if rows else []
    plan = explain_query_plan(connection, sql)
    connection["last_query"] = {"question": request.question, "sql": sql, "columns": columns}
    return {
        "history_id": uuid.uuid4().hex,
        "question": request.question,
        "sql": sql,
        "columns": columns,
        "rows": rows,
        "explanation": ai.get("explanation") or explain_result(request.question, rows),
        "rewritten_question": ai.get("rewritten_question") or request.question,
        "steps": ai.get("steps") or [],
        "query_explanation": explain_query(sql),
        "optimization_note": optimize_query_note(sql),
        "follow_up_question": suggest_follow_up(request.question, connection["schema"]),
        "llm_model": llm_model,
        "chart_type": normalize_chart_type(ai.get("chart_type"), rows) if request.enable_chart else "table",
        "chart_enabled": request.enable_chart,
        "safe_mode": request.safe_mode,
        "row_limit": row_limit,
        "timeout_seconds": timeout_seconds,
        "was_corrected": was_corrected,
        "failed_sql": failed_sql,
        "correction_error": correction_error,
        "query_plan": plan,
    }


@app.post("/context")
def update_context(request: ContextUpdateRequest) -> dict[str, Any]:
    connection = CONNECTIONS.get(request.connection_id)
    if not connection:
        raise HTTPException(status_code=404, detail="Connection not found. Connect again.")
    connection["context"]["column_descriptions"] = request.column_descriptions
    connection["context"]["business_definitions"] = request.business_definitions
    return public_connection(connection)


@app.post("/select-tables")
def select_tables(request: TableSelectionRequest) -> dict[str, Any]:
    connection = CONNECTIONS.get(request.connection_id)
    if not connection:
        raise HTTPException(status_code=404, detail="Connection not found. Connect again.")
    llm_model = request.llm_model or OLLAMA_MODEL
    try:
        selected = select_tables_with_ollama(connection, request.question, llm_model)
    except Exception:
        selected = select_tables_fallback(connection, request.question)
    selected = [table for table in selected if table in {item["name"] for item in connection["schema"]}]
    if not selected:
        selected = [table["name"] for table in connection["schema"][:3]]
    return {"tables": selected, "reason": "Review and edit the tables before generating SQL."}


@app.post("/evaluate")
def evaluate_connection(request: EvalRequest) -> dict[str, Any]:
    connection = CONNECTIONS.get(request.connection_id)
    if not connection:
        raise HTTPException(status_code=404, detail="Connection not found. Connect again.")

    scoped_connection = scope_connection(connection, request.allowed_tables)
    llm_model = request.llm_model or OLLAMA_MODEL
    cases = sample_eval_cases(scoped_connection)
    results = []

    for case in cases:
        generated = ""
        error = None
        passed = False
        try:
            ai = generate_ai_response(scoped_connection, case["question"], llm_model, 100, enable_chart=False)
            generated = ai["sql"]
            validate_select_sql(generated, scoped_connection, request.safe_mode)
            normalized = normalize_sql(generated)
            passed = all(fragment in normalized for fragment in case["expected_fragments"])
        except Exception as exc:
            error = str(exc)
        results.append(
            {
                "question": case["question"],
                "expected_sql": case["expected_sql"],
                "generated_sql": generated,
                "passed": passed,
                "error": error,
            }
        )

    passed_count = sum(1 for result in results if result["passed"])
    return {
        "total": len(results),
        "passed": passed_count,
        "failed": len(results) - passed_count,
        "accuracy": round(passed_count / len(results), 2) if results else 0,
        "results": results,
    }


def is_model_installed(models: list[str], model_name: str) -> bool:
    return any(name == model_name or name.split(":")[0] == model_name for name in models)


def register_connection(name: str, source_type: str, db_url: str, dialect: str, schema: list[dict[str, Any]]) -> dict[str, Any]:
    connection = {
        "connection_id": uuid.uuid4().hex,
        "name": name,
        "source_type": source_type,
        "db_url": db_url,
        "dialect": dialect,
        "schema": schema,
        "context": {"column_descriptions": {}, "business_definitions": {}},
        "last_query": None,
    }
    CONNECTIONS[connection["connection_id"]] = connection
    return connection


def public_connection(connection: dict[str, Any]) -> dict[str, Any]:
    return {
        "connection_id": connection["connection_id"],
        "name": connection["name"],
        "source_type": connection["source_type"],
        "dialect": connection["dialect"],
        "table_count": len(connection["schema"]),
        "schema": connection["schema"],
        "context": connection.get("context", {"column_descriptions": {}, "business_definitions": {}}),
    }


def normalize_column(column: Any) -> str:
    normalized = re.sub(r"[^0-9a-zA-Z_]+", "_", str(column).strip().lower())
    normalized = re.sub(r"_+", "_", normalized).strip("_")
    return normalized or "column"


def inspect_database(engine: Engine) -> list[dict[str, Any]]:
    inspector = inspect(engine)
    schema: list[dict[str, Any]] = []
    with engine.connect() as connection:
        for table_name in inspector.get_table_names():
            columns = []
            relationships = []
            quoted_table = quote_identifier(engine, table_name)
            for column in inspector.get_columns(table_name):
                column_name = column["name"]
                quoted_column = quote_identifier(engine, column_name)
                samples = []
                try:
                    sample_rows = connection.execute(
                        text(f"SELECT {quoted_column} FROM {quoted_table} WHERE {quoted_column} IS NOT NULL LIMIT 3")
                    ).fetchall()
                    samples = [str(row[0]) for row in sample_rows]
                except Exception:
                    samples = []
                columns.append(
                    {
                        "name": column_name,
                        "type": str(column.get("type", "unknown")),
                        "samples": samples,
                    }
                )
            for foreign_key in inspector.get_foreign_keys(table_name):
                constrained = foreign_key.get("constrained_columns") or []
                referred = foreign_key.get("referred_columns") or []
                relationships.append(
                    {
                        "columns": constrained,
                        "referred_table": foreign_key.get("referred_table"),
                        "referred_columns": referred,
                    }
                )
            schema.append({"name": table_name, "columns": columns, "relationships": relationships})
    if not schema:
        raise ValueError("No tables found.")
    return schema


def quote_identifier(engine: Engine, identifier: str) -> str:
    return engine.dialect.identifier_preparer.quote(identifier)


def scope_connection(connection: dict[str, Any], allowed_tables: list[str] | None) -> dict[str, Any]:
    if not allowed_tables:
        return connection
    allowed = set(allowed_tables)
    schema = [table for table in connection["schema"] if table["name"] in allowed]
    if not schema:
        raise HTTPException(status_code=400, detail="Select at least one table for the AI to use.")
    scoped = dict(connection)
    scoped["schema"] = schema
    return scoped


def clamp_int(value: int, minimum: int, maximum: int) -> int:
    return max(minimum, min(maximum, int(value)))


def generate_sql(connection: dict[str, Any], question: str, llm_model: str) -> str:
    return generate_ai_response(connection, question, llm_model, MAX_RESULT_ROWS, enable_chart=False)["sql"]


def generate_ai_response(
    connection: dict[str, Any],
    question: str,
    llm_model: str,
    row_limit: int,
    enable_chart: bool = False,
) -> dict[str, str]:
    try:
        return generate_ai_response_with_ollama(connection, question, llm_model, row_limit, enable_chart)
    except Exception:
        return generate_fallback_ai_response(connection, question, row_limit)


def generate_ai_response_with_ollama(
    connection: dict[str, Any],
    question: str,
    llm_model: str,
    row_limit: int,
    enable_chart: bool,
) -> dict[str, str]:
    prompt = build_sql_prompt(connection, question, error=None, failed_sql=None, row_limit=row_limit, enable_chart=enable_chart)
    response = httpx.post(
        f"{OLLAMA_URL}/api/chat",
        json={
            "model": llm_model,
            "stream": False,
            "keep_alive": OLLAMA_KEEP_ALIVE,
            "messages": [{"role": "user", "content": prompt}],
            "options": {
                "temperature": 0,
                "num_ctx": 4096,
                "num_predict": 350,
                "top_k": 10,
                "top_p": 0.8,
            },
        },
        timeout=75,
    )
    response.raise_for_status()
    content = response.json()["message"]["content"]
    return parse_ai_json(content)


def build_sql_prompt(
    connection: dict[str, Any],
    question: str,
    error: str | None,
    failed_sql: str | None,
    row_limit: int,
    enable_chart: bool,
) -> str:
    schema = schema_to_ddl(connection["schema"], connection["dialect"])
    context = context_to_prompt(connection.get("context", {}))
    repair = ""
    if error and failed_sql:
        repair = f"""
The previous SQL failed.
Failed SQL:
{failed_sql}
Error:
{error}
"""
    return f"""
### Instructions:
Convert the question into one {connection['dialect']} SQL query.
Return only valid JSON. Do not return markdown, prose outside JSON, comments, or multiple statements.
The JSON must match this shape exactly:
{{"sql":"SELECT ...","explanation":"short explanation","chart_type":"table|bar|line|pie|scatter","rewritten_question":"clear version of the question","steps":["step 1","step 2"]}}
The query must be read-only. Use SELECT or WITH ... SELECT only.
Never use DROP, DELETE, UPDATE, INSERT, ALTER, CREATE, TRUNCATE, PRAGMA, ATTACH, DETACH, COPY, GRANT, or REVOKE.
Limit results to {row_limit} rows unless the user asks for fewer.
If the answer is a single number, count, status, or small lookup, set chart_type to "table".
Charts requested: {"yes" if enable_chart else "no"}. If charts are not requested, set chart_type to "table".
For row-filter prompts such as "customers where email ends in .biz" or "phone numbers end with 9", return matching records with a WHERE clause. Do not aggregate unless the user asks for totals, counts, ranking, or grouping.
Use case-insensitive matching for text filters by wrapping the column and literal with LOWER(). For phone-like values, compare the text form of the column.

### Database schema:
{schema}

### Business context:
{context}

### Question:
{question}
{repair}
### JSON:
""".strip()


def schema_to_ddl(schema: list[dict[str, Any]], dialect: str) -> str:
    statements = []
    for table in schema:
        columns = ",\n  ".join(f"{column['name']} {column['type']}" for column in table["columns"])
        relationships = ""
        for relationship in table.get("relationships", []):
            relationships += (
                f"\n-- FK: {table['name']}({', '.join(relationship['columns'])}) "
                f"-> {relationship['referred_table']}({', '.join(relationship['referred_columns'])})"
            )
        statements.append(f"CREATE TABLE {table['name']} (\n  {columns}\n);{relationships}")
    return "\n\n".join(statements)


def context_to_prompt(context: dict[str, Any]) -> str:
    column_descriptions = context.get("column_descriptions", {})
    business_definitions = context.get("business_definitions", {})
    lines = []
    if column_descriptions:
        lines.append("Column descriptions:")
        lines.extend(f"- {key}: {value}" for key, value in column_descriptions.items() if value)
    if business_definitions:
        lines.append("Business definitions:")
        lines.extend(f"- {key}: {value}" for key, value in business_definitions.items() if value)
    return "\n".join(lines) if lines else "No additional business context provided."


def extract_sql(content: str) -> str:
    match = re.search(r"```(?:sql)?\s*(.*?)```", content, flags=re.I | re.S)
    sql = match.group(1) if match else content
    sql = sql.strip().strip("`").strip()
    sql = re.sub(r"^\s*sql\s*:\s*", "", sql, flags=re.I)
    return sql.rstrip(";").strip()


def parse_ai_json(content: str) -> dict[str, str]:
    match = re.search(r"```(?:json)?\s*(.*?)```", content, flags=re.I | re.S)
    raw = match.group(1) if match else content
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1:
        return {
            "sql": extract_sql(content),
            "explanation": "The model returned SQL without JSON, so the app extracted the query.",
            "chart_type": "table",
        }
    parsed = json.loads(raw[start : end + 1])
    sql = extract_sql(str(parsed.get("sql", "")))
    if not sql:
        raise ValueError("AI response JSON did not include SQL.")
    return {
        "sql": sql,
        "explanation": str(parsed.get("explanation") or "Generated SQL from the prompt."),
        "chart_type": normalize_chart_type(parsed.get("chart_type"), []),
        "rewritten_question": str(parsed.get("rewritten_question") or ""),
        "steps": parsed.get("steps") if isinstance(parsed.get("steps"), list) else [],
    }


def generate_fallback_ai_response(connection: dict[str, Any], question: str, row_limit: int) -> dict[str, Any]:
    sql = generate_sql_fallback(connection, question, row_limit)
    lowered = question.lower()
    if "count(*)" in sql.lower() or "row_count" in sql.lower():
        explanation = "Counts the rows in the selected table."
        chart_type = "table"
        steps = ["Identify the requested table", "Count all rows", "Return a single numeric answer"]
    elif "select *" in sql.lower():
        explanation = "Returns rows from the selected table using the configured row limit."
        chart_type = "table"
        steps = ["Identify the selected table", "Return rows with a limit"]
    else:
        explanation = "Generated a read-only SQL query from the prompt."
        chart_type = infer_chart_type_from_sql(sql)
        steps = ["Identify relevant columns", "Generate a read-only query", "Apply row limit"]
    if "previous sql:" in lowered:
        explanation = "Applies the follow-up request to the previous query."
    return {
        "sql": sql,
        "explanation": explanation,
        "chart_type": chart_type,
        "rewritten_question": question,
        "steps": steps,
    }


def generate_sql_fallback(connection: dict[str, Any], question: str, row_limit: int = MAX_RESULT_ROWS) -> str:
    previous_sql_match = re.search(r"Previous SQL:\s*(.*?)\nFollow-up request:\s*(.*)", question, flags=re.I | re.S)
    if previous_sql_match:
        previous_sql = previous_sql_match.group(1).strip()
        followup = previous_sql_match.group(2).strip()
        limit_match = re.search(r"\btop\s+(\d+)|\blimit\s+(\d+)|\bfirst\s+(\d+)", followup, flags=re.I)
        if limit_match:
            limit = clamp_int(int(next(group for group in limit_match.groups() if group)), 1, row_limit)
            return re.sub(r"\s+LIMIT\s+\d+\s*$", "", previous_sql, flags=re.I).rstrip(";") + f" LIMIT {limit}"

    first_table = connection["schema"][0]
    requested_table = choose_table_for_question(connection, question) or first_table["name"]
    first_table = next((item for item in connection["schema"] if item["name"] == requested_table), first_table)
    table = first_table["name"]
    table_columns = first_table["columns"]
    columns = [column["name"] for column in table_columns]
    lowered = question.lower()
    amount = choose_column(columns, ["sales", "revenue", "amount", "total", "price", "spend"])
    customer = choose_column(columns, ["customer", "client", "buyer", "account"])
    product = choose_column(columns, ["product", "item", "sku", "category"])
    date = choose_column(columns, ["date", "month", "created", "order", "timestamp"])
    quote = '"' if connection["dialect"] == "sqlite" else '"'

    if is_row_count_question(lowered):
        return f'SELECT COUNT(*) AS row_count FROM {quote}{table}{quote}'
    filter_sql = build_filter_sql(connection, table, table_columns, question, row_limit)
    if filter_sql:
        return filter_sql
    if is_simple_table_lookup(lowered):
        return f'SELECT * FROM {quote}{table}{quote} LIMIT {min(row_limit, 50)}'
    if "month" in lowered and amount and date:
        month_expr = f"strftime('%Y-%m', {quote}{date}{quote})" if connection["dialect"] == "sqlite" else f"to_char(date_trunc('month', {quote}{date}{quote}), 'YYYY-MM')"
        return f"""
SELECT {month_expr} AS month, ROUND(SUM({quote}{amount}{quote}), 2) AS total_sales
FROM {quote}{table}{quote}
GROUP BY month
ORDER BY month
LIMIT {min(row_limit, 100)}
""".strip()
    if "customer" in lowered and amount and customer:
        return f"""
SELECT {quote}{customer}{quote} AS customer, ROUND(SUM({quote}{amount}{quote}), 2) AS total_spent
FROM {quote}{table}{quote}
GROUP BY {quote}{customer}{quote}
ORDER BY total_spent DESC
LIMIT {min(row_limit, 20)}
""".strip()
    if "declining" in lowered and amount and product and date:
        month_expr = f"strftime('%Y-%m', {quote}{date}{quote})" if connection["dialect"] == "sqlite" else f"to_char(date_trunc('month', {quote}{date}{quote}), 'YYYY-MM')"
        return f"""
WITH monthly AS (
  SELECT {quote}{product}{quote} AS product, {month_expr} AS month, SUM({quote}{amount}{quote}) AS revenue
  FROM {quote}{table}{quote}
  GROUP BY product, month
),
ranked AS (
  SELECT product, month, revenue,
         LAG(revenue) OVER (PARTITION BY product ORDER BY month) AS previous_revenue
  FROM monthly
)
SELECT product, month, ROUND(revenue, 2) AS revenue, ROUND(previous_revenue, 2) AS previous_revenue,
       ROUND(revenue - previous_revenue, 2) AS revenue_change
FROM ranked
WHERE previous_revenue IS NOT NULL AND revenue < previous_revenue
ORDER BY revenue_change ASC
LIMIT {min(row_limit, 50)}
""".strip()
    if product and amount:
        return f"""
SELECT {quote}{product}{quote} AS product, ROUND(SUM({quote}{amount}{quote}), 2) AS revenue
FROM {quote}{table}{quote}
GROUP BY {quote}{product}{quote}
ORDER BY revenue DESC
LIMIT {min(row_limit, 25)}
""".strip()
    return f'SELECT * FROM {quote}{table}{quote} LIMIT {min(row_limit, 50)}'


def is_row_count_question(lowered_question: str) -> bool:
    return bool(
        re.search(r"\b(how many|count|number of)\b", lowered_question)
        and re.search(r"\b(rows|records|entries|items)\b", lowered_question)
    )


def is_simple_table_lookup(lowered_question: str) -> bool:
    return bool(re.search(r"\b(show|list|display|get|select)\b", lowered_question) and re.search(r"\b(rows|records|entries)\b", lowered_question))


def build_filter_sql(
    connection: dict[str, Any],
    table: str,
    columns: list[dict[str, Any]],
    question: str,
    row_limit: int,
) -> str | None:
    column_names = [column["name"] for column in columns]
    filter_request = extract_numeric_filter(columns, question)
    if not filter_request:
        filter_request = extract_text_filter(column_names, question)
    if not filter_request:
        return None

    quote = '"' if connection["dialect"] == "sqlite" else '"'
    filter_columns = filter_request["columns"]
    operator = filter_request["operator"]
    value = filter_request["value"]

    if filter_request["kind"] == "numeric":
        predicates = [numeric_predicate(quote, column, operator, value) for column in filter_columns]
    else:
        predicates = [text_predicate(quote, column, operator, value) for column in filter_columns]

    joiner = " OR " if len(predicates) > 1 else ""
    predicate = joiner.join(f"({predicate})" for predicate in predicates) if len(predicates) > 1 else predicates[0]
    return f"SELECT * FROM {quote}{table}{quote} WHERE {predicate} LIMIT {min(row_limit, 500)}"


def text_predicate(quote: str, column: str, operator: str, value: str) -> str:
    expression = f"LOWER(CAST({quote}{column}{quote} AS TEXT))"
    if operator == "ends":
        pattern = f"%{value}"
        return f"{expression} LIKE LOWER('{escape_sql_literal(pattern)}')"
    if operator == "starts":
        pattern = f"{value}%"
        return f"{expression} LIKE LOWER('{escape_sql_literal(pattern)}')"
    if operator == "contains":
        pattern = f"%{value}%"
        return f"{expression} LIKE LOWER('{escape_sql_literal(pattern)}')"
    if operator == "not_equals":
        return f"{expression} <> LOWER('{escape_sql_literal(value)}')"
    return f"{expression} = LOWER('{escape_sql_literal(value)}')"


def numeric_predicate(quote: str, column: str, operator: str, value: str) -> str:
    expression = f"{quote}{column}{quote}"
    if operator == "greater":
        return f"{expression} > {value}"
    if operator == "greater_equal":
        return f"{expression} >= {value}"
    if operator == "less":
        return f"{expression} < {value}"
    if operator == "less_equal":
        return f"{expression} <= {value}"
    if operator == "between":
        low, high = value.split(",", 1)
        return f"{expression} BETWEEN {low} AND {high}"
    if operator == "not_equals":
        return f"{expression} <> {value}"
    return f"{expression} = {value}"


def extract_text_filter(columns: list[str], question: str) -> dict[str, Any] | None:
    value_pattern = r"(?:'([^']+)'|\"([^\"]+)\"|`([^`]+)`|(?:a|an|the)\s+([^\s,?]+)|([^\s,?]+))"
    patterns = [
        ("ends", rf"(?P<field>.+?)\s+(?:ends?|ending)\s+(?:in|with)\s+{value_pattern}"),
        ("starts", rf"(?P<field>.+?)\s+(?:starts?|beginning|begins?)\s+with\s+{value_pattern}"),
        ("contains", rf"(?P<field>.+?)\s+(?:contains?|includes?|has|have)\s+{value_pattern}"),
        ("not_equals", rf"(?P<field>.+?)\s+(?:is\s+not|does\s+not\s+equal|not\s+equal\s+to|!=|<>)\s+{value_pattern}"),
        ("equals", rf"(?P<field>.+?)\s+(?:is|equals?|equal\s+to|=)\s+{value_pattern}"),
    ]
    normalized_question = normalize_phrase(question)
    for operator, pattern in patterns:
        match = re.search(pattern, normalized_question, flags=re.I)
        if match:
            filter_columns = choose_filter_columns(columns, match.group("field"))
            value = clean_filter_value(next((group for group in match.groups()[1:] if group), ""))
            if filter_columns and value:
                return {"kind": "text", "columns": filter_columns, "operator": operator, "value": value}
    return None


def extract_numeric_filter(columns: list[dict[str, Any]], question: str) -> dict[str, Any] | None:
    numeric_columns = [column["name"] for column in columns if is_numeric_column(column)]
    if not numeric_columns:
        return None
    number = r"(-?\d+(?:\.\d+)?)"
    patterns = [
        ("between", rf"(?P<field>.+?)\s+between\s+{number}\s+and\s+{number}"),
        ("greater_equal", rf"(?P<field>.+?)\s+(?:at\s+least|greater\s+than\s+or\s+equal\s+to|more\s+than\s+or\s+equal\s+to|>=)\s+{number}"),
        ("less_equal", rf"(?P<field>.+?)\s+(?:at\s+most|less\s+than\s+or\s+equal\s+to|no\s+more\s+than|<=)\s+{number}"),
        ("greater", rf"(?P<field>.+?)\s+(?:greater\s+than|more\s+than|over|above|>)\s+{number}"),
        ("less", rf"(?P<field>.+?)\s+(?:less\s+than|under|below|<)\s+{number}"),
        ("not_equals", rf"(?P<field>.+?)\s+(?:is\s+not|does\s+not\s+equal|not\s+equal\s+to|!=|<>)\s+{number}"),
        ("equals", rf"(?P<field>.+?)\s+(?:is|equals?|equal\s+to|=)\s+{number}"),
    ]
    normalized_question = normalize_phrase(question)
    for operator, pattern in patterns:
        match = re.search(pattern, normalized_question, flags=re.I)
        if match:
            filter_columns = choose_filter_columns(numeric_columns, match.group("field"))
            if not filter_columns:
                continue
            numbers = [group for group in match.groups()[1:] if group is not None]
            value = ",".join(numbers) if operator == "between" else numbers[-1]
            return {"kind": "numeric", "columns": filter_columns, "operator": operator, "value": value}
    return None


def choose_filter_columns(columns: list[str], phrase: str) -> list[str]:
    normalized = normalize_phrase(phrase)
    matches = []
    for column in columns:
        for alias in column_aliases(column):
            pattern = rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])"
            for match in re.finditer(pattern, normalized):
                matches.append((match.start(), len(alias), alias, column))
    if not matches:
        return []
    matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
    best_position, _, best_alias, best_column = matches[0]
    group = semantic_group(best_column, best_alias)
    if group:
        grouped = [column for column in columns if semantic_group(column, "") == group]
        if grouped:
            return grouped
    return [column for position, _, _, column in matches if position == best_position] or [best_column]


def column_aliases(column: str) -> set[str]:
    normalized = normalize_phrase(column)
    compact = normalized.replace(" ", "")
    aliases = {normalized, compact}
    if normalized.endswith("s"):
        aliases.add(normalized[:-1])
    if "email" in normalized:
        aliases.update({"email", "emails", "email address", "email addresses"})
    if "phone" in normalized:
        aliases.update({"phone", "phones", "phone number", "phone numbers"})
    if "first name" in normalized:
        aliases.update({"first name", "firstname"})
    if "last name" in normalized:
        aliases.update({"last name", "lastname", "surname"})
    if "customer" in normalized:
        aliases.update({"customer id", "customer identifier"})
    if "subscription" in normalized and "date" in normalized:
        aliases.update({"subscription date", "subscribed date"})
    return {alias for alias in aliases if alias}


def semantic_group(column: str, alias: str) -> str | None:
    normalized = normalize_phrase(column)
    if "phone" in normalized or alias in {"phone", "phones", "phone number", "phone numbers"}:
        return "phone"
    if "email" in normalized or alias in {"email", "emails", "email address", "email addresses"}:
        return "email"
    return None


def is_numeric_column(column: dict[str, Any]) -> bool:
    column_type = str(column.get("type", "")).lower()
    return any(token in column_type for token in ("int", "real", "float", "double", "numeric", "decimal"))


def normalize_phrase(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9_.]+", " ", value.lower().replace("_", " "))).strip()


def clean_filter_value(value: str) -> str:
    cleaned = value.strip().strip("'\"`")
    cleaned = re.sub(r"^(?:a|an|the)\s+", "", cleaned, flags=re.I).strip()
    return cleaned.rstrip("?!")


def escape_sql_literal(value: str) -> str:
    return value.replace("'", "''")


def choose_table_for_question(connection: dict[str, Any], question: str) -> str | None:
    lowered = question.lower()
    table_names = [table["name"] for table in connection["schema"]]
    for table_name in table_names:
        table_lower = table_name.lower()
        if re.search(rf"\b{re.escape(table_lower)}\b", lowered):
            return table_name
        spaced = table_lower.replace("_", " ")
        if spaced != table_lower and re.search(rf"\b{re.escape(spaced)}\b", lowered):
            return table_name
    if len(table_names) == 1:
        return table_names[0]
    return None


def choose_column(columns: list[str], hints: list[str]) -> str | None:
    for hint in hints:
        for column in columns:
            if hint in column.lower():
                return column
    return None


def validate_select_sql(sql: str, connection: dict[str, Any], safe_mode: bool = True) -> None:
    clean_sql = sql.strip()
    if not clean_sql:
        raise ValueError("SQL cannot be empty.")
    if re.search(r"(--|/\*|\*/)", clean_sql):
        raise ValueError("SQL comments are not allowed in generated queries.")
    if ";" in clean_sql.rstrip(";"):
        raise ValueError("Only one SQL statement is allowed.")
    statements = sqlglot.parse(clean_sql, read=connection["dialect"])
    if len(statements) != 1 or statements[0] is None:
        raise ValueError("Only one SQL statement is allowed.")
    parsed = statements[0]
    if safe_mode and parsed.key.upper() != "SELECT":
        raise ValueError("Only SELECT queries are allowed.")
    forbidden = re.compile(
        r"\b(drop|delete|update|insert|alter|pragma|attach|detach|replace|create|truncate|copy|grant|revoke|merge|call|execute|exec|vacuum|analyze|load_extension)\b",
        re.I,
    )
    if safe_mode and forbidden.search(clean_sql):
        raise ValueError("Unsafe SQL keyword detected.")
    known_tables = {table["name"] for table in connection["schema"]}
    referenced_tables = {table.name for table in parsed.find_all(sqlglot.expressions.Table)}
    cte_names = {cte.alias_or_name for cte in parsed.find_all(sqlglot.expressions.CTE)}
    if referenced_tables and not referenced_tables.issubset(known_tables | cte_names):
        raise ValueError("Query can only read from connected database tables in the visible schema.")


def run_sql(connection: dict[str, Any], sql: str, row_limit: int, timeout_seconds: int) -> list[dict[str, Any]]:
    engine = create_engine(connection["db_url"])
    try:
        with engine.connect() as db:
            if connection["dialect"] == "sqlite":
                raw = db.connection.driver_connection
                raw.set_authorizer(sqlite_authorizer)
                started = time.monotonic()
                raw.set_progress_handler(lambda: 1 if time.monotonic() - started > timeout_seconds else 0, 1000)
            elif connection["dialect"] == "postgres":
                db.execute(text(f"SET LOCAL statement_timeout = {timeout_seconds * 1000}"))
            result = db.execute(text(sql))
            rows = result.mappings().fetchmany(row_limit)
            return [dict(row) for row in rows]
    finally:
        engine.dispose()


def sqlite_authorizer(action: int, arg1: str | None, arg2: str | None, dbname: str | None, source: str | None) -> int:
    allowed = {
        sqlite3.SQLITE_SELECT,
        sqlite3.SQLITE_READ,
        sqlite3.SQLITE_FUNCTION,
    }
    return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY


def correct_sql(
    connection: dict[str, Any],
    question: str,
    failed_sql: str,
    error: str,
    llm_model: str,
    row_limit: int,
    enable_chart: bool = False,
) -> dict[str, str]:
    try:
        prompt = build_sql_prompt(
            connection,
            question,
            error=error,
            failed_sql=failed_sql,
            row_limit=row_limit,
            enable_chart=enable_chart,
        )
        response = httpx.post(
            f"{OLLAMA_URL}/api/chat",
            json={
                "model": llm_model,
                "stream": False,
                "keep_alive": OLLAMA_KEEP_ALIVE,
                "messages": [{"role": "user", "content": prompt}],
                "options": {
                    "temperature": 0,
                    "num_ctx": 4096,
                    "num_predict": 350,
                    "top_k": 10,
                    "top_p": 0.8,
                },
            },
            timeout=75,
        )
        response.raise_for_status()
        return parse_ai_json(response.json()["message"]["content"])
    except Exception:
        sql = generate_sql_fallback(connection, question, row_limit)
        return {
            "sql": sql,
            "explanation": "Corrected with the fallback SQL generator after the model response failed.",
            "chart_type": infer_chart_type_from_sql(sql),
            "rewritten_question": question,
            "steps": ["Review failed SQL", "Regenerate a safe fallback query", "Run corrected query"],
        }


def explain_result(question: str, rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "The query ran successfully, but no matching rows were found."
    return f"Returned {len(rows)} row{'s' if len(rows) != 1 else ''} for: {question}"


def explain_query(sql: str) -> str:
    upper = sql.upper()
    pieces = []
    if "JOIN" in upper:
        pieces.append("joins related tables")
    if "GROUP BY" in upper:
        pieces.append("groups records")
    if "SUM(" in upper or "COUNT(" in upper or "AVG(" in upper:
        pieces.append("calculates aggregates")
    if "ORDER BY" in upper:
        pieces.append("sorts the result")
    if "LIMIT" in upper:
        pieces.append("limits the output")
    return "This read-only query " + (", ".join(pieces) if pieces else "returns matching rows") + "."


def optimize_query_note(sql: str) -> str:
    if "JOIN" in sql.upper():
        return "For production use, index join keys and filter columns used by this query."
    if "GROUP BY" in sql.upper() or "ORDER BY" in sql.upper():
        return "For larger databases, add indexes on grouping, filtering, and sorting columns."
    return "This query is already simple; keep selected columns narrow for larger datasets."


def suggest_follow_up(question: str, schema: list[dict[str, Any]]) -> str:
    names = [column["name"].lower() for table in schema for column in table["columns"]]
    if any("customer" in name for name in names):
        return "Which customers changed the most over time?"
    if any("product" in name for name in names):
        return "Which products are driving the largest share of the result?"
    if len(schema) > 1:
        return "How does this change when joined with another table?"
    return "How has this changed over time?"


def build_followup_question(connection: dict[str, Any], question: str) -> str:
    last_query = connection.get("last_query")
    if not last_query:
        return question
    if re.search(r"\b(now|only|filter|instead|same|previous|last result|those|them)\b", question, re.I):
        return (
            f"Previous question: {last_query['question']}\n"
            f"Previous SQL: {last_query['sql']}\n"
            f"Follow-up request: {question}\n"
            "Rewrite the follow-up into a standalone SQL request."
        )
    return question


def explain_query_plan(connection: dict[str, Any], sql: str) -> dict[str, Any]:
    engine = None
    try:
        engine = create_engine(connection["db_url"])
        with engine.connect() as db:
            if connection["dialect"] == "sqlite":
                rows = db.execute(text(f"EXPLAIN QUERY PLAN {sql}")).fetchall()
                details = [str(row[-1]) for row in rows]
                full_scan = any("SCAN" in detail.upper() and "USING INDEX" not in detail.upper() for detail in details)
                return {
                    "estimated_cost": "unknown",
                    "rows_scanned": "unknown",
                    "warnings": ["This query may scan an entire table."] if full_scan else [],
                    "details": details,
                }
            rows = db.execute(text(f"EXPLAIN {sql}")).fetchall()
            details = [str(row[0]) for row in rows]
            warnings = ["This query may scan a large table."] if any("Seq Scan" in detail for detail in details) else []
            return {"estimated_cost": "see plan", "rows_scanned": "see plan", "warnings": warnings, "details": details}
    except Exception as exc:
        return {"estimated_cost": "unknown", "rows_scanned": "unknown", "warnings": [str(exc)], "details": []}
    finally:
        if engine is not None:
            engine.dispose()


def select_tables_fallback(connection: dict[str, Any], question: str) -> list[str]:
    tokens = set(re.findall(r"[a-z0-9_]+", question.lower()))
    scored = []
    for table in connection["schema"]:
        score = 0
        table_tokens = set(re.findall(r"[a-z0-9_]+", table["name"].lower()))
        column_tokens = {token for column in table["columns"] for token in re.findall(r"[a-z0-9_]+", column["name"].lower())}
        score += len(tokens & table_tokens) * 3
        score += len(tokens & column_tokens)
        scored.append((score, table["name"]))
    scored.sort(reverse=True)
    selected = [name for score, name in scored if score > 0]
    return selected[:5] or [connection["schema"][0]["name"]]


def select_tables_with_ollama(connection: dict[str, Any], question: str, llm_model: str) -> list[str]:
    tables = [{"name": table["name"], "columns": [column["name"] for column in table["columns"]]} for table in connection["schema"]]
    prompt = f"""
Choose the database tables needed to answer the question.
Return only JSON shaped like {{"tables":["table_name"],"reason":"short reason"}}.

Tables:
{json.dumps(tables)}

Question:
{question}
""".strip()
    response = httpx.post(
        f"{OLLAMA_URL}/api/chat",
        json={
            "model": llm_model,
            "stream": False,
            "keep_alive": OLLAMA_KEEP_ALIVE,
            "messages": [{"role": "user", "content": prompt}],
            "options": {"temperature": 0, "num_predict": 200},
        },
        timeout=45,
    )
    response.raise_for_status()
    content = response.json()["message"]["content"]
    match = re.search(r"\{.*\}", content, flags=re.S)
    parsed = json.loads(match.group(0) if match else content)
    tables = parsed.get("tables", [])
    if not isinstance(tables, list):
        return []
    return [str(table) for table in tables]


def normalize_chart_type(chart_type: Any, rows: list[dict[str, Any]]) -> str:
    if is_scalar_result(rows):
        return "table"
    value = str(chart_type or "").lower().strip()
    if value in {"bar", "line", "pie", "scatter", "table"}:
        return value
    if rows:
        return infer_chart_type_from_rows(rows)
    return "table"


def infer_chart_type_from_rows(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "table"
    if is_scalar_result(rows):
        return "table"
    columns = list(rows[0].keys())
    numeric_count = sum(1 for column in columns if isinstance(rows[0].get(column), (int, float)))
    if any(re.search(r"month|date|week|year", column, re.I) for column in columns):
        return "line"
    if numeric_count >= 2:
        return "scatter"
    if numeric_count == 1 and 2 <= len(rows) <= 12:
        return "bar"
    return "table"


def infer_chart_type_from_sql(sql: str) -> str:
    if re.search(r"count\s*\(\s*\*\s*\)|\bas\s+row_count\b", sql, re.I):
        return "table"
    if re.search(r"month|date_trunc|strftime", sql, re.I):
        return "line"
    if re.search(r"group by", sql, re.I):
        return "bar"
    return "table"


def is_scalar_result(rows: list[dict[str, Any]]) -> bool:
    return len(rows) == 1 and len(rows[0]) == 1


def normalize_sql(sql: str) -> str:
    return re.sub(r"\s+", " ", sql.lower()).strip()


def sample_eval_cases(connection: dict[str, Any]) -> list[dict[str, Any]]:
    first_table = connection["schema"][0]
    table = first_table["name"]
    columns = [column["name"] for column in first_table["columns"]]
    amount = choose_column(columns, ["sales", "revenue", "amount", "total", "price", "spend"])
    customer = choose_column(columns, ["customer", "client", "buyer", "account"])
    product = choose_column(columns, ["product", "item", "sku", "category"])
    date = choose_column(columns, ["date", "month", "created", "order", "timestamp"])
    cases = [
        {
            "question": f"Show the first 20 rows from {table}",
            "expected_sql": f"SELECT * FROM {table} LIMIT 20",
            "expected_fragments": ["select", f"from {table.lower()}", "limit"],
        },
        {
            "question": f"How many rows are in {table}?",
            "expected_sql": f"SELECT COUNT(*) FROM {table}",
            "expected_fragments": ["count", f"from {table.lower()}"],
        },
    ]
    if amount:
        cases.append(
            {
                "question": f"What is the total {amount}?",
                "expected_sql": f"SELECT SUM({amount}) FROM {table}",
                "expected_fragments": ["sum", amount.lower(), f"from {table.lower()}"],
            }
        )
    if customer and amount:
        cases.append(
            {
                "question": "Which customers spent the most?",
                "expected_sql": f"SELECT {customer}, SUM({amount}) FROM {table} GROUP BY {customer} ORDER BY SUM({amount}) DESC",
                "expected_fragments": [customer.lower(), "sum", amount.lower(), "group by", "order by"],
            }
        )
    if product and amount:
        cases.append(
            {
                "question": "Show revenue by product",
                "expected_sql": f"SELECT {product}, SUM({amount}) FROM {table} GROUP BY {product}",
                "expected_fragments": [product.lower(), "sum", amount.lower(), "group by"],
            }
        )
    if date and amount:
        cases.append(
            {
                "question": "Show total sales by month",
                "expected_sql": f"SELECT month({date}), SUM({amount}) FROM {table} GROUP BY month",
                "expected_fragments": ["sum", amount.lower(), date.lower(), "group by"],
            }
        )
    if product and date and amount:
        cases.append(
            {
                "question": "Find products with declining revenue",
                "expected_sql": "Use monthly product revenue with LAG and filter negative changes",
                "expected_fragments": [product.lower(), amount.lower(), "lag"],
            }
        )
    for column in columns[:8]:
        cases.append(
            {
                "question": f"Show the most common values for {column}",
                "expected_sql": f"SELECT {column}, COUNT(*) FROM {table} GROUP BY {column} ORDER BY COUNT(*) DESC",
                "expected_fragments": [column.lower(), "count", "group by", "order by"],
            }
        )
    return cases[:20]
