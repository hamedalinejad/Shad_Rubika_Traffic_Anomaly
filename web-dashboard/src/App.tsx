import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertCircle,
  BarChart3,
  Bell,
  CheckCircle2,
  Clock3,
  FileText,
  LayoutDashboard,
  RefreshCw,
  Search,
  Settings,
  ShieldAlert,
  TrendingUp,
  Wifi,
  WifiOff,
} from "lucide-react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { errorMessage, fetchJson, isAbortError } from "./api/client";
import "./App.css";

type EventStatus = "Critical" | "Warning" | "Info";
type NavId = "overview" | "reports" | "logs" | "settings";

interface TrafficEvent {
  id: string;
  title: string;
  source: string;
  time: string;
  status: EventStatus;
  description: string;
  value: string;
}

interface TrafficPoint {
  id: number;
  series_id: string;
  timestamp_ms: number;
  value: number;
  label_iran: string;
  datetime_iran: string;
  processed: boolean;
}

interface PointsResponse {
  points?: TrafficPoint[];
  total?: number;
  pending?: number;
  processed?: number;
  latest?: TrafficPoint | null;
  error?: string;
}

interface EventsResponse {
  events?: TrafficEvent[];
  error?: string;
}

interface HealthResponse {
  ok?: boolean;
  error?: string;
  events?: { exists?: boolean; database?: string };
  points?: { exists?: boolean; database?: string };
}

type FilterValue = "All" | EventStatus;

const POLL_MS = 5_000;
const EVENT_LIMIT = 80;
const POINT_LIMIT = 120;
const FILTERS: FilterValue[] = ["All", "Critical", "Warning", "Info"];

const NAV: { id: NavId; label: string; icon: typeof LayoutDashboard; soon?: boolean }[] = [
  { id: "overview", label: "Overview", icon: LayoutDashboard },
  { id: "reports", label: "Reports", icon: FileText, soon: true },
  { id: "logs", label: "Logs", icon: Activity, soon: true },
  { id: "settings", label: "Settings", icon: Settings, soon: true },
];

function normalizeStatus(value: unknown): EventStatus {
  const status = String(value ?? "").toLowerCase();
  if (status === "critical" || status === "error") return "Critical";
  if (status === "warning" || status === "warn") return "Warning";
  return "Info";
}

function normalizeEvent(raw: Partial<TrafficEvent>, index: number): TrafficEvent {
  return {
    id: String(raw.id ?? `EVENT-${index + 1}`),
    title: String(raw.title ?? "Untitled"),
    source: String(raw.source ?? "COLLECTOR"),
    time: String(raw.time ?? ""),
    status: normalizeStatus(raw.status),
    description: String(raw.description ?? ""),
    value: String(raw.value ?? "INFO"),
  };
}

function formatTime(value: string): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(undefined, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(date);
}

function formatDateTime(value: string): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(undefined, {
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

function formatValue(value: number): string {
  if (!Number.isFinite(value)) return "—";
  if (value >= 1e12) return `${(value / 1e12).toFixed(2)}T`;
  if (value >= 1e9) return `${(value / 1e9).toFixed(2)}B`;
  if (value >= 1e6) return `${(value / 1e6).toFixed(2)}M`;
  return value.toLocaleString();
}

function StatusPill({ status }: { status: EventStatus }) {
  return <span className={`pill pill-${status.toLowerCase()}`}>{status}</span>;
}

function App() {
  const [nav, setNav] = useState<NavId>("overview");
  const [events, setEvents] = useState<TrafficEvent[]>([]);
  const [points, setPoints] = useState<TrafficPoint[]>([]);
  const [latest, setLatest] = useState<TrafficPoint | null>(null);
  const [busStats, setBusStats] = useState({ total: 0, pending: 0, processed: 0 });
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<FilterValue>("All");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [apiError, setApiError] = useState("");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [lastUpdated, setLastUpdated] = useState("");
  const [token, setToken] = useState(0);

  const refreshNow = useCallback(() => setToken((v) => v + 1), []);

  useEffect(() => {
    let disposed = false;
    let inFlight = false;
    let controller: AbortController | null = null;

    const load = async () => {
      if (disposed || inFlight) return;
      inFlight = true;
      controller = new AbortController();
      if (!disposed) setRefreshing(true);

      try {
        const [eventsResult, pointsResult, healthResult] = await Promise.allSettled([
          fetchJson<EventsResponse>(`/api/events?limit=${EVENT_LIMIT}`, controller.signal),
          fetchJson<PointsResponse>(`/api/points?limit=${POINT_LIMIT}`, controller.signal),
          fetchJson<HealthResponse>("/api/health", controller.signal),
        ]);

        if (!disposed) {
          const errors: string[] = [];
          let successfulReads = 0;

          if (eventsResult.status === "fulfilled") {
            if (Array.isArray(eventsResult.value.events)) {
              setEvents(eventsResult.value.events.map(normalizeEvent));
              successfulReads += 1;
            } else {
              errors.push("Events API response is missing the events array.");
            }
          } else if (!isAbortError(eventsResult.reason)) {
            errors.push(`Events: ${errorMessage(eventsResult.reason)}`);
          }

          if (pointsResult.status === "fulfilled") {
            if (Array.isArray(pointsResult.value.points)) {
              setPoints(pointsResult.value.points);
              setLatest(pointsResult.value.latest ?? null);
              setBusStats({
                total: pointsResult.value.total ?? 0,
                pending: pointsResult.value.pending ?? 0,
                processed: pointsResult.value.processed ?? 0,
              });
              successfulReads += 1;
            } else {
              errors.push("Points API response is missing the points array.");
            }
          } else if (!isAbortError(pointsResult.reason)) {
            errors.push(`Points: ${errorMessage(pointsResult.reason)}`);
          }

          if (healthResult.status === "fulfilled") {
            setHealth(healthResult.value);
            successfulReads += 1;
            if (healthResult.value.ok === false) {
              errors.push("One or more local data stores are unhealthy.");
            }
          } else if (!isAbortError(healthResult.reason)) {
            setHealth(null);
            errors.push(`Health: ${errorMessage(healthResult.reason)}`);
          }

          setApiError(errors.join(" · "));
          if (successfulReads > 0) {
            setLastUpdated(new Date().toISOString());
          }
        }
      } catch (error) {
        if (
          !disposed &&
          !(error instanceof DOMException && error.name === "AbortError")
        ) {
          setApiError(
            error instanceof Error ? error.message : "Failed to load dashboard",
          );
        }
      } finally {
        inFlight = false;
        if (!disposed) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    };

    void load();
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => {
      disposed = true;
      window.clearInterval(timer);
      controller?.abort();
    };
  }, [token]);

  const filteredEvents = useMemo(() => {
    const q = search.trim().toLowerCase();
    return events.filter((event) => {
      const okFilter = filter === "All" || event.status === filter;
      const hay = [event.id, event.title, event.source, event.description, event.status]
        .join(" ")
        .toLowerCase();
      return okFilter && hay.includes(q);
    });
  }, [events, search, filter]);

  const criticalCount = events.filter((e) => e.status === "Critical").length;
  const warningCount = events.filter((e) => e.status === "Warning").length;
  const isConnected = health?.ok === true;

  const chartData = useMemo(
    () =>
      points.map((p) => ({
        label: p.label_iran,
        value: p.value,
        full: p.datetime_iran,
      })),
    [points],
  );

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="sidebar-brand">
          <div className="logo">SR</div>
          <div>
            <strong>SHAD + RUBIKA</strong>
            <span>Traffic Control</span>
          </div>
        </div>

        <nav className="side-nav">
          {NAV.map((item) => {
            const Icon = item.icon;
            return (
              <button
                key={item.id}
                type="button"
                className={nav === item.id ? "active" : ""}
                onClick={() => setNav(item.id)}
              >
                <Icon size={18} />
                <span>{item.label}</span>
                {item.soon && <em>soon</em>}
              </button>
            );
          })}
        </nav>

        <div className="sidebar-foot">
          <span className={`conn ${isConnected ? "ok" : "bad"}`}>
            {isConnected ? <Wifi size={14} /> : <WifiOff size={14} />}
            {isConnected ? "Connected" : "Degraded"}
          </span>
        </div>
      </aside>

      <div className="main">
        <header className="topbar">
          <div>
            <h1>
              {nav === "overview"
                ? "Operations overview"
                : NAV.find((n) => n.id === nav)?.label}
            </h1>
            <p className="subtitle">
              Manager view · live collector data · expandable modules
            </p>
          </div>
          <div className="top-actions">
            <span className="muted">
              <Clock3 size={14} />
              {lastUpdated ? formatDateTime(lastUpdated) : "—"}
            </span>
            <button type="button" className="btn" onClick={refreshNow}>
              <RefreshCw size={15} className={refreshing ? "spin" : ""} />
              Refresh
            </button>
          </div>
        </header>

        {apiError && (
          <div className="alert">
            <AlertCircle size={18} />
            <span>{apiError}</span>
            <button type="button" onClick={refreshNow}>
              Retry
            </button>
          </div>
        )}

        {nav !== "overview" ? (
          <section className="placeholder-panel">
            <BarChart3 size={36} />
            <h2>{NAV.find((n) => n.id === nav)?.label} module</h2>
            <p>
              This section is reserved for future managerial reports, system logs,
              and configuration panels. The shell is ready to host new pages.
            </p>
          </section>
        ) : (
          <>
            <section className="stat-grid">
              <article className="stat-card">
                <span className="stat-label">Latest traffic</span>
                <strong className="stat-value">
                  {latest ? formatValue(latest.value) : loading ? "…" : "—"}
                </strong>
                <span className="stat-hint">
                  {latest ? latest.datetime_iran : "Waiting for collector points"}
                </span>
              </article>
              <article className="stat-card">
                <span className="stat-label">Stored points</span>
                <strong className="stat-value">{busStats.total.toLocaleString()}</strong>
                <span className="stat-hint">
                  Pending {busStats.pending} · Processed {busStats.processed}
                </span>
              </article>
              <article className="stat-card accent-red">
                <span className="stat-label">Critical</span>
                <strong className="stat-value">{criticalCount}</strong>
                <span className="stat-hint">In loaded event window</span>
              </article>
              <article className="stat-card accent-amber">
                <span className="stat-label">Warnings</span>
                <strong className="stat-value">{warningCount}</strong>
                <span className="stat-hint">Needs review</span>
              </article>
            </section>

            <section className="content-grid">
              <div className="card chart-card">
                <div className="card-head">
                  <div>
                    <h2>
                      <TrendingUp size={18} /> Traffic trend
                    </h2>
                    <p>Recent collected values (Iran time axis)</p>
                  </div>
                  <span className="tag">{points.length} points</span>
                </div>
                <div className="chart-body">
                  {chartData.length === 0 ? (
                    <div className="empty">
                      <CheckCircle2 size={28} />
                      <p>No points yet. Start collector loop to populate the chart.</p>
                    </div>
                  ) : (
                    <ResponsiveContainer width="100%" height="100%">
                      <AreaChart data={chartData}>
                        <defs>
                          <linearGradient id="mgmtFill" x1="0" y1="0" x2="0" y2="1">
                            <stop offset="0%" stopColor="#2563eb" stopOpacity={0.22} />
                            <stop offset="100%" stopColor="#2563eb" stopOpacity={0} />
                          </linearGradient>
                        </defs>
                        <CartesianGrid stroke="#e5eaf2" vertical={false} />
                        <XAxis
                          dataKey="label"
                          tick={{ fill: "#64748b", fontSize: 11 }}
                          axisLine={false}
                          tickLine={false}
                          minTickGap={28}
                        />
                        <YAxis
                          tick={{ fill: "#64748b", fontSize: 11 }}
                          axisLine={false}
                          tickLine={false}
                          width={58}
                          tickFormatter={(v: number) => formatValue(v)}
                        />
                        <Tooltip
                          contentStyle={{
                            background: "#fff",
                            border: "1px solid #e2e8f0",
                            borderRadius: 10,
                            boxShadow: "0 8px 24px rgba(15,23,42,0.08)",
                          }}
                          formatter={(value) => [
                            typeof value === "number"
                              ? value.toLocaleString()
                              : String(value ?? ""),
                            "Traffic",
                          ]}
                          labelFormatter={(_, payload) =>
                            payload?.[0]?.payload?.full ?? ""
                          }
                        />
                        <Area
                          type="monotone"
                          dataKey="value"
                          stroke="#2563eb"
                          strokeWidth={2.5}
                          fill="url(#mgmtFill)"
                          isAnimationActive={false}
                        />
                      </AreaChart>
                    </ResponsiveContainer>
                  )}
                </div>
              </div>

              <div className="card events-card">
                <div className="card-head">
                  <div>
                    <h2>
                      <Bell size={18} /> Operational events
                    </h2>
                    <p>Collector alerts and system signals</p>
                  </div>
                  <span className="tag">
                    {filteredEvents.length}/{events.length}
                  </span>
                </div>

                <div className="toolbar">
                  <label className="search">
                    <Search size={15} />
                    <input
                      value={search}
                      onChange={(e) => setSearch(e.target.value)}
                      placeholder="Search events..."
                    />
                  </label>
                  <div className="filters">
                    {FILTERS.map((item) => (
                      <button
                        key={item}
                        type="button"
                        className={filter === item ? "active" : ""}
                        onClick={() => setFilter(item)}
                      >
                        {item}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="event-list">
                  {filteredEvents.length === 0 ? (
                    <div className="empty compact">
                      <ShieldAlert size={22} />
                      <p>{loading ? "Loading…" : "No events for this filter."}</p>
                    </div>
                  ) : (
                    filteredEvents.map((event) => (
                      <article key={event.id} className="event-row">
                        <div className="event-main">
                          <div className="event-title-row">
                            <StatusPill status={event.status} />
                            <strong>{event.title}</strong>
                          </div>
                          <p>{event.description || "—"}</p>
                          <div className="event-meta">
                            <span>{event.source}</span>
                            <span>{event.id}</span>
                          </div>
                        </div>
                        <time>{formatTime(event.time)}</time>
                      </article>
                    ))
                  )}
                </div>
              </div>
            </section>
          </>
        )}

        <footer className="footer">
          <span>Events DB: {health?.events?.database ?? "—"}</span>
          <span>Points DB: {health?.points?.database ?? "—"}</span>
          <span>Auto-refresh {POLL_MS / 1000}s</span>
        </footer>
      </div>
    </div>
  );
}

export default App;
