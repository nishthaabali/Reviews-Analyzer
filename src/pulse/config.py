"""Typed configuration: ``config.yaml`` + ``.env`` + ``PULSE_*`` env vars (architecture.md §7).

Precedence (highest first): explicit kwargs > environment variables > ``.env`` > ``config.yaml``
> defaults. Nested keys are overridden with a double underscore, e.g. ``PULSE_WINDOW__WEEKS=9``.

The only secret is the LLM provider key (``GROQ_API_KEY``, or ``ANTHROPIC_API_KEY`` when
``llm.provider`` is ``anthropic``). Google credentials belong to the MCP servers.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

from pulse.models import ProductInfo

DEFAULT_CONFIG_PATH = Path("config.yaml")
CONFIG_ENV_VAR = "PULSE_CONFIG"

Effort = Literal["low", "medium", "high", "xhigh", "max"]
LLMStage = Literal["profile", "themes", "classify", "quotes", "writer", "delivery", "smoke"]
Provider = Literal["groq", "anthropic"]


class ConfigError(RuntimeError):
    """Raised when the configuration file is missing or invalid."""


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProductConfig(_Section):
    name: str = "Groww"
    play_store_app_id: str = "com.nextbillion.groww"
    app_store_app_id: str | None = None
    country: str = "in"
    lang: str = "en"

    def info(self) -> ProductInfo:
        """What a new run records about the product it analyses (D9)."""
        return ProductInfo(name=self.name, package=self.play_store_app_id, country=self.country)


class WindowConfig(_Section):
    weeks: int = Field(default=10, ge=8, le=12, description="Review window, 8-12 weeks.")


CSV_FIELDS = ("review_id", "rating", "title", "text", "date", "app_version", "thumbs_up")
CSV_REQUIRED_FIELDS = ("rating", "text", "date")


class CSVImportConfig(_Section):
    """Fallback CSV import (EC-ING-12). Only the mapped columns are ever read."""

    path: Path | None = Field(
        default=None, description="CSV used as a fallback when live sources are short."
    )
    columns: dict[str, str | None] = Field(
        default_factory=lambda: {
            "review_id": "review_id",
            "rating": "rating",
            "title": None,
            "text": "text",
            "date": "date",
            "app_version": None,
            "thumbs_up": None,
        },
        description="RawReview field -> CSV header. None means the column is absent.",
    )
    date_format: str | None = Field(
        default=None, description="strptime format; None tries ISO-8601 and common formats."
    )
    naive_timezone: Literal["UTC", "IST"] = "IST"
    delimiter: str | None = Field(default=None, description="None sniffs , ; tab |")
    max_invalid_share: float = Field(default=0.10, ge=0, le=1)

    @field_validator("columns")
    @classmethod
    def _known_fields(cls, value: dict[str, str | None]) -> dict[str, str | None]:
        unknown = set(value) - set(CSV_FIELDS)
        if unknown:
            raise ValueError(f"unknown CSV mapping keys {sorted(unknown)}; allowed {CSV_FIELDS}")
        missing = [f for f in CSV_REQUIRED_FIELDS if not value.get(f)]
        if missing:
            raise ValueError(f"CSV mapping must name a column for {missing}")
        return value


class IngestConfig(_Section):
    page_size: int = Field(default=200, ge=1, le=200)
    max_pages: int = Field(default=100, ge=1)
    sleep_seconds: float = Field(default=1.0, ge=0)
    jitter_seconds: float = Field(default=0.5, ge=0)
    max_retries: int = Field(default=4, ge=0, le=10, description="Per page, with backoff.")
    backoff_base_seconds: float = Field(default=2.0, ge=0)
    backoff_max_seconds: float = Field(default=60.0, ge=0)
    min_reviews: int = Field(default=200, ge=0, description="Below this, try fallbacks.")
    low_sample_reviews: int = Field(default=30, ge=0, description="Flag the note below this.")
    abort_below_reviews: int = Field(default=10, ge=1, description="Abort the run below this.")
    app_store_max_pages: int = Field(default=10, ge=1, le=10)
    csv: CSVImportConfig = Field(default_factory=CSVImportConfig)

    def resolved(self, base: Path) -> IngestConfig:
        path = self.csv.path
        if path is None or path.is_absolute():
            return self
        csv = self.csv.model_copy(update={"path": (base / path).resolve()})
        return self.model_copy(update={"csv": csv})


class LanguageConfig(_Section):
    """Thresholds for the deterministic English-only filter (``pulse.clean.language``)."""

    max_non_latin_share: float = Field(default=0.0, ge=0, le=1)
    hinglish_min_markers: int = Field(default=2, ge=1)
    hinglish_min_share: float = Field(default=0.10, ge=0, le=1)
    min_english_share: float = Field(default=0.10, ge=0, le=1)
    min_tokens_for_english_check: int = Field(default=6, ge=1)


class CleanConfig(_Section):
    min_words: int = Field(
        default=9, ge=1, description="Keep reviews with at least this many words (> 8)."
    )
    strip_emoji: bool = True
    english_only: bool = True
    language: LanguageConfig = Field(default_factory=LanguageConfig)
    redact_names: bool = True
    spam_duplicate_threshold: int = Field(
        default=5, ge=2, description="Identical copies at or above this are flagged as spam."
    )


class ClusteringConfig(_Section):
    """Local embedding + k-means over-clustering (Phase 4, architecture.md §4.3)."""

    embedding_model: str = "BAAI/bge-small-en-v1.5"
    k: int = Field(default=12, ge=2, le=40, description="Over-cluster; the LLM merges to <= 5.")
    seed: int = 0
    reps_per_cluster: int = Field(default=8, ge=1, le=20)
    rep_max_words: int = Field(default=40, ge=8)
    rep_min_words: int = Field(default=8, ge=1, description="Shorter reviews are not examples.")
    top_terms: int = Field(default=10, ge=3, le=30)
    min_reviews: int = Field(
        default=30, ge=2, description="Below this, skip clustering (EC-CLU-01)."
    )
    reviews_per_cluster: int = Field(
        default=15, ge=2, description="k is capped at n // this, so low weeks get fewer clusters."
    )
    lopsided_share: float = Field(
        default=0.5, gt=0, le=1, description="A bigger cluster triggers one re-run with k + 4."
    )


class MaxTokensConfig(_Section):
    """Reply allowance per call, reasoning tokens included."""

    profile: int = Field(default=1500, ge=256)
    merge: int = Field(default=3500, ge=512)
    classify: int = Field(default=2500, ge=256)
    quotes: int = Field(default=1500, ge=256)
    writer: int = Field(default=3500, ge=512)


class AnalysisConfig(_Section):
    max_themes: int = Field(default=5, ge=1, le=5)
    top_themes: int = Field(default=3, ge=1)
    quotes: int = Field(default=3, ge=1)
    actions: int = Field(default=3, ge=1)
    max_words: int = Field(default=250, ge=50, le=250)
    clustering: ClusteringConfig = Field(default_factory=ClusteringConfig)
    classify_batch_size: int = Field(
        default=50, ge=1, le=200, description="Upper bound; packing also respects the budget."
    )
    reuse_previous_labels: bool = Field(
        default=True,
        description="Carry a review's label from the previous week when its text and theme "
        "(same id and name) are unchanged, so only new reviews go to the LLM.",
    )
    request_token_budget: int = Field(
        default=7500, ge=2000, description="Every LLM request, reply included, fits under this."
    )
    max_tokens: MaxTokensConfig = Field(default_factory=MaxTokensConfig)
    big_cluster_share: float = Field(
        default=0.08, gt=0, lt=1, description="Coverage guard (EC-CLU-03)."
    )
    min_theme_share: float = Field(default=0.03, ge=0, lt=1)
    other_share_target: float = Field(default=0.20, gt=0, lt=1)
    other_share_warn: float = Field(default=0.25, gt=0, lt=1)
    refine_rounds: int = Field(default=1, ge=0, le=3)
    spotcheck_size: int = Field(default=30, ge=0)
    quote_min_words: int = Field(default=8, ge=1, description="A quote is one whole sentence...")
    quote_max_words: int = Field(default=40, ge=5, description="...of 8-40 words (EC-QTE-09).")
    quote_candidates: int = Field(default=8, ge=1, le=20, description="Shown to the picker.")
    seed_themes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> AnalysisConfig:
        if self.top_themes > self.max_themes:
            raise ValueError("analysis.top_themes cannot exceed analysis.max_themes")
        if self.other_share_target > self.other_share_warn:
            raise ValueError("analysis.other_share_target cannot exceed other_share_warn")
        biggest = max(self.max_tokens.model_dump().values())
        if biggest >= self.request_token_budget:
            raise ValueError("analysis.max_tokens values must be below request_token_budget")
        return self


class PricingConfig(_Section):
    """USD per million tokens. Used only for the cost line in run summaries."""

    input: float = 4.00
    output: float = 20.00
    cache_read: float = 0.20
    cache_write: float = 5.00


# Per-provider defaults, used when config.yaml leaves ``llm.model`` / ``llm.pricing`` unset.
PROVIDER_DEFAULTS: dict[str, dict] = {
    # Groq list prices for openai/gpt-oss-120b; cached input is billed at 50%.
    "groq": {
        "model": "openai/gpt-oss-120b",
        "pricing": {"input": 0.33, "output": 0.71, "cache_read": 0.165, "cache_write": 0.0},
    },
    "anthropic": {
        "model": "claude-opus-5-5",
        "pricing": {"input": 4.00, "output": 20.00, "cache_read": 0.20, "cache_write": 5.00},
    },
}
GROQ_BASE_URL = "https://api.groq.com/openai/v1"


class EffortConfig(_Section):
    profile: Effort = "low"
    themes: Effort = "high"
    classify: Effort = "low"
    quotes: Effort = "medium"
    writer: Effort = "high"
    delivery: Effort = "low"
    smoke: Effort = "low"

    def for_stage(self, stage: LLMStage) -> Effort:
        return getattr(self, stage)


class LLMConfig(_Section):
    provider: Provider = "groq"
    model: str | None = Field(default=None, description="None picks the provider's default.")
    base_url: str | None = Field(default=None, description="Groq: None uses the public API.")
    max_retries: int = Field(default=4, ge=0, le=10)
    timeout_seconds: float = Field(default=600, gt=0)
    refusal_fallback: bool = Field(default=True, description="Anthropic only.")
    strict_json: bool = Field(
        default=True, description="Groq: constrained decoding against the JSON schema."
    )
    rate_limit_max_wait_seconds: float = Field(
        default=120,
        ge=0,
        description="Groq: wait this long at most for a rate-limit window; longer means quota "
        "is exhausted (e.g. the daily cap) and the stage stops so it can resume later.",
    )
    effort: EffortConfig = Field(default_factory=EffortConfig)
    pricing: PricingConfig | None = None

    @model_validator(mode="after")
    def _provider_defaults(self) -> LLMConfig:
        defaults = PROVIDER_DEFAULTS[self.provider]
        if self.model is None:
            self.model = defaults["model"]
        if self.pricing is None:
            self.pricing = PricingConfig(**defaults["pricing"])
        if self.provider == "groq" and self.base_url is None:
            self.base_url = GROQ_BASE_URL
        return self


class DeliveryConfig(_Section):
    """One master Google Doc, created once; each week is appended as a new section."""

    docs_mode: Literal["append_to_master_doc"] = "append_to_master_doc"
    master_doc: str | None = Field(
        default=None, description="Existing Doc ID or URL to append to; None = create once."
    )
    master_doc_title: str = "Groww Weekly Review Pulse"
    section_heading_format: str = "──── Week of {week_of} ({run_week}) ────"
    draft_to: str = "<your-alias>"
    subject_format: str = "Groww Review Pulse — Week of {week_of}"
    max_tool_calls: int = Field(default=6, ge=3, le=20)
    agent_max_tokens: int = Field(default=2000, ge=500, le=8000)

    @field_validator("draft_to")
    @classmethod
    def _single_recipient(cls, value: str) -> str:
        value = value.strip()
        if not value or any(sep in value for sep in (",", ";", " ")):
            raise ValueError("delivery.draft_to must be exactly one self/alias address")
        return value

    @property
    def draft_to_is_placeholder(self) -> bool:
        return self.draft_to.startswith("<")


#: The three MCP tools delivery uses. Code calls them by these names.
DELIVERY_TOOLS = ("create_doc", "append_to_doc", "create_draft")
#: Tools the gmail-docs server also exposes that must never reach the agent: sending mail,
#: and overwriting the master Doc (which is append-only).
FORBIDDEN_TOOLS = ("send_email", "replace_doc_content")


class MCPServerConfig(_Section):
    """The remote Docs + Gmail MCP server. Its bearer token comes from ``PULSE_MCP_TOKEN``
    in ``.env``, never from this file."""

    transport: Literal["streamable_http"] = "streamable_http"
    url: str = "<mcp-server-url>"
    timeout_seconds: float = Field(default=60.0, gt=0, le=300)
    connect_retries: int = Field(default=1, ge=0, le=3)

    @property
    def is_placeholder(self) -> bool:
        return self.url.startswith("<")


class MCPConfig(_Section):
    server: MCPServerConfig = Field(default_factory=MCPServerConfig)
    tool_allowlist: list[str] = Field(default_factory=lambda: list(DELIVERY_TOOLS))

    @field_validator("tool_allowlist")
    @classmethod
    def _safe_allowlist(cls, value: list[str]) -> list[str]:
        bad = [t for t in value if t in FORBIDDEN_TOOLS or "send" in t.lower()]
        if bad:
            raise ValueError(
                f"mcp.tool_allowlist must never include {bad}: delivery only creates drafts "
                "and appends to the master Doc"
            )
        missing = [t for t in DELIVERY_TOOLS if t not in value]
        if missing:
            raise ValueError(f"mcp.tool_allowlist is missing {missing}")
        return value


class AnalyticsConfig(_Section):
    """Dashboard analytics (Part 2): sample guards for weekly trends and featured reviews."""

    min_week_sample: int = Field(
        default=30, ge=1, description="Both weeks need this many processed reviews for a flag."
    )
    min_theme_week_count: int = Field(
        default=10, ge=1, description="The theme needs this many reviews in one of the weeks."
    )
    significant_change_pts: float = Field(
        default=0.05, gt=0, lt=1, description="Share change (fraction) that counts as a move."
    )
    featured_count: int = Field(default=5, ge=1, le=20, description="Featured reviews per kind.")
    featured_min_words: int = Field(default=12, ge=1)
    featured_max_words: int = Field(default=150, ge=1)

    @model_validator(mode="after")
    def _word_range(self) -> AnalyticsConfig:
        if self.featured_min_words > self.featured_max_words:
            raise ValueError("analytics.featured_min_words cannot exceed featured_max_words")
        return self


Weekday = Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
WEEKDAYS: tuple[str, ...] = Weekday.__args__  # type: ignore[attr-defined]


class ScheduleConfig(_Section):
    """When the automated weekly analysis runs, in IST. The only way an analysis starts.

    GitHub Actions fires these times (its cron lines must match them); the trigger route
    (``POST /api/v1/schedule/trigger``) acts only inside the window they define; the
    dashboard only displays them (``GET /status``). A run stopped by the Groq
    daily cap is resumed by the repeats: every ``retry_every_hours`` for ``retry_for_days``
    after the weekly start."""

    weekday: Weekday = "monday"
    time: str = Field(default="09:00", description="HH:MM, 24-hour, IST.")
    retry_every_hours: int = Field(default=3, ge=1, le=24)
    retry_for_days: int = Field(default=3, ge=1, le=6)

    @field_validator("time")
    @classmethod
    def _hhmm(cls, value: str) -> str:
        parts = value.strip().split(":")
        if (
            len(parts) != 2
            or not all(p.isdigit() and len(p) == 2 for p in parts)
            or int(parts[0]) > 23
            or int(parts[1]) > 59
        ):
            raise ValueError("schedule.time must be HH:MM (24-hour), e.g. 09:00")
        return value.strip()

    @property
    def weekday_index(self) -> int:
        """0 = Monday, as ``date.weekday()``."""
        return WEEKDAYS.index(self.weekday)


MIN_ADMIN_TOKEN_LENGTH = 32


class ApiConfig(_Section):
    """The dashboard's HTTP API (``pulse serve``). The admin token is ``PULSE_ADMIN_TOKEN``
    in ``.env``, never in this file."""

    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"],
        description="Browser origins allowed to call the API (the frontend's URLs).",
    )

    @field_validator("cors_origins")
    @classmethod
    def _no_wildcard(cls, value: list[str]) -> list[str]:
        if any(o.strip() == "*" for o in value):
            raise ValueError("api.cors_origins must list origins; '*' is not allowed")
        return [o.strip().rstrip("/") for o in value if o.strip()]


class ShareConfig(_Section):
    """Read-only stakeholder links (P16). Links point at the frontend, which calls the API."""

    frontend_base_url: str = Field(
        default="http://localhost:5173",
        description="The frontend's URL; links are <frontend_base_url>/share/<token>.",
    )
    default_days: int = Field(default=30, ge=1, le=365)
    max_days: int = Field(default=90, ge=1, le=365)
    rate_limit_per_minute: int = Field(
        default=60, ge=1, description="Requests per client IP per minute on /share routes."
    )

    @field_validator("frontend_base_url")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip().rstrip("/")

    @model_validator(mode="after")
    def _days(self) -> ShareConfig:
        if self.default_days > self.max_days:
            raise ValueError("share.default_days cannot exceed share.max_days")
        return self


class StorageConfig(_Section):
    data_dir: Path = Path("data")
    out_dir: Path = Path("out")
    db_path: Path = Path("data/pulse.db")
    retention_weeks: int = Field(default=12, ge=8)
    require_mount: Path | None = Field(
        default=None,
        description="Volume guard (deployment-plan R5): when set (Railway: /data), `pulse "
        "serve` refuses to start and `pulse doctor` reports an error unless this path is a "
        "mount point and db_path, data_dir and out_dir all lie under it.",
    )

    def resolved(self, base: Path) -> StorageConfig:
        """Return a copy with relative paths anchored at ``base`` (the config file's folder)."""

        def anchor(p: Path) -> Path:
            return p if p.is_absolute() else (base / p).resolve()

        return self.model_copy(
            update={
                "data_dir": anchor(self.data_dir),
                "out_dir": anchor(self.out_dir),
                "db_path": anchor(self.db_path),
                "require_mount": anchor(self.require_mount) if self.require_mount else None,
            }
        )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PULSE_",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        yaml_file=DEFAULT_CONFIG_PATH,
        yaml_file_encoding="utf-8",
    )

    groq_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("GROQ_API_KEY", "PULSE_GROQ_API_KEY"),
        description="Required when llm.provider is groq.",
    )
    anthropic_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("ANTHROPIC_API_KEY", "PULSE_ANTHROPIC_API_KEY"),
        description="Optional; without it the SDK's own credential resolution is used.",
    )
    admin_token: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("PULSE_ADMIN_TOKEN"),
        description="Bearer token for the dashboard API's admin routes (from .env).",
    )
    mcp_token: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("PULSE_MCP_TOKEN"),
        description="Bearer token for the remote MCP server (from .env).",
    )
    product: ProductConfig = Field(default_factory=ProductConfig)
    window: WindowConfig = Field(default_factory=WindowConfig)
    ingest: IngestConfig = Field(default_factory=IngestConfig)
    clean: CleanConfig = Field(default_factory=CleanConfig)
    analysis: AnalysisConfig = Field(default_factory=AnalysisConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    delivery: DeliveryConfig = Field(default_factory=DeliveryConfig)
    mcp: MCPConfig = Field(default_factory=MCPConfig)
    analytics: AnalyticsConfig = Field(default_factory=AnalyticsConfig)
    api: ApiConfig = Field(default_factory=ApiConfig)
    share: ShareConfig = Field(default_factory=ShareConfig)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)

    def llm_api_key(self) -> str | None:
        """The key for the configured ``llm.provider`` (None if not set)."""
        secret = self.groq_api_key if self.llm.provider == "groq" else self.anthropic_api_key
        return secret.get_secret_value() if secret else None

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            YamlConfigSettingsSource(settings_cls),
            file_secret_settings,
        )


def load_settings(
    config_path: str | os.PathLike[str] | None = None, **overrides: object
) -> Settings:
    """Load settings from ``config_path`` (or ``$PULSE_CONFIG``, or ``./config.yaml``).

    The ``.env`` file is read from the same folder as the config file, and relative storage
    paths are resolved against that folder, so the CLI behaves the same from any working dir.
    """
    path = Path(config_path or os.environ.get(CONFIG_ENV_VAR) or DEFAULT_CONFIG_PATH).resolve()
    if not path.is_file():
        raise ConfigError(f"Config file not found: {path}")

    bound = type(
        "BoundSettings",
        (Settings,),
        {
            "model_config": SettingsConfigDict(
                **{**Settings.model_config, "yaml_file": path, "env_file": path.parent / ".env"}
            )
        },
    )
    try:
        settings = bound(**overrides)
    except ValidationError as exc:
        raise ConfigError(f"Invalid configuration in {path}:\n{exc}") from exc

    settings.storage = settings.storage.resolved(path.parent)
    settings.ingest = settings.ingest.resolved(path.parent)
    return settings
