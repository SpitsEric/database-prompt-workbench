# Database Prompt Workbench

AI-assisted SQL exploration for real databases. Connect SQLite or PostgreSQL, ask a question in plain English, let a local open-source LLM generate SQL, validate it, run it safely, and inspect the result as a direct answer or table. Charts are optional and only generated when the chart toggle is enabled.

This project is designed as a practical natural-language-to-SQL workbench, with production-minded features such as schema scoping, safe query mode, query timeouts, query-plan warnings, follow-up context, and an accuracy dashboard.

## Highlights

- Connect to SQLite by file path
- Connect to PostgreSQL by SQLAlchemy URL
- Upload a CSV as a quick local SQLite demo
- Ask database questions in natural language
- Generate SQL with a free local LLM through Ollama
- Validate generated SQL before execution
- Block destructive statements such as `DROP`, `DELETE`, `UPDATE`, `INSERT`, and `ALTER`
- Configure row limits and query timeouts
- Inspect generated SQL, explanation, scalar answers, and table results
- Enable charts only when visual output is useful
- Auto-fix failed SQL by sending the error and schema back to the model
- Preserve follow-up context for prompts like "only show top 5"
- Run sample evaluations and view pass/fail accuracy

## Next-Level Features

### Smart Table Selection

Before generating SQL, the app can recommend which tables are relevant to the prompt. Users can confirm or edit the selected tables, which helps prevent noisy joins and improves SQL accuracy on larger schemas.

### Context Layer

The app lets users add semantic context that does not exist in the raw schema:

- Column descriptions
- Business definitions
- Sample values

Example:

```text
active_user: user with at least one login in the last 30 days
```

This helps the LLM understand business meaning, not just table and column names.

### Structured AI Output

The backend asks the model to return structured JSON:

```json
{
  "sql": "SELECT ...",
  "explanation": "short explanation",
  "chart_type": "bar",
  "rewritten_question": "clearer version of the user request",
  "steps": ["identify relevant tables", "aggregate revenue", "sort results"]
}
```

Structured output makes responses easier to validate, display, repair, and test.

Chart generation is opt-in. When charts are disabled, the backend forces `chart_type` to `table` even if the model suggests a chart.

### Query Plan Awareness

After SQL generation, the app can show query-plan details and warnings such as:

```text
This query may scan an entire table.
```

SQLite uses `EXPLAIN QUERY PLAN`; PostgreSQL uses `EXPLAIN`.

### Multi-Step and Follow-Up Behavior

The response can include a step-by-step plan, and the backend keeps track of the previous query so prompts like these can work:

```text
Now filter to last 3 months
Only show top 5
```

### Accuracy Dashboard

The Evaluation tab runs sample natural-language prompts against the connected database and compares generated SQL with expected SQL fragments.

It shows:

- Question
- Expected SQL pattern
- Generated SQL
- Pass/fail
- Accuracy score

## Tech Stack

### Frontend

- React
- Vite
- Tailwind CSS
- Recharts
- Lucide icons

### Backend

- FastAPI
- SQLAlchemy
- pandas
- SQLite
- PostgreSQL via `psycopg`
- `sqlglot` for SQL parsing and validation
- Ollama HTTP API for local LLM calls

### LLM

Recommended:

- [Ollama](https://ollama.com/)
- [SQLCoder](https://ollama.com/library/sqlcoder)

SQLCoder is a text-to-SQL model available through Ollama. The app also lets you choose any locally installed Ollama model from the UI, such as `gemma3:1b`, `gemma3:4b`, or `llama3.1:8b`.

## Architecture

```mermaid
flowchart LR
  User["User prompt"] --> UI["React workbench"]
  UI --> API["FastAPI backend"]
  API --> Schema["Schema + context layer"]
  API --> LLM["Ollama local LLM"]
  LLM --> JSON["Structured JSON response"]
  JSON --> Validator["SQL safety validator"]
  Validator --> DB["SQLite / PostgreSQL"]
  DB --> Results["Rows + query plan"]
  Results --> UI
```

## Getting Started

### 1. Clone the Repository

```bash
git clone <your-repo-url>
cd ai-sql-data-explorer-natural-language
```

### 2. Install Ollama

Install Ollama from:

[https://ollama.com/](https://ollama.com/)

Pull the recommended SQL model:

```bash
ollama pull sqlcoder
```

Optional faster models:

```bash
ollama pull gemma3:1b
ollama pull gemma3:4b
```

### 3. Install Frontend Dependencies

```bash
npm install
```

### 4. Install Backend Dependencies

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r backend\requirements.txt
```

macOS/Linux:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
```

### 5. Start the Backend

Windows PowerShell:

```powershell
.\.venv\Scripts\python -m uvicorn backend.app.main:app --reload --port 8000
```

macOS/Linux:

```bash
python -m uvicorn backend.app.main:app --reload --port 8000
```

### 6. Start the Frontend

```bash
npm run dev -- --port 5173
```

Open:

```text
http://127.0.0.1:5173
```

## Environment Variables

The backend uses these optional variables:

```bash
OLLAMA_URL=http://127.0.0.1:11434
OLLAMA_MODEL=sqlcoder
OLLAMA_KEEP_ALIVE=30m
```

On Windows PowerShell:

```powershell
$env:OLLAMA_URL="http://127.0.0.1:11434"
$env:OLLAMA_MODEL="sqlcoder"
$env:OLLAMA_KEEP_ALIVE="30m"
```

## Database Connections

### SQLite

Use a local SQLite file path:

```text
C:\Users\you\data\analytics.sqlite
```

### PostgreSQL

Use a SQLAlchemy connection URL:

```text
postgresql+psycopg://user:password@localhost:5432/database_name
```

## Demo CSV

The repository includes a sample sales CSV:

[sample_data/sales.csv](sample_data/sales.csv)

Upload it with the "Quick demo CSV" button and try:

```text
How many rows are in uploaded_data?
Show the first 20 rows
Show total sales by month
Which customers spent the most?
Find products with declining revenue
Only show top 2
```

## API Overview

| Method | Route | Description |
| --- | --- | --- |
| `GET` | `/health` | Backend health check |
| `GET` | `/llm/status` | Lists local Ollama status and installed models |
| `POST` | `/connect` | Connect SQLite or PostgreSQL |
| `POST` | `/upload` | Upload CSV as a local SQLite database |
| `POST` | `/select-tables` | Recommend relevant tables for a prompt |
| `POST` | `/context` | Save column descriptions and business definitions |
| `POST` | `/query` | Generate, validate, execute, and explain SQL |
| `POST` | `/evaluate` | Run sample prompt-to-SQL evaluation cases |

## Safety Model

The app is designed to run generated SQL defensively:

- Safe query mode defaults to on
- Only `SELECT` and `WITH ... SELECT` style queries are allowed
- Destructive keywords such as `DROP`, `DELETE`, `UPDATE`, `INSERT`, and `ALTER` are blocked
- Multiple statements are blocked
- SQL comments are blocked to reduce prompt-injection and stacked-statement hiding tricks
- Queries are restricted to visible/selected schema tables
- SQLite execution uses an authorizer
- Query row limits are enforced
- Query timeout controls are exposed in the UI

The app follows common SQL injection prevention principles: generated SQL is parsed before execution, users can scope which tables the model can read, SQLite uses a read-only authorizer, and production deployments should still use least-privilege database credentials.

## Tests

Run backend security and behavior tests:

```powershell
.\.venv\Scripts\python -m unittest backend.test_app
```

Run the frontend production build:

```powershell
npm run build
```

This is still a local developer project, not a hardened production gateway. Do not connect it to sensitive production databases without adding authentication, secrets management, audit logging, network controls, and least-privilege database credentials.

## Project Structure

```text
.
├── backend/
│   ├── app/
│   │   └── main.py
│   └── requirements.txt
├── sample_data/
│   └── sales.csv
├── src/
│   ├── main.jsx
│   └── styles.css
├── index.html
├── package.json
├── vite.config.js
└── README.md
```

## Roadmap

- Add saved database connections
- Add authentication and encrypted secret storage
- Add richer PostgreSQL cost parsing from `EXPLAIN (FORMAT JSON)`
- Add downloadable evaluation reports
- Add query history persistence
- Add more chart types and chart customization
- Add support for MySQL and DuckDB
- Add a manual SQL editor with AI explain/optimize actions

## Why This Project Matters

Natural-language-to-SQL apps are easy to demo and hard to make useful. The important work is not just generating SQL; it is giving the model enough context, constraining what it can touch, validating the output, correcting errors, and measuring accuracy.

This project focuses on those production realities.
