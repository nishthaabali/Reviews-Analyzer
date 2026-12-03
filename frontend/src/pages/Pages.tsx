/**
 * The dashboard's pages (implementation-plan.md §3.4–3.5), one module each.
 */
import { ErrorPanel } from "../components/ErrorPanel";
import { PageHeader } from "./AnalysisPage";

export { AnalyticsPage } from "./AnalyticsPage";
export { OverviewPage } from "./OverviewPage";
export { ReportsPage } from "./ReportsPage";
export { ThemesPage } from "./ThemesPage";
export { TrendsPage } from "./TrendsPage";

export function NotFoundPage() {
  return (
    <>
      <PageHeader title="Page not found" />
      <ErrorPanel error={new Error("This address isn't a page of the dashboard.")} />
    </>
  );
}
