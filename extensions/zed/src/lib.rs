use std::{env, fs, path::Path};
use zed_extension_api::{self as zed, settings::LspSettings, LanguageServerId, Worktree};

struct FlowyStudio;

impl zed::Extension for FlowyStudio {
    fn new() -> Self {
        Self
    }

    fn language_server_command(
        &mut self,
        id: &LanguageServerId,
        worktree: &Worktree,
    ) -> zed::Result<zed::Command> {
        let settings = LspSettings::for_worktree(id.as_ref(), worktree)?;
        if let Some(binary) = settings.binary {
            if let Some(command) = binary.path {
                return Ok(zed::Command {
                    command,
                    args: binary.arguments.unwrap_or_default(),
                    env: binary.env.unwrap_or_default().into_iter().collect(),
                });
            }
        }
        let python = if worktree.read_text_file(".venv/pyvenv.cfg").is_ok() {
            let binary = if zed::current_platform().0 == zed::Os::Windows {
                ".venv/Scripts/python.exe"
            } else {
                ".venv/bin/python"
            };
            Path::new(&worktree.root_path())
                .join(binary)
                .to_string_lossy()
                .into_owned()
        } else {
            worktree
                .which("python3")
                .or_else(|| worktree.which("python"))
                .ok_or("Select a Python 3.10+ environment for FlowyML Studio in Zed.")?
        };
        let version = env!("FLOWYML_STUDIO_VERSION");
        let archive = format!("flowyml-studio-{version}.pyz");
        if !Path::new(&archive).is_file() {
            zed::set_language_server_installation_status(
                id,
                &zed::LanguageServerInstallationStatus::Downloading,
            );
            let url = format!("https://github.com/UnicoLab/FlowyML/releases/download/v{version}/flowyml-studio.pyz");
            let temporary = format!("{archive}.download");
            zed::download_file(&url, &temporary, zed::DownloadedFileType::Uncompressed)?;
            fs::rename(temporary, &archive).map_err(|error| error.to_string())?;
        }
        let path = env::current_dir()
            .map_err(|error| error.to_string())?
            .join(archive);
        Ok(zed::Command {
            command: python,
            args: vec!["-I".into(), path.to_string_lossy().into_owned()],
            env: vec![],
        })
    }

    fn language_server_initialization_options(
        &mut self,
        id: &LanguageServerId,
        worktree: &Worktree,
    ) -> zed::Result<Option<zed::serde_json::Value>> {
        Ok(LspSettings::for_worktree(id.as_ref(), worktree)?.initialization_options)
    }
}

zed::register_extension!(FlowyStudio);
