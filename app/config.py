from functools import lru_cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _a(*names: str):
    return Field(default="", validation_alias=AliasChoices(*names))


class Settings(BaseSettings):
    """All values come from environment variables or .env. No secrets in code."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", populate_by_name=True)

    # --- Ollama (LLM) ---
    ollama_base_url: str = "http://host.docker.internal:11434"
    ollama_model_default: str = "llama3.2"
    ollama_model_light: str = ""
    ollama_timeout_s: int = 180

    # --- storage ---
    database_url: str = "sqlite:///./data/app.db"
    data_dir: str = "./data"
    output_dir: str = "./output/generated"

    # --- Atlassian (read-only, GET only) ---
    jira_url: str = ""
    jira_username: str = _a("jira_username", "jira_email")
    jira_api_token: str = ""
    confluence_url: str = ""
    confluence_username: str = _a("confluence_username", "confluence_email")
    confluence_api_token: str = ""
    confluence_cloud_id: str = ""

    # --- application under test (Playwright). Aliases match .env.us-qa ---
    app_url: str = _a("app_url", "base_url")
    app_username: str = _a("app_username", "login_username")
    app_password: str = _a("app_password", "login_password")
    app_allowed_domains: str = ""
    role_password_asmadmin: str = ""
    role_password_asmmrpfull: str = ""
    role_password_asmsupervisor: str = ""

    # --- MCP endpoints ---
    playwright_mcp_url: str = "http://mcp-playwright:8931/mcp"
    tools_mcp_url: str = "http://mcp-tools:8100/mcp"
    allow_docker_restart: bool = False

    # --- delivery / maintenance ---
    n8n_webhook_url: str = ""
    maintenance_token: str = ""

    # --- Requirement folder (Confluence sync target, or files placed by hand) ---
    requirement_dir: str = "./Requirement"
    sync_output_dir: str = "Use Cases"          # container folder inside requirement_dir (same as do-sync.js OUTPUT_DIR)
    sync_roots: str = ""                         # JSON array: [{"id","folder","skip":[...]}]
    sync_skip_contains: str = "credential"       # pages whose title contains this are never downloaded
    download_images: bool = True
    req_max_age_hours: int = 24

    # Application roles every ticket must be tested with (account names; passwords are never used in documents)
    app_roles: str = "asmadmin,asmmrpfull,asmsupervisor"
    app_nav_hint: str = ""
    app_flows_file: str = "config/app-flows.json"   # recorded navigation flows replayed by code        # optional: how the application menu is laid out, shown to the App Explorer

    # --- limits ---
    cache_ttl_days: int = 10
    max_attachment_mb: int = 10
    max_ticket_attachments_mb: int = 50
    max_confluence_pages: int = 50
    max_validate_rounds: int = 3

    def mandatory_roles(self) -> list[str]:
        return [r.strip() for r in self.app_roles.split(",") if r.strip()]

    def secret_values(self) -> list[str]:
        vals = [self.jira_api_token, self.confluence_api_token, self.app_password,
                self.maintenance_token, self.role_password_asmadmin, self.role_password_asmmrpfull,
                self.role_password_asmsupervisor]
        return [v for v in vals if v and len(v) >= 6]


@lru_cache
def get_settings() -> Settings:
    return Settings()
