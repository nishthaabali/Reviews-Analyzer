"""Analytics service for the Pulsator dashboard (implementation-plan Part 2, P12).

One implementation for every number the dashboard shows, read from **finalised** runs only:

* :func:`analytics` - key metrics and Review Analytics, with optional filters;
* :func:`weekly_trends` / :func:`week_detail` - the Weekly Trends table (§2.5);
* :func:`theme_list` / :func:`theme_detail` - Themes & Insights;
* :func:`list_reviews` - the reviews behind any chart segment or theme;
* :func:`featured_reviews` / :func:`action_points` - what finalisation stored.

Finalising a run (:func:`pulse.analytics.finalize.finalize_run`) is the only writer here.
"""

from pulse.analytics.base import (
    AnalyticsError,
    FilterError,
    ItemNotFound,
    RunContext,
    RunNotFound,
    connect,
    finalized_runs,
    latest_finalized,
    load_run,
)
from pulse.analytics.evidence import action_points
from pulse.analytics.featured import featured_reviews
from pulse.analytics.filters import EMPTY_FILTER, ReviewFilter, compile_filter
from pulse.analytics.metrics import analytics
from pulse.analytics.reviews import list_reviews
from pulse.analytics.themes import split_description, theme_detail, theme_list
from pulse.analytics.weekly import week_detail, weekly_trends

__all__ = [
    "EMPTY_FILTER",
    "AnalyticsError",
    "FilterError",
    "ItemNotFound",
    "ReviewFilter",
    "RunContext",
    "RunNotFound",
    "action_points",
    "analytics",
    "compile_filter",
    "connect",
    "featured_reviews",
    "finalized_runs",
    "latest_finalized",
    "list_reviews",
    "load_run",
    "split_description",
    "theme_detail",
    "theme_list",
    "week_detail",
    "weekly_trends",
]
