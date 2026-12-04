"""Configuration management for flowyml."""

import os
import yaml
from pathlib import Path
from typing import Any
from dataclasses import dataclass, field


_PATH_FIELDS = (
    "flowyml_home",
    "artifacts_dir",
    "metadata_db",
    "cache_dir",
    "runs_dir",
    "experiments_dir",
    "projects_dir",
    "checkpoint_dir",
)


@dataclass
class FlowymlConfig:
    """Global flowyml configuration."""

    # Storage paths
    flowyml_home: Path = field(default_factory=lambda: Path.home() / ".flowyml")
    artifacts_dir: Path = field(default_factory=lambda: Path(".flowyml/artifacts"))
    metadata_db: Path = field(default_factory=lambda: Path(".flowyml/metadata.db"))
    cache_dir: Path = field(default_factory=lambda: Path(".flowyml/cache"))
    runs_dir: Path = field(default_factory=lambda: Path(".flowyml/runs"))
    experiments_dir: Path = field(default_factory=lambda: Path(".flowyml/experiments"))
    projects_dir: Path = field(default_factory=lambda: Path(".flowyml/projects"))

    # Execution settings
    default_stack: str = "local"
    execution_mode: str = "local"  # local or remote
    remote_server_url: str = ""
    remote_ui_url: str = ""
    api_token: str | None = None
    remote_services: list[dict[str, str]] = field(default_factory=list)
    enable_caching: bool = True
    enable_checkpointing: bool = True  # Enable checkpointing by default
    enable_logging: bool = True
    pipeline_module: str | None = None
    log_level: str = "INFO"
    max_cache_size_mb: int = 10000  # 10GB default
    checkpoint_dir: Path = field(default_factory=lambda: Path(".flowyml/checkpoints"))

    # UI settings
    ui_host: str = "localhost"
    ui_port: int = 8080
    enable_ui: bool = False

    # Experiment tracking
    auto_log_params: bool = True
    auto_log_metrics: bool = True
    auto_log_artifacts: bool = True
    track_git: bool = True
    track_environment: bool = True

    # Performance settings
    max_parallel_steps: int = 4
    step_timeout_seconds: int = 3600  # 1 hour default
    retry_max_attempts: int = 3

    # Advanced settings
    debug_mode: bool = False
    strict_validation: bool = True
    allow_pickle: bool = True

    def __post_init__(self):
        """Ensure all paths are Path objects."""
        for field_name in _PATH_FIELDS:
            value = getattr(self, field_name)
            if not isinstance(value, Path):
                setattr(self, field_name, Path(value))

    def create_directories(self) -> None:
        """Create necessary directories."""
        self.flowyml_home.mkdir(parents=True, exist_ok=True)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.experiments_dir.mkdir(parents=True, exist_ok=True)
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)

        # Create metadata db parent dir
        self.metadata_db.parent.mkdir(parents=True, exist_ok=True)

    def to_dict(self) -> dict[str, Any]:
        """Convert config to dictionary."""
        return {
            "flowyml_home": str(self.flowyml_home),
            "artifacts_dir": str(self.artifacts_dir),
            "metadata_db": str(self.metadata_db),
            "cache_dir": str(self.cache_dir),
            "runs_dir": str(self.runs_dir),
            "experiments_dir": str(self.experiments_dir),
            "projects_dir": str(self.projects_dir),
            "checkpoint_dir": str(self.checkpoint_dir),
            "default_stack": self.default_stack,
            "execution_mode": self.execution_mode,
            "remote_server_url": self.remote_server_url,
            "remote_ui_url": self.remote_ui_url,
            "api_token": self.api_token,
            "remote_services": self.remote_services,
            "enable_caching": self.enable_caching,
            "enable_checkpointing": self.enable_checkpointing,
            "enable_logging": self.enable_logging,
            "pipeline_module": self.pipeline_module,
            "log_level": self.log_level,
            "max_cache_size_mb": self.max_cache_size_mb,
            "ui_host": self.ui_host,
            "ui_port": self.ui_port,
            "enable_ui": self.enable_ui,
            "auto_log_params": self.auto_log_params,
            "auto_log_metrics": self.auto_log_metrics,
            "auto_log_artifacts": self.auto_log_artifacts,
            "track_git": self.track_git,
            "track_environment": self.track_environment,
            "max_parallel_steps": self.max_parallel_steps,
            "step_timeout_seconds": self.step_timeout_seconds,
            "retry_max_attempts": self.retry_max_attempts,
            "debug_mode": self.debug_mode,
            "strict_validation": self.strict_validation,
            "allow_pickle": self.allow_pickle,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FlowymlConfig":
        """Create config from dictionary.

        Unknown keys are silently ignored to allow forward/backward
        compatibility with project-level flowyml.yaml files.
        """
        import dataclasses

        valid_fields = {f.name for f in dataclasses.fields(cls)}
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        return cls(**filtered)

    def save(self, path: Path | None = None) -> None:
        """Save config to file.

        Args:
            path: Path to save config (defaults to ~/.flowyml/config.yaml)
        """
        if path is None:
            path = self.flowyml_home / "config.yaml"

        path.parent.mkdir(parents=True, exist_ok=True)

        with open(path, "w") as f:
            yaml.dump(self.to_dict(), f, default_flow_style=False)

    @classmethod
    def load(cls, path: Path | None = None) -> "FlowymlConfig":
        """Load config from file.

        Args:
            path: Path to load config from (defaults to ~/.flowyml/config.yaml)

        Returns:
            Loaded FlowymlConfig instance
        """
        if path is None:
            path = Path.home() / ".flowyml" / "config.yaml"

        if not path.exists():
            # Return default config
            return cls()

        with open(path) as f:
            data = yaml.safe_load(f)

        return cls.from_dict(data)


# Global config instance
_global_config: FlowymlConfig | None = None


def get_config() -> FlowymlConfig:
    """Get global flowyml configuration.

    Config is loaded with the following priority:
    1. FLOWYML_CONFIG environment variable (explicit path)
    2. ./flowyml.yaml in current working directory (project-level)
    3. ./flowyml.yml in current working directory (project-level, alt extension)
    4. ~/.flowyml/config.yaml (user-level default)

    Returns:
        Global FlowymlConfig instance
    """
    global _global_config

    if _global_config is None:
        # Try to load from environment variable
        config_path = os.environ.get("FLOWYML_CONFIG")
        if config_path:
            _global_config = FlowymlConfig.load(Path(config_path))
        else:
            # Auto-discover project-level config (flowyml.yaml in CWD)
            project_yaml = Path.cwd() / "flowyml.yaml"
            project_yml = Path.cwd() / "flowyml.yml"

            if project_yaml.exists():
                _global_config = FlowymlConfig.load(project_yaml)
            elif project_yml.exists():
                _global_config = FlowymlConfig.load(project_yml)
            else:
                # Fall back to user-level default
                _global_config = FlowymlConfig.load()

        # Apply environment variable overrides
        env_config = get_env_config()
        for key, value in env_config.items():
            if hasattr(_global_config, key):
                setattr(_global_config, key, value)

        # Re-normalize paths after env var overrides (env vars are strings, not Path objects)
        _global_config.__post_init__()

        # Create necessary directories
        _global_config.create_directories()

    return _global_config


def set_config(config: FlowymlConfig) -> None:
    """Set global flowyml configuration.

    Args:
        config: FlowymlConfig instance to set as global
    """
    global _global_config
    _global_config = config
    _global_config.create_directories()


def reset_config() -> None:
    """Reset global configuration to defaults and apply environment variable overrides."""
    global _global_config
    _global_config = FlowymlConfig()

    # Apply environment variable overrides
    env_config = get_env_config()
    for key, value in env_config.items():
        if hasattr(_global_config, key):
            setattr(_global_config, key, value)

    # Re-normalize paths after env var overrides (env vars are strings, not Path objects)
    _global_config.__post_init__()

    _global_config.create_directories()


def update_config(**kwargs: Any) -> None:
    """Update global configuration with new values.

    Args:
        **kwargs: Configuration values to update
    """
    config = get_config()
    values = {k: Path(v) if k in _PATH_FIELDS else v for k, v in kwargs.items() if hasattr(config, k)}
    for key, value in values.items():
        setattr(config, key, value)


def load_project_config(project_dir: Path | None = None) -> dict[str, Any]:
    """Load project-specific configuration.

    Args:
        project_dir: Project directory (defaults to current directory)

    Returns:
        Project configuration dictionary
    """
    if project_dir is None:
        project_dir = Path.cwd()

    config_path = project_dir / "flowyml.yaml"
    if not config_path.exists():
        config_path = project_dir / "flowyml.yml"

    if not config_path.exists():
        return {}

    with open(config_path) as f:
        return yaml.safe_load(f) or {}


def save_project_config(config: dict[str, Any], project_dir: Path | None = None) -> None:
    """Save project-specific configuration.

    Args:
        config: Configuration dictionary
        project_dir: Project directory (defaults to current directory)
    """
    if project_dir is None:
        project_dir = Path.cwd()

    config_path = project_dir / "flowyml.yaml"

    with open(config_path, "w") as f:
        yaml.dump(config, f, default_flow_style=False)


# Environment variable helpers


def get_env_config() -> dict[str, Any]:
    """Get configuration from environment variables.

    Returns:
        Dictionary of configuration values from environment
    """
    env_config = {}

    # Map environment variables to config fields
    env_mappings = {
        "FLOWYML_HOME": "flowyml_home",
        "FLOWYML_ARTIFACTS_DIR": "artifacts_dir",
        "FLOWYML_METADATA_DB": "metadata_db",
        "FLOWYML_CACHE_DIR": "cache_dir",
        "FLOWYML_DEFAULT_STACK": "default_stack",
        "FLOWYML_EXECUTION_MODE": "execution_mode",
        "FLOWYML_REMOTE_SERVER_URL": "remote_server_url",
        "FLOWYML_REMOTE_UI_URL": "remote_ui_url",
        "FLOWYML_API_TOKEN": "api_token",
        "FLOWYML_SERVER_URL": "remote_server_url",  # Alias
        "FLOWYML_ENABLE_CACHING": "enable_caching",
        "FLOWYML_LOG_LEVEL": "log_level",
        "FLOWYML_UI_HOST": "ui_host",
        "FLOWYML_UI_PORT": "ui_port",
        "FLOWYML_DEBUG": "debug_mode",
    }

    for env_var, config_key in env_mappings.items():
        value = os.environ.get(env_var)
        if value is not None:
            # Convert booleans
            if value.lower() in ("true", "1", "yes"):
                value = True
            elif value.lower() in ("false", "0", "no"):
                value = False
            # Convert integers
            elif value.isdigit():
                value = int(value)

            env_config[config_key] = value

    return env_config


def init_config_from_env() -> FlowymlConfig:
    """Initialize configuration from environment variables.

    Returns:
        FlowymlConfig instance with values from environment
    """
    env_config = get_env_config()
    config = FlowymlConfig()

    for key, value in env_config.items():
        if hasattr(config, key):
            setattr(config, key, value)

    return config
