"""Command groups for console help in every installation."""

COMMAND_GROUPS = (
    ("🚀 Quick Start", ("go", "stop", "status", "info", "tui")),
    ("⚡ Pipeline Execution", ("run", "inspect", "init", "runs", "sync", "logs", "step-runner")),
    ("📊 Data & Tracking", ("experiment", "models", "eval")),
    (
        "🔧 Infrastructure",
        ("stack", "docker", "config", "cache", "db", "schedule", "policy", "stack-gov"),
    ),
    ("🚢 Serving & Deployment", ("deploy", "serve", "deployment")),
    ("🌐 Services", ("ui", "zenml", "plugin", "vscode", "zed")),
)

SDK_COMMANDS = {command for _, group in COMMAND_GROUPS for command in group} - {"run", "inspect"}
