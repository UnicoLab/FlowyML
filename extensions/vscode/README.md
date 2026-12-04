# FlowyML Studio for VS Code

Open FlowyML notebooks as native VS Code notebooks and explore Python pipelines from the **FlowyML** activity bar.

For Light pipelines, opening the file previews steps discovered by `Pipeline("name")`, `Pipeline.discover(...)` or `auto_discover=True`. Select a step to inspect its **Context parameters** alongside its input and output artifacts. The preview reads declarations and includes unsaved edits. The **Build SDK graph** button resolves dynamically constructed jobs in trusted workspaces.

## Install

Download `flowyml-studio.vsix` from the FlowyML SDK release that includes Studio and choose **Extensions → … → Install from VSIX**. The SDK can also install the matching release asset.

```bash
flowyml vscode install
# Install a downloaded or locally built package
flowyml vscode install --vsix ./flowyml-studio.vsix
```

Install `flowyml` for tracked pipelines or `flowyml-light` for local pipeline graphs and debugging and `flowyml-notebook` for notebooks (use `flowyml-notebook[sql]` for SQL cells) in the Python environment that contains your project dependencies. Use **Python: Select Interpreter** if the Microsoft Python extension is installed, or set `flowyml.pythonPath` for the workspace folder. Local debugging uses Microsoft’s **Python Debugger** extension.

## Notebooks

Right-click a percent-format Python notebook in Explorer and choose **FlowyML: Open as FlowyML Notebook**. To create one, use **FlowyML: New Notebook** and save it as a `.py` file. Select the **FlowyML Notebook** kernel if prompted.

Edit Python, Markdown and SQL cells in place. **Run Cell** uses the current kernel state. **Run All** follows the notebook engine’s dependency order. **Run Cell and Dependents** updates downstream cells. **Show Notebook DAG** shows the variables connecting Python cells, including unsaved edits. Restarting or interrupting the kernel clears its Python state. Each open notebook has its own kernel. The source file retains the notebook header, cell IDs and names. Outputs live in the editor session.

## Pipelines

Open a Python file that declares FlowyML steps or a pipeline. **Live graph** opens beside the file and keeps keyboard focus in the editor. It follows unsaved edits, including edits to locally imported steps. Moving the cursor into a step highlights its node. Percent-format notebooks with the FlowyML header and native FlowyML notebooks open a live cell graph that follows cell selection.

The source preview connects declared outputs to matching inputs. A finding on a node also appears in VS Code’s **Problems** panel. Select the finding to go to its declaration. Studio checks missing inputs, duplicate step names and asset producers, and dependency cycles. For a close asset-name match it suggests the declared spelling. Use the pipeline selector when a file contains several pipelines. **Build SDK graph** resolves members chosen by runtime code.

Closing the preview dismisses it for the current file. Use **FlowyML: Show Live Graph** to reopen it, or turn off **FlowyML › Auto Show Graph** in Settings to open previews on demand.

![Python pipeline source and its live dependency graph open side by side](screenshots/automatic-preview.png)

Expand a Python file in the FlowyML sidebar to see decorated steps, pipeline objects and zero-argument factories. Select a step to open its definition. The source index reads Python syntax without importing the module. The **Show DAG**, **Run locally** and **Debug** actions appear above recognized pipeline declarations.

The automatic preview recognizes local FlowyML Light artifact declarations, including datasets, models, and metrics. It labels connections with their artifact names, follows parameter-to-artifact mappings, and recognizes inputs supplied directly to a pipeline. In notebooks, selecting a cell shows which earlier cell supplied each variable, including variables reassigned along the way.

**Show DAG** imports your selected entrypoint and asks the SDK to build the graph. The view shows dependencies across files, declared input and output assets, and graph validation errors. Select a node and choose **Go to source** to place a breakpoint. Click **Refresh** after editing the pipeline. Put executable script code under an `if __name__ == "__main__"` guard.

**Run locally** streams output into a VS Code task terminal. **Debug** launches the same local pipeline with the Python debugger so you can use breakpoints, the call stack and the variables panel. Debugging bypasses cached step outputs so breakpoints are reached. Both actions use the workspace folder as the working directory. Opening a DAG loads Python module and factory code. Python analysis and execution require a trusted workspace.

## Explore a DAG

Select a step or cell to see the asset or variable names on its incoming and outgoing connections. The inspector pairs each neighbor with the full names it produces or consumes. Click an upstream or downstream name, or use the arrow keys on a selected node. The layout can switch to top-down in a narrow editor so branching graphs keep readable labels.

Choose **Artifacts** to see a pipeline’s outputs as selectable nodes between their producers and consumers. In a notebook, the same control is labeled **Variables** and follows the actual writer of each read. Click a single-artifact wire or an input or output in the step inspector to trace it directly. **Fit artifact path** centers its producer and consumers. Pipeline inputs, unconnected inputs and final outputs have distinct labels.

Select a dataset, model, or metrics artifact to inspect its declared Python type and description. In a recorded execution, the same pane shows the stored artifact’s path, size, model architecture, training curves and dataset column statistics when available. Hover over a curve to read a sample. Click to pin it, use the arrow keys to step through samples, and press Escape to return to the latest observation. The Metrics tab uses the same controls for run metrics. Filter the dataset profile by column name or type, click a heading to sort, and select a column to inspect its range, mean and median when recorded. Choose **Open in run overview** for the full execution record. To start every new graph in artifact view, set `flowyml.graphView` to `artifacts`.

![Selecting a model in the artifact DAG highlights its producing and consuming steps](screenshots/artifact-lineage.png)

Search by step, cell, input, or output. **Enter** and **Shift+Enter** cycle through matches. **Fit graph** brings all nodes into view. Zoom in and drag the canvas or click the minimap to explore a larger graph. The motion control pauses the animated connections. Studio also follows reduced-motion and high-contrast preferences.

![A selected step, its incoming and outgoing connections, and the dependency inspector](screenshots/pipeline-dag.png)

[Watch the selected step’s connections animate](screenshots/dependency-flow.gif)

## Runs and logs

Open **Recent Runs** in the FlowyML sidebar and select an execution. The overview shows its recorded status, stack, timing, steps, metrics, and artifacts. An open overview watches an active run’s local record and keeps the selected tab when the status changes.

Choose **View DAG** on a run that recorded its graph. Each node shows the step’s execution status and elapsed time when available. Running steps pulse. An active connection animates and a skipped branch stays dashed. Selecting a failed node shows its recorded error and offers actions for its step logs and source. **Run overview** takes you back to the tab you were using.

Expand a step to see its inputs, outputs, and errors. **Failed only** narrows the timeline to failures. **Find source** looks up the step in the current workspace and offers a choice when several definitions match. **Follow step logs** streams that step into a VS Code terminal. **Follow logs** shows job and worker output for the whole run. **Open JSON** opens the complete SDK record. These actions use the selected run’s project and the SDK’s configured provider credentials.

![A failed run with its error expanded, step duration bars and log actions](screenshots/run-overview.png)

## Inspect artifacts and performance

Select an input or output in a recorded DAG to inspect its artifact. The **Artifacts** tab shows the producer, declared output, storage location and size when recorded. Model artifacts can show their framework, architecture, parameter count, input and output shapes, and per-epoch training curves. Dataset artifacts can show row and column counts and per-column statistics such as minimum, median, mean and maximum. The inspector reads recorded metadata without loading the model or dataset into the editor.

![Recorded model architecture, parameter count, training loss and validation loss](screenshots/model-inspector.png)

Source previews show declared cache policy and resource requests. For an execution, the timeline and DAG show recorded cache hits, durations and available worker measurements. Local steps record process resident memory at completion and process CPU time across the execution interval. A dashboard heartbeat can supply a running worker’s latest CPU and memory sample. Parallel steps in one worker share the process. Provider resource requests appear as separate fields.

## Python snippets

Type a prefix in a Python editor or use **Snippets: Insert Snippet**. Tab moves between editable fields.

| Prefix | Inserts |
| --- | --- |
| `flowy-pipeline` | A runnable two-step pipeline with connected inputs and outputs |
| `flowy-step` | A decorated transformation with named assets |
| `flowy-dataset` | A step returning a profiled dataset |
| `flowy-model` | A model return value with training history for a training step |
| `flowy-notebook` | A percent-format notebook with two linked cells |

## Build from source

Build the extension from `extensions/vscode` with Node.js 24.

```bash
npm ci
npm test
npm run package
code --install-extension dist/flowyml-studio.vsix
```

To test an installed VSIX in an isolated VS Code profile, install the SDK and `flowyml-notebook[sql]` in one environment and run `npm run test:host`. Set `FLOWYML_TEST_PYTHON` to that interpreter and optionally `VSCODE_EXECUTABLE_PATH` to an existing VS Code executable. Set `FLOWYML_TEST_DEBUG=1` to also test stepping through a Python breakpoint. For each SDK release, CI checks out the tag, stamps its version into Studio, verifies the archive against the SDK version, tests the installed package in VS Code, and attaches `flowyml-studio.vsix` to that GitHub release. The Studio workflow also supports attaching the package to an existing SDK release by tag.
