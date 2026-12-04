"""A line-delimited transport for one real FlowyML Notebook session per editor notebook."""

import json
import os
import sys
import traceback
from pathlib import Path


def main():
    # Keep kernel output and native-library prints out of the protocol stream.
    channel = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    requests = os.fdopen(os.dup(sys.stdin.fileno()), encoding="utf-8")
    with Path(os.devnull).open(encoding="utf-8") as empty:
        os.dup2(empty.fileno(), sys.stdin.fileno())
    sys.path.insert(0, str(Path.cwd()))

    def send(event, **fields):
        channel.write(json.dumps({"event": event, **fields}, default=str) + "\n")
        channel.flush()

    from flowyml_notebook.core import Notebook
    from flowyml_notebook.cells import Cell, CellType
    from flowyml_notebook.reactive import ReactiveGraph

    class EditorNotebook(Notebook):
        def execute_cell(self, cell_id):
            cell = self.notebook.get_cell(cell_id)
            if cell.cell_type != CellType.MARKDOWN:
                send("start", id=cell_id)
            result = super().execute_cell(cell_id)
            if cell.cell_type != CellType.MARKDOWN:
                outputs = [{"output_type": o.output_type, "data": o.to_dict()["data"]} for o in result.outputs]
                send("output", id=cell_id, result={"success": result.success, "outputs": outputs})
            return result

    notebook = EditorNotebook()

    def sync_cells(incoming):
        previous = {c.id: c for c in notebook.cells}
        old_code = {c.id: c.source for c in notebook.cells if c.cell_type == CellType.CODE}
        cells = []
        for item in incoming:
            cell_id, kind = item["id"], CellType(item["type"])
            cell = previous.get(cell_id)
            if cell is None or cell.cell_type != kind:
                cell = Cell(id=cell_id, cell_type=kind)
            cell.source = item["text"]
            cells.append(cell)
        notebook.notebook.cells = cells
        code = {c.id: c.source for c in cells if c.cell_type == CellType.CODE}
        graph = notebook.graph
        if hasattr(graph, "from_cells") and not old_code:
            notebook.graph = ReactiveGraph.from_cells(code.items())
        elif hasattr(graph, "reorder"):
            for cell_id in old_code.keys() - code.keys():
                graph.remove_cell(cell_id)
            for cell_id, source in code.items():
                if old_code.get(cell_id) != source:
                    graph.update_cell(cell_id, source)
            if list(old_code) != list(code):
                graph.reorder(code)
        else:
            # Older notebook installations only support building a graph cell by cell.
            notebook.graph = ReactiveGraph()
            for cell_id, source in code.items():
                notebook.graph.update_cell(cell_id, source)

    for line in requests:
        try:
            request = json.loads(line)
            sync_cells(request["cells"])
            if request["mode"] == "all":
                notebook.run()
            elif request["mode"] == "reactive":
                notebook.execute_cell_reactive(request["ids"][0])
            else:
                for cell_id in request["ids"]:
                    if not notebook.execute_cell(cell_id).success:
                        break
            send("done")
        except Exception:
            send("failure", message=traceback.format_exc())


if __name__ == "__main__":
    main()
