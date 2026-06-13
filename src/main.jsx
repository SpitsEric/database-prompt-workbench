import React, { useEffect, useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  Clock3,
  Database,
  FileUp,
  KeyRound,
  Loader2,
  PlugZap,
  Play,
  Search,
  Server,
  ShieldCheck,
  Sparkles,
  Table2,
  TerminalSquare,
} from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import "./styles.css";

const API_BASE = import.meta.env.VITE_API_BASE ?? "http://127.0.0.1:8000";

function cx(...classes) {
  return classes.filter(Boolean).join(" ");
}

function App() {
  const [connection, setConnection] = useState(null);
  const [llmStatus, setLlmStatus] = useState(null);
  const [selectedModel, setSelectedModel] = useState("sqlcoder");
  const [selectedTables, setSelectedTables] = useState([]);
  const [safeMode, setSafeMode] = useState(true);
  const [chartsEnabled, setChartsEnabled] = useState(false);
  const [rowLimit, setRowLimit] = useState(500);
  const [timeoutSeconds, setTimeoutSeconds] = useState(10);
  const [columnDescriptions, setColumnDescriptions] = useState({});
  const [businessDefinitions, setBusinessDefinitions] = useState({});
  const [tableRecommendation, setTableRecommendation] = useState(null);
  const [evaluation, setEvaluation] = useState(null);
  const [dbKind, setDbKind] = useState("sqlite");
  const [connectionName, setConnectionName] = useState("Local database");
  const [sqlitePath, setSqlitePath] = useState("");
  const [postgresUrl, setPostgresUrl] = useState("");
  const [question, setQuestion] = useState("How many rows are in this table?");
  const [result, setResult] = useState(null);
  const [history, setHistory] = useState([]);
  const [loading, setLoading] = useState(false);
  const [evaluating, setEvaluating] = useState(false);
  const [recommendingTables, setRecommendingTables] = useState(false);
  const [savingContext, setSavingContext] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState("");
  const [activeTab, setActiveTab] = useState("results");

  const chartConfig = useMemo(() => pickChartConfig(result?.rows ?? [], result?.chart_type), [result]);

  useEffect(() => {
    fetch(`${API_BASE}/llm/status`)
      .then((response) => response.json())
      .then((status) => {
        setLlmStatus(status);
        setSelectedModel(pickDefaultModel(status));
      })
      .catch(() => setLlmStatus({ available: false, model: "sqlcoder" }));
  }, []);

  useEffect(() => {
    if (!chartsEnabled && activeTab === "chart") {
      setActiveTab("results");
    }
  }, [chartsEnabled, activeTab]);

  async function connectDatabase(event) {
    event.preventDefault();
    setConnecting(true);
    setError("");

    try {
      const response = await fetch(`${API_BASE}/connect`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: connectionName,
          kind: dbKind,
          sqlite_path: sqlitePath,
          postgres_url: postgresUrl,
        }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Connection failed");
      activateConnection(data);
    } catch (err) {
      setError(err.message);
    } finally {
      setConnecting(false);
    }
  }

  async function uploadCsv(event) {
    const file = event.target.files?.[0];
    if (!file) return;

    setUploading(true);
    setError("");
    const form = new FormData();
    form.append("file", file);

    try {
      const response = await fetch(`${API_BASE}/upload`, {
        method: "POST",
        body: form,
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Upload failed");
      activateConnection(data);
    } catch (err) {
      setError(err.message);
    } finally {
      setUploading(false);
    }
  }

  function activateConnection(data) {
    setConnection(data);
    setSelectedTables(data.schema.map((table) => table.name));
    setColumnDescriptions(data.context?.column_descriptions ?? {});
    setBusinessDefinitions(data.context?.business_definitions ?? {});
    setTableRecommendation(null);
    setResult(null);
    setHistory([]);
    setEvaluation(null);
    setActiveTab("schema");
  }

  async function runQuestion(nextQuestion = question) {
    if (!connection?.connection_id || !nextQuestion.trim()) return;

    setLoading(true);
    setError("");
    setQuestion(nextQuestion);

    try {
      const response = await fetch(`${API_BASE}/query`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          connection_id: connection.connection_id,
          question: nextQuestion,
          llm_model: selectedModel,
          allowed_tables: selectedTables,
          safe_mode: safeMode,
          enable_chart: chartsEnabled,
          row_limit: Number(rowLimit),
          timeout_seconds: Number(timeoutSeconds),
        }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Query failed");
      setResult(data);
      setHistory((items) => [data, ...items].slice(0, 12));
      setActiveTab("results");
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  async function recommendTables() {
    if (!connection?.connection_id || !question.trim()) return;
    setRecommendingTables(true);
    setError("");
    try {
      const response = await fetch(`${API_BASE}/select-tables`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          connection_id: connection.connection_id,
          question,
          llm_model: selectedModel,
        }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Table selection failed");
      setTableRecommendation(data);
      setSelectedTables(data.tables);
      setActiveTab("schema");
    } catch (err) {
      setError(err.message);
    } finally {
      setRecommendingTables(false);
    }
  }

  async function saveContext() {
    if (!connection?.connection_id) return;
    setSavingContext(true);
    setError("");
    try {
      const response = await fetch(`${API_BASE}/context`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          connection_id: connection.connection_id,
          column_descriptions: columnDescriptions,
          business_definitions: businessDefinitions,
        }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Context save failed");
      setConnection(data);
    } catch (err) {
      setError(err.message);
    } finally {
      setSavingContext(false);
    }
  }

  async function runEvaluation() {
    if (!connection?.connection_id) return;
    setEvaluating(true);
    setError("");

    try {
      const response = await fetch(`${API_BASE}/evaluate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          connection_id: connection.connection_id,
          llm_model: selectedModel,
          allowed_tables: selectedTables,
          safe_mode: safeMode,
        }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Evaluation failed");
      setEvaluation(data);
      setActiveTab("eval");
    } catch (err) {
      setError(err.message);
    } finally {
      setEvaluating(false);
    }
  }

  const examples = [
    "How many rows are in this table?",
    "Show the first 20 rows",
    "What columns are available?",
    "Summarize this table",
  ];

  return (
    <main className="min-h-screen bg-zinc-50 text-zinc-950">
      <header className="border-b border-zinc-200 bg-white">
        <div className="mx-auto flex max-w-7xl flex-col gap-5 px-6 py-5 lg:flex-row lg:items-center lg:justify-between">
          <div className="flex items-center gap-3">
            <span className="grid h-10 w-10 place-items-center rounded-lg bg-teal-600 text-white">
              <TerminalSquare size={21} />
            </span>
            <div>
              <h1 className="text-2xl font-semibold tracking-normal">Database Prompt Workbench</h1>
              <p className="text-sm text-zinc-600">Connect a database, ask a question, review safe SQL, then run it.</p>
            </div>
          </div>
          <LlmBadge status={llmStatus} selectedModel={selectedModel} onModelChange={setSelectedModel} />
        </div>
      </header>

      <section className="mx-auto grid max-w-7xl gap-6 px-6 py-6 lg:grid-cols-[340px_1fr]">
        <aside className="space-y-4">
          <Panel title="Connect" icon={<PlugZap size={18} />}>
            <form className="space-y-3" onSubmit={connectDatabase}>
              <label className="block text-sm font-medium text-zinc-700">
                Connection name
                <input
                  value={connectionName}
                  onChange={(event) => setConnectionName(event.target.value)}
                  className="mt-1 h-10 w-full rounded-md border border-zinc-300 px-3 text-sm outline-none focus:border-teal-600 focus:ring-2 focus:ring-teal-100"
                />
              </label>
              <div className="grid grid-cols-2 gap-2 rounded-md bg-zinc-100 p-1">
                <button
                  type="button"
                  onClick={() => setDbKind("sqlite")}
                  className={cx("rounded px-3 py-2 text-sm font-medium", dbKind === "sqlite" ? "bg-white shadow-sm" : "text-zinc-600")}
                >
                  SQLite
                </button>
                <button
                  type="button"
                  onClick={() => setDbKind("postgres")}
                  className={cx("rounded px-3 py-2 text-sm font-medium", dbKind === "postgres" ? "bg-white shadow-sm" : "text-zinc-600")}
                >
                  Postgres
                </button>
              </div>

              {dbKind === "sqlite" ? (
                <label className="block text-sm font-medium text-zinc-700">
                  SQLite file path
                  <input
                    value={sqlitePath}
                    onChange={(event) => setSqlitePath(event.target.value)}
                    placeholder="C:\\data\\app.sqlite"
                    className="mt-1 h-10 w-full rounded-md border border-zinc-300 px-3 text-sm outline-none focus:border-teal-600 focus:ring-2 focus:ring-teal-100"
                  />
                </label>
              ) : (
                <label className="block text-sm font-medium text-zinc-700">
                  PostgreSQL URL
                  <input
                    value={postgresUrl}
                    onChange={(event) => setPostgresUrl(event.target.value)}
                    placeholder="postgresql+psycopg://user:pass@localhost:5432/db"
                    type="password"
                    className="mt-1 h-10 w-full rounded-md border border-zinc-300 px-3 text-sm outline-none focus:border-teal-600 focus:ring-2 focus:ring-teal-100"
                  />
                </label>
              )}

              <button
                type="submit"
                disabled={connecting}
                className="inline-flex h-10 w-full items-center justify-center gap-2 rounded-md bg-teal-600 px-4 text-sm font-medium text-white transition hover:bg-teal-700 disabled:cursor-not-allowed disabled:bg-zinc-300"
              >
                {connecting ? <Loader2 className="animate-spin" size={18} /> : <Server size={18} />}
                Connect database
              </button>
            </form>

            <div className="mt-4 border-t border-zinc-200 pt-4">
              <label className="inline-flex w-full cursor-pointer items-center justify-center gap-2 rounded-md border border-zinc-300 bg-white px-4 py-2.5 text-sm font-medium text-zinc-800 transition hover:border-zinc-500">
                {uploading ? <Loader2 className="animate-spin" size={18} /> : <FileUp size={18} />}
                Quick demo CSV
                <input type="file" accept=".csv,text/csv" onChange={uploadCsv} className="sr-only" />
              </label>
            </div>
          </Panel>

          <Panel title="Connection" icon={<Database size={18} />}>
            {connection ? (
              <div className="space-y-3">
                <div>
                  <p className="font-medium">{connection.name}</p>
                  <p className="text-sm text-zinc-600">
                    {connection.table_count} table{connection.table_count === 1 ? "" : "s"} - {connection.dialect}
                  </p>
                </div>
                <div className="flex items-center gap-2 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">
                  <ShieldCheck size={16} />
                  SELECT-only query execution
                </div>
                <div className="space-y-2 rounded-md border border-zinc-200 p-3">
                  <label className="flex items-center justify-between gap-3 text-sm">
                    <span className="font-medium">Safe query mode</span>
                    <input type="checkbox" checked={safeMode} onChange={(event) => setSafeMode(event.target.checked)} />
                  </label>
                  <label className="flex items-center justify-between gap-3 text-sm">
                    <span>
                      <span className="block font-medium">Enable charts</span>
                      <span className="block text-xs text-zinc-500">Off keeps responses focused on SQL and tables.</span>
                    </span>
                    <input type="checkbox" checked={chartsEnabled} onChange={(event) => setChartsEnabled(event.target.checked)} />
                  </label>
                  <label className="block text-sm font-medium text-zinc-700">
                    Row limit
                    <input
                      type="number"
                      min="1"
                      max="500"
                      value={rowLimit}
                      onChange={(event) => setRowLimit(event.target.value)}
                      className="mt-1 h-9 w-full rounded-md border border-zinc-300 px-2 text-sm"
                    />
                  </label>
                  <label className="block text-sm font-medium text-zinc-700">
                    Timeout seconds
                    <input
                      type="number"
                      min="1"
                      max="60"
                      value={timeoutSeconds}
                      onChange={(event) => setTimeoutSeconds(event.target.value)}
                      className="mt-1 h-9 w-full rounded-md border border-zinc-300 px-2 text-sm"
                    />
                  </label>
                </div>
              </div>
            ) : (
              <p className="text-sm text-zinc-600">Connect SQLite/Postgres or upload a CSV demo file.</p>
            )}
          </Panel>

          <Panel title="History" icon={<Clock3 size={18} />}>
            {history.length ? (
              <div className="space-y-2">
                {history.map((item) => (
                  <button
                    key={item.history_id}
                    onClick={() => {
                      setResult(item);
                      setQuestion(item.question);
                      setActiveTab("results");
                    }}
                    className="w-full rounded-md border border-zinc-200 bg-white px-3 py-2 text-left text-sm transition hover:border-zinc-400"
                  >
                    <span className="line-clamp-2 font-medium">{item.question}</span>
                    <span className="mt-1 block text-xs text-zinc-500">{item.rows.length} rows</span>
                  </button>
                ))}
              </div>
            ) : (
              <EmptyLine text="Queries will appear here." />
            )}
          </Panel>
        </aside>

        <div className="space-y-5">
          <section className="rounded-lg border border-zinc-200 bg-white p-4 shadow-sm">
            <div className="flex flex-col gap-3 lg:flex-row">
              <div className="relative flex-1">
                <Search className="absolute left-3 top-3 text-zinc-400" size={18} />
                <input
                  value={question}
                  onChange={(event) => setQuestion(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") runQuestion();
                  }}
                  placeholder="Ask a question about the connected database"
                  className="h-11 w-full rounded-md border border-zinc-300 bg-white pl-10 pr-3 text-sm outline-none transition focus:border-teal-600 focus:ring-2 focus:ring-teal-100"
                />
              </div>
              <button
                onClick={() => runQuestion()}
                disabled={!connection || loading}
                className="inline-flex h-11 items-center justify-center gap-2 rounded-md bg-zinc-950 px-4 text-sm font-medium text-white transition hover:bg-zinc-800 disabled:cursor-not-allowed disabled:bg-zinc-300"
              >
                {loading ? <Loader2 className="animate-spin" size={18} /> : <Play size={18} />}
                Generate & run
              </button>
              <button
                onClick={recommendTables}
                disabled={!connection || recommendingTables}
                className="inline-flex h-11 items-center justify-center gap-2 rounded-md border border-zinc-300 bg-white px-4 text-sm font-medium text-zinc-800 transition hover:border-zinc-500 disabled:cursor-not-allowed disabled:text-zinc-400"
              >
                {recommendingTables ? <Loader2 className="animate-spin" size={18} /> : <Sparkles size={18} />}
                Pick tables
              </button>
            </div>
            <div className="mt-3 flex flex-wrap gap-2">
              {examples.map((example) => (
                <button
                  key={example}
                  onClick={() => runQuestion(example)}
                  disabled={!connection || loading}
                  className="rounded-md border border-zinc-200 px-3 py-1.5 text-sm text-zinc-700 transition hover:border-zinc-400 disabled:cursor-not-allowed disabled:text-zinc-400"
                >
                  {example}
                </button>
              ))}
            </div>
          </section>

          {error && (
            <div className="flex items-center gap-2 rounded-md border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
              <AlertTriangle size={18} />
              {error}
            </div>
          )}

          <section className="rounded-lg border border-zinc-200 bg-white shadow-sm">
            <div className="flex border-b border-zinc-200">
              <TabButton active={activeTab === "results"} onClick={() => setActiveTab("results")} icon={<Table2 size={17} />}>
                Results
              </TabButton>
              {chartsEnabled && (
                <TabButton active={activeTab === "chart"} onClick={() => setActiveTab("chart")} icon={<BarChart3 size={17} />}>
                  Chart
                </TabButton>
              )}
              <TabButton active={activeTab === "sql"} onClick={() => setActiveTab("sql")} icon={<Sparkles size={17} />}>
                SQL
              </TabButton>
              <TabButton active={activeTab === "schema"} onClick={() => setActiveTab("schema")} icon={<Database size={17} />}>
                Schema
              </TabButton>
              <TabButton active={activeTab === "context"} onClick={() => setActiveTab("context")} icon={<KeyRound size={17} />}>
                Context
              </TabButton>
              <TabButton active={activeTab === "eval"} onClick={() => setActiveTab("eval")} icon={<CheckCircle2 size={17} />}>
                Evaluation
              </TabButton>
            </div>

            <div className="p-4">
              {activeTab === "results" && (
                result ? (
                  <div className="space-y-4">
                    <p className="rounded-md bg-zinc-100 px-3 py-2 text-sm text-zinc-700">{result.explanation}</p>
                    <ScalarAnswer rows={result.rows} columns={result.columns} />
                    {!isScalarResult(result.rows, result.columns) && <ResultTable rows={result.rows} columns={result.columns} />}
                  </div>
                ) : (
                  <Welcome />
                )
              )}

              {chartsEnabled && activeTab === "chart" && (
                result && result.rows.length && chartConfig ? (
                  <div className="h-[420px]">
                    <ResponsiveContainer width="100%" height="100%">
                      <ChartRenderer config={chartConfig} rows={result.rows} />
                    </ResponsiveContainer>
                  </div>
                ) : (
                  <EmptyLine text="Run a query with at least one label and one numeric column to chart it." />
                )
              )}

              {activeTab === "sql" && (
                result ? (
                  <div className="space-y-4">
                    <pre className="overflow-auto rounded-md bg-zinc-950 p-4 text-sm text-zinc-100">{result.sql}</pre>
                    {result.was_corrected && (
                      <ActionNote title="Auto-fixed" text={`The first query failed: ${result.correction_error}`} />
                    )}
                    <div className="grid gap-3 md:grid-cols-3">
                      <ActionNote title="Explain" text={result.query_explanation} />
                      <ActionNote title="Optimize" text={result.optimization_note} />
                      <ActionNote title="Follow-up" text={result.follow_up_question} />
                    </div>
                    <div className="grid gap-3 md:grid-cols-2">
                      <ActionNote title="Rewrite" text={result.rewritten_question || result.question} />
                      <ActionNote title="Plan warning" text={result.query_plan?.warnings?.join(" ") || "No obvious full-scan warning from the query plan."} />
                    </div>
                    {result.steps?.length ? (
                      <div className="rounded-md border border-zinc-200 p-3">
                        <p className="text-sm font-semibold">Multi-step reasoning</p>
                        <ol className="mt-2 list-decimal space-y-1 pl-5 text-sm text-zinc-600">
                          {result.steps.map((step, index) => (
                            <li key={index}>{step}</li>
                          ))}
                        </ol>
                      </div>
                    ) : null}
                  </div>
                ) : (
                  <EmptyLine text="Generated SQL will appear here after a query runs." />
                )
              )}

              {activeTab === "schema" && (
                connection ? (
                  <SchemaViewer
                    schema={connection.schema}
                    selectedTables={selectedTables}
                    recommendation={tableRecommendation}
                    onToggleTable={(tableName) => {
                      setSelectedTables((tables) =>
                        tables.includes(tableName) ? tables.filter((table) => table !== tableName) : [...tables, tableName],
                      );
                    }}
                  />
                ) : (
                  <EmptyLine text="Connect a database to inspect tables and columns." />
                )
              )}

              {activeTab === "context" && (
                connection ? (
                  <ContextPanel
                    schema={connection.schema}
                    columnDescriptions={columnDescriptions}
                    businessDefinitions={businessDefinitions}
                    onColumnDescriptionsChange={setColumnDescriptions}
                    onBusinessDefinitionsChange={setBusinessDefinitions}
                    onSave={saveContext}
                    saving={savingContext}
                  />
                ) : (
                  <EmptyLine text="Connect a database to add business context." />
                )
              )}

              {activeTab === "eval" && (
                connection ? (
                  <EvaluationPanel evaluation={evaluation} evaluating={evaluating} onRun={runEvaluation} />
                ) : (
                  <EmptyLine text="Connect a database to run prompt-to-SQL evaluation." />
                )
              )}
            </div>
          </section>
        </div>
      </section>
    </main>
  );
}

function LlmBadge({ status, selectedModel, onModelChange }) {
  const models = status?.models ?? [];
  const ready = status?.available && models.length > 0;
  return (
    <div className={cx("flex flex-col gap-2 rounded-md border px-3 py-2 text-sm sm:flex-row sm:items-center", ready ? "border-emerald-200 bg-emerald-50 text-emerald-800" : "border-amber-200 bg-amber-50 text-amber-800")}>
      {ready ? <CheckCircle2 size={17} /> : <KeyRound size={17} />}
      <span>{ready ? "Ollama model" : `Install Ollama model: ${status?.default_model ?? status?.model ?? "sqlcoder"}`}</span>
      {ready && (
        <select
          value={selectedModel}
          onChange={(event) => onModelChange(event.target.value)}
          className="h-8 rounded border border-emerald-200 bg-white px-2 text-sm text-zinc-800 outline-none"
        >
          {models.map((model) => (
            <option key={model} value={model}>
              {model}
            </option>
          ))}
        </select>
      )}
    </div>
  );
}

function Panel({ title, icon, children }) {
  return (
    <section className="rounded-lg border border-zinc-200 bg-white p-4 shadow-sm">
      <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold uppercase tracking-normal text-zinc-600">
        {icon}
        {title}
      </h2>
      {children}
    </section>
  );
}

function TabButton({ active, icon, children, onClick }) {
  return (
    <button
      onClick={onClick}
      className={cx(
        "inline-flex items-center gap-2 border-b-2 px-4 py-3 text-sm font-medium transition",
        active ? "border-teal-600 text-teal-700" : "border-transparent text-zinc-600 hover:text-zinc-950",
      )}
    >
      {icon}
      {children}
    </button>
  );
}

function SchemaViewer({ schema, selectedTables, recommendation, onToggleTable }) {
  return (
    <div className="space-y-4">
      {recommendation && (
        <div className="rounded-md border border-teal-200 bg-teal-50 px-3 py-2 text-sm text-teal-900">
          Recommended tables: {recommendation.tables.join(", ")}. Confirm or edit with the checkboxes below.
        </div>
      )}
      {schema.map((table) => (
        <div key={table.name} className="overflow-hidden rounded-md border border-zinc-200">
          <div className="flex items-center justify-between gap-3 bg-zinc-100 px-3 py-2 text-sm font-semibold">
            <div className="flex items-center gap-2">
              <Table2 size={16} />
              {table.name}
            </div>
            <label className="flex items-center gap-2 text-xs font-medium text-zinc-600">
              <input
                type="checkbox"
                checked={selectedTables.includes(table.name)}
                onChange={() => onToggleTable(table.name)}
              />
              AI can use
            </label>
          </div>
          <table className="w-full text-left text-sm">
            <thead className="bg-white text-zinc-600">
              <tr>
                <th className="px-3 py-2 font-medium">Column</th>
                <th className="px-3 py-2 font-medium">Type</th>
                <th className="px-3 py-2 font-medium">Sample values</th>
              </tr>
            </thead>
            <tbody>
              {table.columns.map((column) => (
                <tr key={column.name} className="border-t border-zinc-200">
                  <td className="px-3 py-2 font-medium">{column.name}</td>
                  <td className="px-3 py-2 text-zinc-600">{column.type}</td>
                  <td className="px-3 py-2 text-zinc-600">{column.samples.join(", ")}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {table.relationships?.length ? (
            <div className="border-t border-zinc-200 bg-white px-3 py-2 text-xs text-zinc-600">
              {table.relationships.map((relationship, index) => (
                <p key={index}>
                  {relationship.columns.join(", ")} references {relationship.referred_table}(
                  {relationship.referred_columns.join(", ")})
                </p>
              ))}
            </div>
          ) : (
            <div className="border-t border-zinc-200 bg-white px-3 py-2 text-xs text-zinc-500">
              No declared relationships found.
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

function ContextPanel({
  schema,
  columnDescriptions,
  businessDefinitions,
  onColumnDescriptionsChange,
  onBusinessDefinitionsChange,
  onSave,
  saving,
}) {
  const allColumns = schema.flatMap((table) => table.columns.map((column) => `${table.name}.${column.name}`));
  const definitionText = Object.entries(businessDefinitions)
    .map(([key, value]) => `${key}: ${value}`)
    .join("\n");

  function updateDefinitionText(value) {
    const next = {};
    for (const line of value.split("\n")) {
      const [key, ...rest] = line.split(":");
      if (key?.trim()) next[key.trim()] = rest.join(":").trim();
    }
    onBusinessDefinitionsChange(next);
  }

  return (
    <div className="space-y-4">
      <div className="rounded-md border border-zinc-200 p-4">
        <p className="font-semibold">Business definitions</p>
        <p className="mt-1 text-sm text-zinc-600">Add meanings the schema does not explain, one per line.</p>
        <textarea
          value={definitionText}
          onChange={(event) => updateDefinitionText(event.target.value)}
          placeholder="active_user: user with login in last 30 days"
          className="mt-3 min-h-28 w-full rounded-md border border-zinc-300 p-3 text-sm outline-none focus:border-teal-600 focus:ring-2 focus:ring-teal-100"
        />
      </div>

      <div className="rounded-md border border-zinc-200 p-4">
        <p className="font-semibold">Column descriptions</p>
        <div className="mt-3 grid gap-3 md:grid-cols-2">
          {allColumns.map((columnKey) => (
            <label key={columnKey} className="block text-sm font-medium text-zinc-700">
              {columnKey}
              <input
                value={columnDescriptions[columnKey] ?? ""}
                onChange={(event) =>
                  onColumnDescriptionsChange({ ...columnDescriptions, [columnKey]: event.target.value })
                }
                placeholder="What this column means"
                className="mt-1 h-10 w-full rounded-md border border-zinc-300 px-3 text-sm outline-none focus:border-teal-600 focus:ring-2 focus:ring-teal-100"
              />
            </label>
          ))}
        </div>
      </div>

      <button
        onClick={onSave}
        disabled={saving}
        className="inline-flex h-10 items-center justify-center gap-2 rounded-md bg-teal-600 px-4 text-sm font-medium text-white disabled:bg-zinc-300"
      >
        {saving ? <Loader2 className="animate-spin" size={18} /> : <CheckCircle2 size={18} />}
        Save context
      </button>
    </div>
  );
}

function ScalarAnswer({ rows, columns }) {
  if (!isScalarResult(rows, columns)) return null;
  const column = columns[0];
  return (
    <div className="rounded-md border border-teal-200 bg-teal-50 p-4">
      <p className="text-sm font-medium text-teal-800">{formatLabel(column)}</p>
      <p className="mt-1 text-3xl font-semibold text-teal-950">{String(rows[0][column] ?? "")}</p>
    </div>
  );
}

function ResultTable({ rows, columns }) {
  if (!rows.length) return <EmptyLine text="The query ran successfully but returned no rows." />;

  return (
    <div className="max-h-[520px] overflow-auto rounded-md border border-zinc-200">
      <table className="w-full text-left text-sm">
        <thead className="sticky top-0 bg-zinc-100 text-zinc-600">
          <tr>
            {columns.map((column) => (
              <th key={column} className="whitespace-nowrap px-3 py-2 font-medium">{column}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={index} className="border-t border-zinc-200">
              {columns.map((column) => (
                <td key={column} className="whitespace-nowrap px-3 py-2 text-zinc-700">{String(row[column] ?? "")}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ChartRenderer({ config, rows }) {
  if (config.kind === "line") {
    return (
      <LineChart data={rows}>
        <CartesianGrid strokeDasharray="3 3" />
        <XAxis dataKey={config.labelKey} tick={{ fontSize: 12 }} />
        <YAxis tick={{ fontSize: 12 }} />
        <Tooltip />
        <Legend />
        <Line type="monotone" dataKey={config.valueKey} stroke="#0f766e" strokeWidth={2} />
      </LineChart>
    );
  }

  if (config.kind === "pie") {
    return (
      <PieChart>
        <Tooltip />
        <Legend />
        <Pie data={rows} dataKey={config.valueKey} nameKey={config.labelKey} outerRadius={140}>
          {rows.map((row, index) => (
            <Cell key={row[config.labelKey] ?? index} fill={["#0f766e", "#2563eb", "#d97706", "#7c3aed", "#db2777"][index % 5]} />
          ))}
        </Pie>
      </PieChart>
    );
  }

  if (config.kind === "scatter") {
    return (
      <ScatterChart>
        <CartesianGrid strokeDasharray="3 3" />
        <XAxis dataKey={config.labelKey} tick={{ fontSize: 12 }} />
        <YAxis dataKey={config.valueKey} tick={{ fontSize: 12 }} />
        <Tooltip />
        <Legend />
        <Scatter data={rows} fill="#0f766e" />
      </ScatterChart>
    );
  }

  return (
    <BarChart data={rows}>
      <CartesianGrid strokeDasharray="3 3" />
      <XAxis dataKey={config.labelKey} tick={{ fontSize: 12 }} />
      <YAxis tick={{ fontSize: 12 }} />
      <Tooltip />
      <Legend />
      <Bar dataKey={config.valueKey} fill="#0f766e" radius={[4, 4, 0, 0]} />
    </BarChart>
  );
}

function EvaluationPanel({ evaluation, evaluating, onRun }) {
  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-3 rounded-md border border-zinc-200 p-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <p className="font-semibold">Prompt-to-SQL evaluation</p>
          <p className="text-sm text-zinc-600">Runs sample questions and checks expected SQL fragments against generated SQL.</p>
        </div>
        <button
          onClick={onRun}
          disabled={evaluating}
          className="inline-flex h-10 items-center justify-center gap-2 rounded-md bg-teal-600 px-4 text-sm font-medium text-white disabled:bg-zinc-300"
        >
          {evaluating ? <Loader2 className="animate-spin" size={18} /> : <CheckCircle2 size={18} />}
          Run evaluation
        </button>
      </div>

      {evaluation ? (
        <div className="space-y-3">
          <div className="grid gap-3 md:grid-cols-4">
            <Metric label="Accuracy" value={`${Math.round(evaluation.accuracy * 100)}%`} />
            <Metric label="Passed" value={evaluation.passed} />
            <Metric label="Failed" value={evaluation.failed} />
            <Metric label="Total" value={evaluation.total} />
          </div>
          <div className="overflow-auto rounded-md border border-zinc-200">
            <table className="w-full text-left text-sm">
              <thead className="bg-zinc-100 text-zinc-600">
                  <tr>
                    <th className="px-3 py-2 font-medium">Result</th>
                    <th className="px-3 py-2 font-medium">Question</th>
                    <th className="px-3 py-2 font-medium">Expected SQL</th>
                    <th className="px-3 py-2 font-medium">Generated SQL</th>
                    <th className="px-3 py-2 font-medium">Error</th>
                  </tr>
              </thead>
              <tbody>
                {evaluation.results.map((item, index) => (
                  <tr key={index} className="border-t border-zinc-200 align-top">
                    <td className={cx("px-3 py-2 font-medium", item.passed ? "text-emerald-700" : "text-rose-700")}>
                      {item.passed ? "Pass" : "Fail"}
                    </td>
                    <td className="px-3 py-2">{item.question}</td>
                    <td className="max-w-md px-3 py-2 font-mono text-xs text-zinc-600">{item.expected_sql}</td>
                    <td className="max-w-md px-3 py-2 font-mono text-xs text-zinc-700">{item.generated_sql}</td>
                    <td className="max-w-sm px-3 py-2 text-xs text-rose-700">{item.error}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : (
        <EmptyLine text="Run evaluation to compare expected SQL patterns with generated SQL." />
      )}
    </div>
  );
}

function Metric({ label, value }) {
  return (
    <div className="rounded-md border border-zinc-200 p-3">
      <p className="text-xs font-medium uppercase text-zinc-500">{label}</p>
      <p className="mt-1 text-2xl font-semibold">{value}</p>
    </div>
  );
}

function ActionNote({ title, text }) {
  return (
    <div className="rounded-md border border-zinc-200 p-3">
      <p className="text-sm font-semibold">{title}</p>
      <p className="mt-1 text-sm text-zinc-600">{text}</p>
    </div>
  );
}

function EmptyLine({ text }) {
  return <p className="rounded-md border border-dashed border-zinc-300 px-3 py-6 text-center text-sm text-zinc-500">{text}</p>;
}

function Welcome() {
  return (
    <div className="grid gap-4 py-8 text-center">
      <Sparkles className="mx-auto text-teal-600" size={34} />
      <div>
        <h2 className="text-xl font-semibold">Connect a database, then prompt it.</h2>
        <p className="mx-auto mt-2 max-w-lg text-sm text-zinc-600">
          The backend sends your schema and question to a local Ollama SQL model, validates the generated SQL, and runs only read-only queries.
        </p>
      </div>
    </div>
  );
}

function pickChartConfig(rows, requestedKind) {
  if (requestedKind === "table" || isScalarResult(rows, Object.keys(rows[0] ?? {}))) return null;
  if (!rows.length) return null;
  const columns = Object.keys(rows[0]);
  const numericColumns = columns.filter((key) => typeof rows[0][key] === "number");
  const labelKey = requestedKind === "scatter" ? numericColumns[0] : columns.find((key) => typeof rows[0][key] === "string") ?? columns[0];
  const valueKey = requestedKind === "scatter" ? numericColumns[1] : numericColumns[0];
  if (!labelKey || !valueKey) return null;
  const kind = requestedKind && requestedKind !== "table" ? requestedKind : /month|date|week|year/i.test(labelKey) ? "line" : "bar";
  return { labelKey, valueKey, kind };
}

function isScalarResult(rows, columns) {
  return rows.length === 1 && columns.length === 1;
}

function formatLabel(value) {
  return String(value).replace(/_/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function pickDefaultModel(status) {
  const models = status?.models ?? [];
  if (!models.length) return status?.default_model ?? status?.model ?? "sqlcoder";

  const configured = status?.default_model ?? status?.model;
  const configuredModel = models.find((model) => model === configured || model.split(":")[0] === configured);
  if (configuredModel) return configuredModel;

  const fastPreference = ["gemma3:4b", "gemma3:1b", "llama3.1:8b", "sqlcoder"];
  return fastPreference.find((model) => models.includes(model)) ?? models[0];
}

createRoot(document.getElementById("root")).render(<App />);
