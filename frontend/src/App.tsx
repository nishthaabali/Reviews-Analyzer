import { QueryClientProvider } from "@tanstack/react-query";
import { useState } from "react";
import { BrowserRouter, Outlet, Route, Routes, useParams } from "react-router";

import { createQueryClient } from "./api/queries";
import {
  AnalyticsPage,
  NotFoundPage,
  OverviewPage,
  ReportsPage,
  ThemesPage,
  TrendsPage,
} from "./pages/Pages";
import { AppShell } from "./shell/AppShell";
import { WEEK_PATTERN } from "./shell/selection";

function WeekGuard() {
  const { week } = useParams();
  return week && WEEK_PATTERN.test(week) ? <Outlet /> : <NotFoundPage />;
}

/** Routes (implementation-plan.md §3.4). `/` follows the latest analysis; the rest are pinned. */
export function AppRoutes() {
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route index element={<OverviewPage />} />
        <Route path="analyses/:week" element={<WeekGuard />}>
          <Route index element={<OverviewPage />} />
          <Route path="themes/:themeId?" element={<ThemesPage />} />
          <Route path="analytics" element={<AnalyticsPage />} />
          <Route path="trends/:weekId?" element={<TrendsPage />} />
          <Route path="reports" element={<ReportsPage />} />
          <Route path="*" element={<NotFoundPage />} />
        </Route>
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  );
}

export function App() {
  const [queryClient] = useState(createQueryClient);
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </QueryClientProvider>
  );
}
