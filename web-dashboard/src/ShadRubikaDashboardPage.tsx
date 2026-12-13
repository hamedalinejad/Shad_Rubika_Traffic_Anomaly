import { memo } from "react";
import { SourceDashboardPage } from "./SourceDashboardPage";

/** Avoid re-rendering the live charts when only the global Collector status poll changes. */
export const ShadRubikaDashboardPage = memo(function ShadRubikaDashboardPage() {
  return <SourceDashboardPage dashboardType="shad-rubika" />;
});
