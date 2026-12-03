---
name: "Pulsator Design System"
description: "A dark-mode B2B SaaS analytics design system for Pulsator, prioritizing scannable data density, semantic sentiment clarity, and structured hierarchy."
---

## Overview

Pulsator is a product review intelligence platform built for Product Managers, growth teams, and business stakeholders. The interface embodies a **clean, minimal, modern B2B SaaS** aesthetic—focused on precision, readability, and information density over visual decoration.

The design avoids excessive gradients, decorative illustrations, or oversized marketing typography. Instead, it relies on a disciplined dark neutral canvas, subtle tonal surface elevation, crisp hairline borders, and a strict semantic color system that makes positive, neutral, and negative customer sentiment immediately distinguishable across charts, tables, and quote cards.

## Colors

The palette pairs a deep slate-navy neutral surface hierarchy with a calm, focused cobalt-blue primary accent (`primary`) and a dedicated three-state sentiment palette (`positive`, `neutral-sentiment`, `negative`) for customer feedback analysis.

- **Surfaces & Depth:** Deep slate neutrals (`#10131A` base canvas, `#0B0E15` recessed sidebar/lowest tier, `#191B23` to `#272A31` elevated cards and panels) eliminate harsh pure-black halation while maintaining crisp contrast for dense tables and charts.
- **Primary Accent:** Soft cobalt (`#ADC6FF`) for active navigation states, key interactive controls, and primary metrics, paired with `#4D8EFF` (`primary-container`) for high-emphasis CTAs.
- **Sentiment System:** Consistent across all charts, badges, and theme cards:
  - **Positive:** Emerald (`#34D399`) on `#064E3B` container.
  - **Neutral / Mixed:** Amber (`#FBBF24`) on `#78350F` container.
  - **Negative:** Rose (`#FB7185`) on `#881337` container.

```yaml
colors:
  primary: "#ADC6FF"
  on-primary: "#002E6A"
  primary-container: "#4D8EFF"
  on-primary-container: "#001C46"
  secondary: "#B1C6F9"
  on-secondary: "#182F59"
  secondary-container: "#304671"
  on-secondary-container: "#9FB5E7"
  tertiary: "#FFB786"
  on-tertiary: "#502400"
  tertiary-container: "#DF7412"
  on-tertiary-container: "#351600"
  error: "#FFB4AB"
  on-error: "#690005"
  error-container: "#93000A"
  on-error-container: "#FFDAD6"
  positive: "#34D399"
  on-positive: "#022C22"
  positive-container: "#064E3B"
  on-positive-container: "#A7F3D0"
  neutral-sentiment: "#FBBF24"
  on-neutral-sentiment: "#451A03"
  neutral-sentiment-container: "#78350F"
  on-neutral-sentiment-container: "#FDE68A"
  negative: "#FB7185"
  on-negative: "#4C0519"
  negative-container: "#881337"
  on-negative-container: "#FECDD3"
  background: "#10131A"
  on-background: "#E1E2EC"
  surface: "#10131A"
  surface-dim: "#10131A"
  surface-bright: "#363941"
  surface-container-lowest: "#0B0E15"
  surface-container-low: "#191B23"
  surface-container: "#1D2027"
  surface-container-high: "#272A31"
  surface-container-highest: "#32353C"
  on-surface: "#E1E2EC"
  surface-variant: "#424754"
  on-surface-variant: "#C2C6D6"
  outline: "#8C909F"
  outline-variant: "#424754"
  inverse-surface: "#E1E2EC"
  inverse-on-surface: "#2E3038"
  inverse-primary: "#005AC2"
  shadow: "#000000"
  scrim: "#000000"
```

## Typography

Pulsator uses a technical, high-legibility three-font pairing: **Mulish** for section headings and KPI figures, **Instrument Sans** for dense UI labels, body copy, and customer quotes, and **Spline Sans Mono** for timestamps, week ranges, percentages, and tabular identifiers.

All numerical metrics, ratings, percentages, and table columns use `tabular-nums` so figures align vertically when scanning.

```yaml
typography:
  display-sm:
    fontFamily: "Mulish"
    fontSize: 32px
    fontWeight: 700
    lineHeight: 38px
    letterSpacing: -0.5px
  headline-lg:
    fontFamily: "Mulish"
    fontSize: 24px
    fontWeight: 700
    lineHeight: 32px
    letterSpacing: -0.25px
  headline-md:
    fontFamily: "Mulish"
    fontSize: 18px
    fontWeight: 700
    lineHeight: 24px
    letterSpacing: -0.15px
  headline-sm:
    fontFamily: "Mulish"
    fontSize: 15px
    fontWeight: 600
    lineHeight: 22px
    letterSpacing: 0px
  title-md:
    fontFamily: "Instrument Sans"
    fontSize: 14px
    fontWeight: 600
    lineHeight: 20px
    letterSpacing: 0px
  body-md:
    fontFamily: "Instrument Sans"
    fontSize: 13px
    fontWeight: 400
    lineHeight: 20px
    letterSpacing: 0px
  body-sm:
    fontFamily: "Instrument Sans"
    fontSize: 12px
    fontWeight: 400
    lineHeight: 18px
    letterSpacing: 0.1px
  label-lg:
    fontFamily: "Instrument Sans"
    fontSize: 13px
    fontWeight: 600
    lineHeight: 18px
    letterSpacing: 0.1px
  label-md:
    fontFamily: "Instrument Sans"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0.2px
  label-sm:
    fontFamily: "Instrument Sans"
    fontSize: 11px
    fontWeight: 500
    lineHeight: 14px
    letterSpacing: 0.3px
  mono-sm:
    fontFamily: "Spline Sans Mono"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0px
```

## Layout & Spacing

Pulsator is a **desktop-first B2B SaaS application** (`1280px+`) built on a persistent application shell:
- **Left Sidebar Navigation (`240px` fixed width):** Houses the Pulsator brand mark, primary 6-section navigation (`Overview`, `Themes & Insights`, `Review Analytics`, `Weekly Trends`, `Action Plan`, `Reports & Exports`), and a compact product context footer.
- **Top Navigation Bar (`64px` height):** Displays the selected product (`FinFlow` with app icon), the exact 12-week analysis window (`Sep 9 – Dec 1, 2026`), the last updated timestamp, and the primary `Run Analysis` action button.
- **Main Content Canvas:** Fluid 12-column CSS Grid inside a comfortable `24px`–`32px` outer padding, using a strict `4px` / `8px` spacing scale.

```yaml
spacing:
  gutter-xs: 4px
  gutter-sm: 8px
  gutter-md: 12px
  gutter-lg: 16px
  gutter-xl: 24px
  section: 32px
  page-margin: 24px
```

## Elevation & Depth

Hierarchy is communicated through **tonal surface layering** and **low-contrast hairline borders** (`outline-variant` at `1px`), rather than heavy drop shadows or glassmorphism:
- **Base Shell:** `surface-container-lowest` (`#0B0E15`) for the persistent sidebar, `surface` (`#10131A`) for the main workspace background.
- **Primary Cards & Panels:** `surface-container-low` (`#191B23`) or `surface-container` (`#1D2027`) with a `1px solid` `outline-variant` border.
- **Interactive / Nested Surfaces:** `surface-container-high` (`#272A31`) for table headers, hover states, and quote callouts.
- **No decorative blurs or heavy shadows:** Keep surfaces crisp and flat so data visualizations and typography carry the visual weight.

## Shapes

Cards, panels, and controls use clean, disciplined corner radii that feel technical and structured rather than overly soft.

```yaml
rounded:
  sm: 4px
  DEFAULT: 8px
  md: 10px
  lg: 12px
  xl: 16px
  full: 9999px
```

## Motion & Micro-interaction

Motion is crisp, fast, and strictly functional—confirming state transitions without slowing down analytical workflows.

```yaml
motion:
  state-change:
    duration: 120ms
    delay: 0ms
    timingFunction: ease-out
  surface-enter:
    duration: 200ms
    delay: 0ms
    timingFunction: cubic-bezier(0.2, 0, 0, 1)
  surface-exit:
    duration: 150ms
    delay: 0ms
    timingFunction: cubic-bezier(0.3, 0, 1, 1)
```

## Voice & Content Strategy

- **Tone:** Direct, analytical, and evidence-based. No marketing fluff or buzzwords ("Seamlessly", "Reimagine", "Elevate").
- **Capitalisation:** Sentence case for section descriptions and table cells; Title Case for navigation items, page titles, and theme names.
- **Data Integrity:** Always distinguish **Total Reviews Collected** (`12,500`) from **Reviews Processed** (`10,850`) and **Reviews Excluded** (`1,650`). Average rating (`3.8 / 5.0`) is always explicitly labeled as calculated from processed reviews only.
- **Quotes:** Customer review quotes are always presented verbatim with their original star rating, review date, and associated theme.
- **Sample Data Notice:** All figures and quotes for `FinFlow` are illustrative placeholder data.

## Components

Component implementations live as individual HTML sticker sheet files in
`components/`. Each file contains the canonical, styled HTML components with
`<!-- COMPONENT: name -->` comment markers. Read each file before use.

- **Badge** → `@components/badge.html` — `badge-numeric`, `badge-dot`
- **Button** → `@components/button.html` — `button-primary`, `button-icon`, `button-with-icon`
- **Card** → `@components/card.html` — `card-elevated`, `card-action`, `card-interactive`, `card-interactive-2`
- **Table** → `@components/table.html` — `table-standard`, `table-interactive`, `table-selectable`
