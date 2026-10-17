import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  Clock3,
  Database,
  Info,
  RefreshCw,
  Search,
  ShieldAlert,
  TrendingUp,
  Wifi,
  WifiOff,
  Zap,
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
import "./App.css";

type EventStatus = "Critical" | "Warning" | "Info";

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
  count?: number;
  total?: number;
  pending?: number;
  processed?: number;
  latest?: TrafficPoint | null;
  error?: string;
}

interface EventsResponse {
  events?: TrafficEvent[];
  count?: number;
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

/** Parse JSON; if server returned HTML (static host / wrong route), explain clearly. */
async function readJson<T>(response: Response): Promise<T> {
  const text = await response.text();
  const trimmed = text.trimStart();
  if (trimmed.startsWith("<!") || trimmed.startsWith("<html")) {
    throw new Error(
      "API returned HTML instead of JSON. Run: python web-dashboard/server.py (not a static file server).",
    );
  }
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new Error(
      `Invalid JSON from ${response.url || "API"} (HTTP ${response.status}).`,
    );
  }
}

const EVENT_LIMIT = 80;
const POINT_LIMIT = 120;
const FILTERS: FilterValue[] = ["All", "Critical", "Warning", "Info"];

function normalizeStatus(value: unknown): EventStatus {
  const status = String(value ?? "").toLowerCase();
  if (status === "critical" || status === "error") return "Critical";
  if (status === "warning" || status === "warn") return "Warning";
  return "Info";
}

function normalizeEvent(
  raw: Partial<TrafficEvent>,
  index: number,
): TrafficEvent {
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
    second: "2-digit",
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

function StatusBadge({ status }: { status: EventStatus }) {
  const Icon =
    status === "Critical"
      ? ShieldAlert
      : status === "Warning"
        ? AlertTriangle
        : Info;
  return (
    <span className={`badge badge-${status.toLowerCase()}`}>
      <Icon size={12} aria-hidden />
      {status}
    </span>
  );
}

function App() {
  const [events, setEvents] = useState<TrafficEvent[]>([]);
  const [points, setPoints] = useState<TrafficPoint[]>([]);
  const [latest, setLatest] = useState<TrafficPoint | null>(null);
  const [busStats, setBusStats] = useState({
    total: 0,
    pending: 0,
    processed: 0,
  });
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
        const [eventsRes, pointsRes, healthRes] = await Promise.all([
          fetch(`/api/events?limit=${EVENT_LIMIT}`, {
            cache: "no-store",
            signal: controller.signal,
          }),
          fetch(`/api/points?limit=${POINT_LIMIT}`, {
            cache: "no-store",
            signal: controller.signal,
          }),
          fetch("/api/health", {
            cache: "no-store",
            signal: controller.signal,
          }),
        ]);

        const eventsPayload = await readJson<EventsResponse>(eventsRes);
        const pointsPayload = await readJson<PointsResponse>(pointsRes);
        const healthPayload = await readJson<HealthResponse>(healthRes);

        if (!disposed) {
          if (eventsRes.ok && Array.isArray(eventsPayload.events)) {
            setEvents(eventsPayload.events.map(normalizeEvent));
          }
          if (pointsRes.ok && Array.isArray(pointsPayload.points)) {
            setPoints(pointsPayload.points);
            setLatest(pointsPayload.latest ?? null);
            setBusStats({
              total: pointsPayload.total ?? 0,
              pending: pointsPayload.pending ?? 0,
              processed: pointsPayload.processed ?? 0,
            });
          }

          const errors: string[] = [];
          if (!eventsRes.ok) {
            errors.push(eventsPayload.error || "Events API failed");
          }
          if (!pointsRes.ok) {
            errors.push(pointsPayload.error || "Points API failed");
          }
          setApiError(errors.join(" · "));

          setHealth(healthPayload);
          setLastUpdated(new Date().toISOString());
        }
      } catch (error) {
        if (
          !disposed &&
          !(error instanceof DOMException && error.name === "AbortError")
        ) {
          setApiError(
            error instanceof Error ? error.message : "Failed to load dashboard data",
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
      const hay = [
        event.id,
        event.title,
        event.source,
        event.description,
        event.status,
      ]
        .join(" ")
        .toLowerCase();
      return okFilter && hay.includes(q);
    });
  }, [events, search, filter]);

  const criticalCount = events.filter((e) => e.status === "Critical").length;
  const warningCount = events.filter((e) => e.status === "Warning").length;
  const isConnected = health?.ok === true && !apiError;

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
    <div className="ops">
      <header className="ops-top">
        <div className="brand">
          <div className="brand-mark">
            <Activity size={20} />
          </div>
          <div>
            <strong>SHAD + RUBIKA</strong>
            <span>Traffic Operations</span>
          </div>
        </div>

        <div className="top-meta">
          <span className={`link-pill ${isConnected ? "up" : "down"}`}>
            {isConnected ? <Wifi size={14} /> : <WifiOff size={14} />}
            {isConnected ? "Systems online" : "Degraded"}
          </span>
          <span className="meta-item">
            <Clock3 size={14} />
            {lastUpdated ? formatDateTime(lastUpdated) : "—"}
          </span>
          <button
            type="button"
            className="icon-btn"
            onClick={refreshNow}
            title="Refresh"
          >
            <RefreshCw size={16} className={refreshing ? "spin" : ""} />
          </button>
        </div>
      </header>

      {apiError && (
        <div className="banner error" role="alert">
          <AlertCircle size={18} />
          <span>{apiError}</span>
          <button type="button" onClick={refreshNow}>
            Retry
          </button>
        </div>
      )}

      <section className="kpi-row">
        <article className="kpi">
          <span className="kpi-label">Latest traffic</span>
          <strong className="kpi-value accent">
            {latest ? formatValue(latest.value) : loading ? "…" : "—"}
          </strong>
          <span className="kpi-sub">
            {latest ? latest.datetime_iran : "No points yet"}
          </span>
        </article>
        <article className="kpi">
          <span className="kpi-label">Bus points</span>
          <strong className="kpi-value">{busStats.total.toLocaleString()}</strong>
          <span className="kpi-sub">
            pending {busStats.pending} · done {busStats.processed}
          </span>
        </article>
        <article className="kpi kpi-crit">
          <span className="kpi-label">Critical events</span>
          <strong className="kpi-value">{criticalCount}</strong>
          <span className="kpi-sub">in last {EVENT_LIMIT} loaded</span>
        </article>
        <article className="kpi kpi-warn">
          <span className="kpi-label">Warnings</span>
          <strong className="kpi-value">{warningCount}</strong>
          <span className="kpi-sub">needs attention</span>
        </article>
      </section>

      <section className="main-grid">
        <div className="panel chart-panel">
          <div className="panel-head">
            <div>
              <h2>
                <TrendingUp size={18} /> Traffic trend
              </h2>
              <p>Recent collected points (Iran time labels)</p>
            </div>
            <span className="chip">{points.length} pts</span>
          </div>

          <div className="chart-wrap">
            {chartData.length === 0 ? (
              <div className="empty">
                <Database size={28} />
                <p>No traffic points in bus yet. Run the collector loop.</p>
              </div>
            ) : (
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={chartData}>
                  <defs>
                    <linearGradient id="trafficFill" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="0%" stopColor="#3d8bfd" stopOpacity={0.35} />
                      <stop offset="100%" stopColor="#3d8bfd" stopOpacity={0} />
                    </linearGradient>
                  </defs>
                  <CartesianGrid stroke="rgba(255,255,255,0.06)" vertical={false} />
                  <XAxis
                    dataKey="label"
                    tick={{ fill: "#8b9bb4", fontSize: 11 }}
                    axisLine={false}
                    tickLine={false}
                    minTickGap={24}
                  />
                  <YAxis
                    tick={{ fill: "#8b9bb4", fontSize: 11 }}
                    axisLine={false}
                    tickLine={false}
                    width={64}
                    tickFormatter={(v: number) => formatValue(v)}
                  />
                  <Tooltip
                    contentStyle={{
                      background: "#121826",
                      border: "1px solid rgba(255,255,255,0.08)",
                      borderRadius: 10,
                    }}
                    labelStyle={{ color: "#9fb0c9" }}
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
                    stroke="#5aa2ff"
                    strokeWidth={2}
                    fill="url(#trafficFill)"
                    isAnimationActive={false}
                  />
                </AreaChart>
              </ResponsiveContainer>
            )}
          </div>
        </div>

        <div className="panel events-panel">
          <div className="panel-head">
            <div>
              <h2>
                <Zap size={18} /> Events
              </h2>
              <p>Collector operational signals</p>
            </div>
            <span className="chip">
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
                <CheckCircle2 size={22} />
                <p>{loading ? "Loading…" : "No events match this filter."}</p>
              </div>
            ) : (
              filteredEvents.map((event) => (
                <article key={event.id} className="event-card">
                  <div className="event-top">
                    <StatusBadge status={event.status} />
                    <time>{formatTime(event.time)}</time>
                  </div>
                  <strong>{event.title}</strong>
                  <p>{event.description || "—"}</p>
                  <div className="event-foot">
                    <span>{event.source}</span>
                    <span>{event.id}</span>
                  </div>
                </article>
              ))
            )}
          </div>
        </div>
      </section>

      <footer className="ops-foot">
        <span>
          Events DB: {health?.events?.database ?? "—"}{" "}
          {health?.events?.exists === false ? "(missing)" : ""}
        </span>
        <span>
          Points DB: {health?.points?.database ?? "—"}{" "}
          {health?.points?.exists === false ? "(missing)" : ""}
        </span>
        <span>Poll {POLL_MS / 1000}s</span>
      </footer>
    </div>
  );
}

export default App;
