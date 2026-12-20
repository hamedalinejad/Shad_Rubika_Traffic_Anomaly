import { Component, StrictMode, type ErrorInfo, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import App from "./App.tsx";

type BoundaryState = { error: Error | null };

class DashboardErrorBoundary extends Component<{ children: ReactNode }, BoundaryState> {
  state: BoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): BoundaryState {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error("Dashboard render failure:", error, info.componentStack);
  }

  render() {
    if (this.state.error) {
      return (
        <main
          role="alert"
          style={{
            minHeight: "100vh",
            display: "grid",
            placeItems: "center",
            padding: 24,
            background: "#f4f7fb",
            color: "#172033",
            fontFamily: "Inter, system-ui, sans-serif",
          }}
        >
          <section
            style={{
              width: "min(680px, 100%)",
              padding: 28,
              border: "1px solid #d9e1ec",
              borderRadius: 18,
              background: "#ffffff",
              boxShadow: "0 18px 50px rgba(23, 32, 51, 0.08)",
            }}
          >
            <h1 style={{ margin: "0 0 10px", fontSize: 22 }}>Dashboard component error</h1>
            <p style={{ margin: "0 0 16px", lineHeight: 1.6 }}>
              A page or chart could not be rendered. The rest of the application has been protected
              from a full blank-screen failure. Reload the dashboard after checking the browser console.
            </p>
            <pre
              style={{
                maxHeight: 180,
                overflow: "auto",
                padding: 12,
                borderRadius: 10,
                background: "#f1f4f8",
                whiteSpace: "pre-wrap",
                overflowWrap: "anywhere",
              }}
            >
              {this.state.error.message}
            </pre>
            <button
              type="button"
              onClick={() => window.location.reload()}
              style={{
                marginTop: 8,
                padding: "10px 16px",
                border: 0,
                borderRadius: 9,
                background: "#1e5eff",
                color: "#fff",
                fontWeight: 600,
                cursor: "pointer",
              }}
            >
              Reload dashboard
            </button>
          </section>
        </main>
      );
    }
    return this.props.children;
  }
}

const rootElement = document.getElementById("root");
if (!rootElement) {
  throw new Error("Dashboard root element was not found.");
}

createRoot(rootElement).render(
  <StrictMode>
    <DashboardErrorBoundary>
      <App />
    </DashboardErrorBoundary>
  </StrictMode>,
);
