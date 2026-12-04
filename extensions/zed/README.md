# FlowyML Studio for Zed

Install the native extension and the optional project tasks from your SDK environment.

```sh
python -m pip install flowyml
flowyml zed install --project .
```

Restart Zed, trust the project, and open a Python file that defines a FlowyML pipeline. Source analysis uses Python 3.10 or later. The first graph opens in your browser and updates as you edit the pipeline or its imported steps. Click a node to inspect named inputs, outputs, cache settings and source. **Go to source** returns to the declaration in Zed. The same renderer powers Studio in VS Code.

Zed shows graph diagnostics in the editor. Hover over steps for their contracts, use Go to Definition on a named input to find its producer, and type `flowy-` for the shared Python snippets. **FlowyML: Open live graph** in Code Actions reopens the browser view. To open graphs manually, set `lsp.flowyml.initialization_options.autoShowGraph` to `false` in Zed settings.

Use **task: spawn** to inspect or run a pipeline. The tasks use an export named `job` by default. Select another factory or pipeline variable in the editor to use it instead. **FlowyML: Debug pipeline** runs the selected factory with Zed’s Python debugger and Studio’s local runner, including cached steps. Choose **Recent runs** at the top of the graph to open the same run inspector as VS Code. It shows step status on the recorded DAG, cache hits, runtime and memory, model training curves, dataset profiles, and a live log stream for a run or individual step. The project tasks also open terminal logs and the full SDK dashboard. Standalone Light supports local pipeline commands, and its terminal inspector is available with `flowyml-light[tui]`.

The extension uses the worktree’s `.venv` when present, then Python on the worktree’s PATH. Install `flowyml-notebook` in that environment for reactive cell graphs. **Open notebook** launches the Notebook application for Python, SQL, and Markdown cells. Zed’s Python REPL also runs individual Python `# %%` cells with a Jupyter kernel. Zed hosts diagnostics, navigation, snippets, terminal tasks and debugging. The interactive graph, recorded runs dashboard and full notebook editor open in the browser.

Each SDK release includes `flowyml-zed.zip` (native WASM extension, snippets, server and project templates) and `flowyml-studio.pyz` (portable analysis server). For an offline install use `flowyml zed install --archive /path/to/flowyml-zed.zip --project .`. Projects that already have a tasks or debug configuration can merge the relevant entries from the archive’s `project` folder. Light-only users can copy the archive’s extension manifest, WASM and snippets into Zed’s `extensions/installed/flowyml-studio` directory and the templates into their project’s `.zed` directory. The extension downloads the matching server from the SDK release on first use.

For development in this checkout, build with `cargo build --manifest-path extensions/zed/Cargo.toml --release --target wasm32-wasip2 --locked` and `python3.11 extensions/zed/package.py --wasm extensions/zed/target/wasm32-wasip2/release/flowyml_zed.wasm`. Install the resulting archive with `--archive` and use `--data-dir` to target a separate Zed profile.
