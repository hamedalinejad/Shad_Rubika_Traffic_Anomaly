
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  ArrowDownUp,
  CheckCircle2,
  Clock3,
  Database,
  Info,
  RefreshCw,
  Search,
  Server,
  ShieldAlert,
  Wifi,
  WifiOff,
  X,
  Zap,
} from "lucide-react";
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

interface EventsResponse {
  events: TrafficEvent[];
  count?: number;
  error?: string;
}

interface HealthResponse {
  ok?: boolean;
  database?: string;
  table?: string;
  error?: string;
}

type FilterValue = "All events" | EventStatus;

const POLL_INTERVAL_MS = 5_000;
const EVENT_LIMIT = 100;

const FILTERS: FilterValue[] = [
  "All events",
  "Critical",
  "Warning",
  "Info",
];

function normalizeStatus(value: unknown): EventStatus {
  const status = String(value ?? "").toLowerCase();

  if (status === "critical" || status === "error") {
    return "Critical";
  }

  if (status === "warning" || status === "warn") {
    return "Warning";
  }

  return "Info";
}

function normalizeEvent(
  raw: Partial<TrafficEvent>,
  index: number,
): TrafficEvent {
  return {
    id: String(raw.id ?? `EVENT-${index + 1}`),
    title: String(raw.title ?? "Untitled event"),
    source: String(raw.source ?? "COLLECTOR"),
    time: String(raw.time ?? ""),
    status: normalizeStatus(raw.status),
    description: String(raw.description ?? "No description available."),
    value: String(raw.value ?? "INFO"),
  };
}

function formatTime(value: string): string {
  if (!value) return "—";

  const date = new Date(value);

  if (Number.isNaN(date.getTime())) {
    return value;
  }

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

  if (Number.isNaN(date.getTime())) {
    return value;
  }

  return new Intl.DateTimeFormat(undefined, {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(date);
}

function StatusBadge({ status }: { status: EventStatus }) {
  const Icon =
    status === "Critical"
      ? ShieldAlert
      : status === "Warning"
        ? AlertTriangle
        : Info;

  return (
    <span className={`status-badge status-${status.toLowerCase()}`}>
      <Icon size={14} aria-hidden="true" />
      {status}
    </span>
  );
}

function App() {
  const [events, setEvents] = useState<TrafficEvent[]>([]);
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<FilterValue>("All events");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [apiError, setApiError] = useState("");
  const [connectionError, setConnectionError] = useState("");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [lastUpdated, setLastUpdated] = useState("");
  const [refreshToken, setRefreshToken] = useState(0);

  const refreshNow = useCallback(() => {
    setRefreshToken((value) => value + 1);
  }, []);

  useEffect(() => {
    let disposed = false;
    let inFlight = false;
    let controller: AbortController | null = null;

    const loadData = async () => {
      if (disposed || inFlight) return;

      inFlight = true;
      controller = new AbortController();

      if (!disposed) {
        setRefreshing(true);
      }

      try {
        const response = await fetch(
          `/api/events?limit=${EVENT_LIMIT}`,
          {
            cache: "no-store",
            headers: { Accept: "application/json" },
            signal: controller.signal,
          },
        );

        const payload = (await response.json()) as EventsResponse;

        if (!response.ok) {
          throw new Error(
            payload.error || `Events API returned HTTP ${response.status}`,
          );
        }

        if (!Array.isArray(payload.events)) {
          throw new Error("The API response does not contain an events array.");
        }

        const normalizedEvents = payload.events.map(normalizeEvent);

        if (!disposed) {
          setEvents(normalizedEvents);
          setApiError("");
          setLastUpdated(new Date().toISOString());
        }

        // Health is checked separately so a health-check issue
        // does not discard successfully received events.
        try {
          const healthResponse = await fetch("/api/health", {
            cache: "no-store",
            headers: { Accept: "application/json" },
            signal: controller.signal,
          });

          const healthPayload =
            (await healthResponse.json()) as HealthResponse;

          if (!healthResponse.ok || healthPayload.ok === false) {
            throw new Error(
              healthPayload.error || "The health check failed.",
            );
          }

          if (!disposed) {
            setHealth(healthPayload);
            setConnectionError("");
          }
        } catch (error) {
          if (
            !disposed &&
            !(error instanceof DOMException && error.name === "AbortError")
          ) {
            setHealth(null);
            setConnectionError(
              error instanceof Error
                ? error.message
                : "Could not verify the database connection.",
            );
          }
        }
      } catch (error) {
        if (
          !disposed &&
          !(error instanceof DOMException && error.name === "AbortError")
        ) {
          setApiError(
            error instanceof Error
              ? error.message
              : "Could not load events from the local API.",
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

    void loadData();

    const timer = window.setInterval(() => {
      void loadData();
    }, POLL_INTERVAL_MS);

    return () => {
      disposed = true;
      window.clearInterval(timer);
      controller?.abort();
    };
  }, [refreshToken]);

  const filteredEvents = useMemo(() => {
    const query = search.trim().toLowerCase();

    return events.filter((event) => {
      const matchesFilter =
        filter === "All events" || event.status === filter;

      const searchableText = [
        event.id,
        event.title,
        event.source,
        event.description,
        event.status,
        event.value,
        event.time,
      ]
        .join(" ")
        .toLowerCase();

      return matchesFilter && searchableText.includes(query);
    });
  }, [events, search, filter]);

  const criticalCount = events.filter(
    (event) => event.status === "Critical",
  ).length;

  const warningCount = events.filter(
    (event) => event.status === "Warning",
  ).length;

  const infoCount = events.filter(
    (event) => event.status === "Info",
  ).length;

  const isConnected = health?.ok === true && !connectionError;

  return (
    <main className="dashboard">
      <header className="topbar">
        <div className="brand">
          <div className="brand-mark">
            <Activity size={23} aria-hidden="true" />
          </div>

          <div className="brand-copy">
            <strong>Traffic Monitor</strong>
            <span>Collector observability</span>
          </div>
        </div>

        <div className="topbar-right">
          <span
            className={`connection-pill ${
              isConnected ? "connection-online" : "connection-offline"
            }`}
            title={
              connectionError ||
              (isConnected
                ? "Local API health check passed"
                : "Waiting for a successful health check")
            }
          >
            {isConnected ? (
              <Wifi size={15} aria-hidden="true" />
            ) : (
              <WifiOff size={15} aria-hidden="true" />
            )}
            {isConnected ? "API connected" : "Connection unverified"}
          </span>

          <button
            type="button"
            className="icon-button refresh-button"
            onClick={refreshNow}
            disabled={refreshing}
            aria-label="Refresh events"
            title="Refresh now"
          >
            <RefreshCw
              size={17}
              className={refreshing ? "spin" : ""}
              aria-hidden="true"
            />
          </button>
        </div>
      </header>

      <section className="page-heading">
        <div>
          <div className="eyebrow">
            <span className="live-dot" />
            LIVE DATABASE
          </div>

          <h1>Events overview</h1>

          <p className="page-description">
            Recent collector events from the local SQLite database.
          </p>
        </div>

        <div className="update-meta">
          <Clock3 size={16} aria-hidden="true" />
          <div>
            <span>Last successful refresh</span>
            <strong>
              {lastUpdated ? formatDateTime(lastUpdated) : "Not yet updated"}
            </strong>
          </div>
        </div>
      </section>

      {apiError && (
        <section className="alert-banner alert-error" role="alert">
          <AlertCircle size={20} aria-hidden="true" />

          <div className="alert-content">
            <strong>Could not load events</strong>
            <span>{apiError}</span>
            <small>
              Previously loaded events are retained, if available.
            </small>
          </div>

          <button
            type="button"
            className="alert-action"
            onClick={refreshNow}
          >
            Try again
          </button>
        </section>
      )}

      {connectionError && !apiError && (
        <section className="alert-banner alert-warning" role="status">
          <AlertTriangle size={20} aria-hidden="true" />

          <div className="alert-content">
            <strong>Database health check unavailable</strong>
            <span>{connectionError}</span>
          </div>
        </section>
      )}

      <section className="stats-grid" aria-label="Event statistics">
        <article className="stat-card">
          <div className="stat-top">
            <span className="stat-label">Total loaded events</span>
            <span className="stat-icon icon-neutral">
              <Database size={19} aria-hidden="true" />
            </span>
          </div>

          <strong className="stat-number">{events.length}</strong>

          <span className="stat-footnote">
            <CheckCircle2 size={14} aria-hidden="true" />
            Latest {EVENT_LIMIT} events
          </span>
        </article>

        <article className="stat-card stat-card-critical">
          <div className="stat-top">
            <span className="stat-label">Critical</span>
            <span className="stat-icon icon-critical">
              <ShieldAlert size={19} aria-hidden="true" />
            </span>
          </div>

          <strong className="stat-number">{criticalCount}</strong>

          <span className="stat-footnote">
            Events marked critical
          </span>
        </article>

        <article className="stat-card stat-card-warning">
          <div className="stat-top">
            <span className="stat-label">Warnings</span>
            <span className="stat-icon icon-warning">
              <AlertTriangle size={19} aria-hidden="true" />
            </span>
          </div>

          <strong className="stat-number">{warningCount}</strong>

          <span className="stat-footnote">
            Events requiring attention
          </span>
        </article>

        <article className="stat-card">
          <div className="stat-top">
            <span className="stat-label">Informational</span>
            <span className="stat-icon icon-info">
              <Info size={19} aria-hidden="true" />
            </span>
          </div>

          <strong className="stat-number">{infoCount}</strong>

          <span className="stat-footnote">
            Informational events
          </span>
        </article>
      </section>

      <section className="events-panel">
        <div className="panel-heading">
          <div className="panel-title-wrap">
            <div className="panel-icon">
              <Zap size={19} aria-hidden="true" />
            </div>

            <div>
              <h2>Recent events</h2>
              <p>Search, filter and inspect collector activity.</p>
            </div>
          </div>

          <span className="results-count">
            {filteredEvents.length} of {events.length}
          </span>
        </div>

        <div className="toolbar">
          <label className="search-box">
            <Search size={18} aria-hidden="true" />

            <input
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search ID, source, message..."
              aria-label="Search events"
            />

            {search && (
              <button
                type="button"
                className="clear-search"
                onClick={() => setSearch("")}
                aria-label="Clear search"
              >
                <X size={16} aria-hidden="true" />
              </button>
            )}
          </label>

          <div className="filter-group" aria-label="Filter events">
            <ArrowDownUp size={16} aria-hidden="true" />

            {FILTERS.map((item) => (
              <button
                type="button"
                key={item}
                className={`filter-button ${
                  filter === item ? "filter-active" : ""
                }`}
                onClick={() => setFilter(item)}
                aria-pressed={filter === item}
              >
                {item}
              </button>
            ))}
          </div>
        </div>

        {loading && events.length === 0 ? (
          <div className="state-panel" role="status">
            <div className="loading-orb">
              <RefreshCw size={25} className="spin" aria-hidden="true" />
            </div>
            <strong>Loading events from SQLite</strong>
            <p>Connecting to the local read-only API...</p>
          </div>
        ) : filteredEvents.length === 0 ? (
          <div className="state-panel">
            <div className="loading-orb empty-orb">
              <Search size={25} aria-hidden="true" />
            </div>

            <strong>
              {events.length === 0
                ? "No events available"
                : "No matching events"}
            </strong>

            <p>
              {events.length === 0
                ? "The API returned no events. The database may be empty."
                : "Try another search term or change the selected filter."}
            </p>

            {(search || filter !== "All events") && (
              <button
                type="button"
                className="secondary-button"
                onClick={() => {
                  setSearch("");
                  setFilter("All events");
                }}
              >
                Clear filters
              </button>
            )}

            {apiError && events.length === 0 && (
              <button
                type="button"
                className="secondary-button"
                onClick={refreshNow}
              >
                <RefreshCw size={15} aria-hidden="true" />
                Retry connection
              </button>
            )}
          </div>
        ) : (
          <div className="table-scroll">
            <table className="events-table">
              <thead>
                <tr>
                  <th scope="col">Event</th>
                  <th scope="col">Severity</th>
                  <th scope="col">Source</th>
                  <th scope="col">Time</th>
                  <th scope="col">Level</th>
                </tr>
              </thead>

              <tbody>
                {filteredEvents.map((event) => (
                  <tr key={event.id}>
                    <td>
                      <div className="event-cell">
                        <span
                          className={`event-indicator indicator-${event.status.toLowerCase()}`}
                        />

                        <div className="event-copy">
                          <strong title={event.title}>{event.title}</strong>
                          <span title={event.description}>
                            {event.description}
                          </span>
                          <small>{event.id}</small>
                        </div>
                      </div>
                    </td>

                    <td>
                      <StatusBadge status={event.status} />
                    </td>

                    <td>
                      <span className="source-value" title={event.source}>
                        <Server size={14} aria-hidden="true" />
                        {event.source}
                      </span>
                    </td>

                    <td>
                      <span
                        className="time-value"
                        title={formatDateTime(event.time)}
                      >
                        {formatTime(event.time)}
                      </span>
                    </td>

                    <td>
                      <span className="level-value">{event.value}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        <footer className="panel-footer">
          <div className="footer-status">
            <span
              className={`mini-dot ${
                isConnected ? "mini-dot-online" : "mini-dot-offline"
              }`}
            />
            <span>
              {isConnected
                ? "Local API health check passed"
                : "Local API health not confirmed"}
            </span>
          </div>

          <span>Auto-refresh: 5 seconds</span>
        </footer>
      </section>

      <footer className="page-footer">
        <div>
          <Activity size={15} aria-hidden="true" />
          <span>Traffic Monitor</span>
        </div>

        <span>Local dashboard · Read-only event access</span>

        {health?.database && (
          <span className="database-name" title={health.database}>
            Database: {health.database}
          </span>
        )}
      </footer>
    </main>
  );
}

export default App;
