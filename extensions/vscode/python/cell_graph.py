"""Build the notebook runtime's dependency graph from the current editor buffers."""

import json
import sys

from flowyml_notebook.reactive import ReactiveGraph


def cell_graph(source):
    cells = {str(c["index"]): c for c in source["cells"] if c["type"] == "code"}
    if hasattr(ReactiveGraph, "from_cells"):
        graph = ReactiveGraph.from_cells((key, cell["text"]) for key, cell in cells.items())
    else:
        graph = ReactiveGraph()
        for key, cell in cells.items():
            graph.update_cell(key, cell["text"])
    nodes = []
    for key, info in graph.to_dict()["cells"].items():
        cell = cells[key]
        nodes.append(
            {
                "name": key,
                "label": cell["name"] or f"Cell {cell['index'] + 1}",
                "cell": cell["index"],
                "inputs": info["reads"],
                "outputs": info["writes"],
                "dependencies": info["upstream"],
                "inputProducers": info.get("input_producers"),
            },
        )
    return {"name": source["name"], "unit": "cell", "nodes": nodes, "errors": []}


if __name__ == "__main__":
    json.dump(cell_graph(json.load(sys.stdin)), sys.stdout)
