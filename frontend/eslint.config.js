import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import globals from "globals";
import tseslint from "typescript-eslint";

// The dashboard is view-only (implementation-plan.md D13): it must never reference an operator
// route (jobs, report re-delivery, delivery history, share-link management, pinned share links).
// esquery regexes can't contain "/", so "." stands in for it.
const OPERATOR_PATH =
  "/analysis-jobs|share-links|report.delivery|report.doc|report.draft|v1.reports|v1.share./";
const operatorMessage =
  "Operator routes are not for the dashboard: it only reads the public GET routes (api.md → Access).";

export default tseslint.config(
  { ignores: ["dist", "node_modules", "src/api/schema.d.ts", "playwright-report", "test-results"] },
  {
    files: ["**/*.{ts,tsx}"],
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    languageOptions: { ecmaVersion: 2023, globals: { ...globals.browser, ...globals.node } },
    plugins: { "react-hooks": reactHooks, "react-refresh": reactRefresh },
    rules: {
      ...reactHooks.configs.recommended.rules,
      "react-refresh/only-export-components": ["warn", { allowConstantExport: true }],
      "no-restricted-syntax": [
        "error",
        { selector: `Literal[value=${OPERATOR_PATH}]`, message: operatorMessage },
        { selector: `TemplateElement[value.raw=${OPERATOR_PATH}]`, message: operatorMessage },
      ],
    },
  },
  {
    // the guard and its tests have to name the operator paths they block; the operator
    // client is the one place that calls the three report-delivery routes, with the token
    files: ["src/api/guard.ts", "src/api/operator.ts", "src/**/*.test.{ts,tsx}", "e2e/**"],
    rules: { "no-restricted-syntax": "off" },
  },
  {
    // test helpers are not hot-reloaded
    files: ["src/test/**"],
    rules: { "react-refresh/only-export-components": "off" },
  },
);
