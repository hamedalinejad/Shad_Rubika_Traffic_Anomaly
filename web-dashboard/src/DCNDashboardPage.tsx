import { SourceDashboardPage } from "./SourceDashboardPage";

export function DCNDashboardPage() {
  return <SourceDashboardPage dashboardType="dcn" />;
}

export function MciWanDashboardPage() {
  return <SourceDashboardPage dashboardType="mci-wan" />;
}

export function KeyhanDashboardPage() {
  return <SourceDashboardPage dashboardType="keyhan-users" />;
}
