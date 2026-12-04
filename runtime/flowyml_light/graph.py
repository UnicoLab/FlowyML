"""Graph Module - DAG construction and analysis for pipelines."""

from collections import defaultdict, deque
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any


@dataclass
class Node:
    """A node in the pipeline DAG."""

    name: str
    step: Any  # Step object
    inputs: list[str]
    outputs: list[str]

    def __hash__(self):
        return hash(self.name)

    def __eq__(self, other):
        return isinstance(other, Node) and self.name == other.name


class DAG:
    """Directed Acyclic Graph for pipeline execution planning."""

    def __init__(self):
        self.nodes: dict[str, Node] = {}
        self.edges: dict[str, set[str]] = defaultdict(set)  # node -> dependencies
        self.reverse_edges: dict[str, set[str]] = defaultdict(set)  # node -> dependents
        self.asset_producers: dict[str, str] = {}  # asset -> producing node
        self.asset_consumers: dict[str, set[str]] = defaultdict(set)  # asset -> consuming nodes

    def add_node(self, node: Node) -> None:
        """Add a node to the graph."""
        self.nodes[node.name] = node

        # Track asset production
        for output in node.outputs:
            self.asset_producers[output] = node.name

        # Track asset consumption
        for input_asset in node.inputs:
            self.asset_consumers[input_asset].add(node.name)

    def build_edges(self) -> None:
        """Build edges based on asset dependencies."""
        for node_name, node in self.nodes.items():
            for input_asset in node.inputs:
                if input_asset in self.asset_producers:
                    producer = self.asset_producers[input_asset]
                    self.edges[node_name].add(producer)
                    self.reverse_edges[producer].add(node_name)

    def topological_sort(self) -> list[Node]:
        """Return nodes in topological order (dependencies before dependents).

        Returns:
            List of nodes in execution order

        Raises:
            ValueError: If graph contains cycles
        """
        in_degree = {name: len(deps) for name, deps in self.edges.items()}

        # Add nodes with no dependencies
        for name in self.nodes:
            if name not in in_degree:
                in_degree[name] = 0

        # Find starting nodes (no dependencies)
        queue = deque([name for name, degree in in_degree.items() if degree == 0])
        result = []
        declaration_order = {name: index for index, name in enumerate(self.nodes)}

        while queue:
            node_name = queue.popleft()
            result.append(self.nodes[node_name])

            # Reduce in-degree for dependent nodes
            for dependent in sorted(self.reverse_edges[node_name], key=declaration_order.__getitem__):
                in_degree[dependent] -= 1
                if in_degree[dependent] == 0:
                    queue.append(dependent)

        if len(result) != len(self.nodes):
            raise ValueError("Pipeline contains cycles!")

        return result

    def get_dependencies(self, node_name: str) -> set[str]:
        """Get direct dependencies of a node."""
        return self.edges.get(node_name, set())

    def get_dependents(self, node_name: str) -> set[str]:
        """Get direct dependents of a node."""
        return self.reverse_edges.get(node_name, set())

    def get_all_dependencies(self, node_name: str) -> set[str]:
        """Get all transitive dependencies of a node."""
        visited = set()
        queue = deque([node_name])

        while queue:
            current = queue.popleft()
            if current in visited:
                continue
            visited.add(current)

            for dep in self.edges.get(current, set()):
                if dep not in visited:
                    queue.append(dep)

        visited.discard(node_name)
        return visited

    def get_all_dependents(self, node_name: str) -> set[str]:
        """Get all transitive dependents of a node."""
        visited = set()
        queue = deque([node_name])

        while queue:
            current = queue.popleft()
            if current in visited:
                continue
            visited.add(current)

            for dep in self.reverse_edges.get(current, set()):
                if dep not in visited:
                    queue.append(dep)

        visited.discard(node_name)
        return visited

    def validate(self, external_inputs: Collection[str] = ()) -> tuple[list[str], list[str]]:
        """Validate the graph for errors and warnings.

        Returns:
            Tuple of (errors, warnings) — both are lists of strings.
            For backward compatibility, iterating over the result still works
            since errors are the primary concern.
        """
        errors = []
        warnings = []

        # Check for undefined inputs
        for node_name, node in self.nodes.items():
            for input_asset in node.inputs:
                if input_asset not in self.asset_producers and input_asset not in external_inputs:
                    errors.append(
                        f"Node '{node_name}' requires undefined asset '{input_asset}'",
                    )

        # Check for cycles
        try:
            self.topological_sort()
        except ValueError as e:
            errors.append(str(e))

        # Check for duplicate outputs
        output_counts = defaultdict(int)
        for node in self.nodes.values():
            for output in node.outputs:
                output_counts[output] += 1

        for output, count in output_counts.items():
            if count > 1:
                errors.append(f"Multiple nodes produce asset '{output}'")

        # Dead node detection: outputs not consumed by any downstream step
        all_consumed_assets = set()
        for node in self.nodes.values():
            all_consumed_assets.update(node.inputs)

        for node_name, node in self.nodes.items():
            for output_asset in node.outputs:
                if output_asset not in all_consumed_assets:
                    # Check if this is a terminal/leaf node — if so, it's likely
                    # a pipeline endpoint and is OK
                    dependents = self.get_dependents(node_name)
                    if dependents:
                        # Has dependents but this specific output is unused
                        warnings.append(
                            f"Dead output: asset '{output_asset}' from node "
                            f"'{node_name}' is never consumed by any downstream step",
                        )

        # Unreachable node detection: nodes not reachable from root nodes
        root_nodes = {name for name, node in self.nodes.items() if not self.edges.get(name)}

        reachable = set()
        visit_queue = deque(root_nodes)
        while visit_queue:
            current = visit_queue.popleft()
            if current in reachable:
                continue
            reachable.add(current)
            for dep in self.reverse_edges.get(current, set()):
                if dep not in reachable:
                    visit_queue.append(dep)

        unreachable = set(self.nodes.keys()) - reachable
        for node_name in unreachable:
            warnings.append(
                f"Unreachable node: '{node_name}' cannot be reached from any root node and will never execute",
            )

        return errors, warnings

    def visualize(self) -> str:
        """Generate a simple text visualization of the DAG."""
        lines = ["Pipeline DAG:"]
        lines.append("=" * 50)

        try:
            sorted_nodes = self.topological_sort()
            for i, node in enumerate(sorted_nodes, 1):
                deps = self.get_dependencies(node.name)
                deps_str = ", ".join(sorted(deps)) if deps else "none"
                lines.append(f"{i}. {node.name}")
                lines.append(f"   Inputs: {node.inputs}")
                lines.append(f"   Outputs: {node.outputs}")
                lines.append(f"   Dependencies: {deps_str}")
                lines.append("")
        except ValueError as e:
            lines.append(f"ERROR: {e}")

        return "\n".join(lines)
