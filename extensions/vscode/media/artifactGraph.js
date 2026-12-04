'use strict';

// Each writer has its own output even when a notebook or pipeline reuses the same port name.
function artifactGraph(data) {
    const source = new Map(data.nodes.map((n) => [n.name, n]));
    let prefix = '@flowyml:artifact:';
    while (data.nodes.some((n) => n.name.startsWith(prefix))) prefix += ':';
    const nodes = data.nodes.map((n) => ({ ...n, dependencies: [] }));
    const assets = new Map(),
        ports = new Map();
    const records = new Map((data.artifacts || []).map((a) => [a.key, a]));
    const owners = new Map();
    for (const n of data.nodes) {
        ports.set(n.name, { Inputs: new Map(), Outputs: new Map() });
        for (const name of new Set(n.outputs)) {
            const listed = owners.get(name) || [];
            listed.push(n.name);
            owners.set(name, listed);
        }
    }

    function asset(name, owner, reader) {
        const id = prefix + JSON.stringify([owner, name]);
        let node = assets.get(id);
        const producer = source.get(owner);
        if (!node) {
            const recorded = (producer?.artifacts || [])
                .filter((a) => a.direction === 'Outputs' && a.name === name)
                .map((a) => records.get(a.key))
                .filter(Boolean);
            const declared =
                producer?.portDetails?.[name] || reader?.portDetails?.[name] || data.portDetails?.[name];
            const origin =
                owner !== null ? 'output' : data.pipelineInputs?.includes(name) ? 'input' : 'unresolved';
            node = {
                name: id,
                label: name,
                inputs: [],
                outputs: [],
                dependencies: producer ? [owner] : [],
                artifact: {
                    declared,
                    records: recorded,
                    origin,
                    candidates: owners.get(name) || [],
                    type:
                        recorded[0]?.type ||
                        declared?.type ||
                        (data.unit === 'cell' ? 'Variable' : 'Artifact'),
                },
            };
            assets.set(id, node);
        } else if (!node.artifact.declared && reader?.portDetails?.[name]) {
            node.artifact.declared = reader.portDetails[name];
            if (!node.artifact.records.length) node.artifact.type = node.artifact.declared.type;
        }
        return node;
    }
    for (const n of data.nodes) {
        for (const name of n.outputs) ports.get(n.name).Outputs.set(name, asset(name, n.name).name);
    }
    for (const [i, n] of data.nodes.entries()) {
        const dependencies = new Set(n.dependencies);
        const resolved = new Set();
        for (const name of n.inputs) {
            const matches = n.inputProducers
                ? [n.inputProducers[name]].filter((key) => dependencies.has(key))
                : (owners.get(name) || []).filter((key) => dependencies.has(key));
            const owner = matches.length === 1 ? matches[0] : null;
            const port = asset(name, owner, n);
            ports.get(n.name).Inputs.set(name, port.name);
            if (owner !== null) resolved.add(owner);
        }
        nodes[i].dependencies = [
            ...new Set([
                ...ports.get(n.name).Inputs.values(),
                ...[...dependencies].filter((key) => !resolved.has(key)),
            ]),
        ];
    }
    return { nodes: [...nodes, ...assets.values()], ports, count: assets.size };
}
if (typeof module !== 'undefined') module.exports = { artifactGraph };
