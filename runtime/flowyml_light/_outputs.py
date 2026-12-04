"""Bind Python return values to the artifact names declared by a step."""


def named_outputs(names, value):
    if not names:
        return {}
    if len(names) == 1:
        return {names[0]: value}
    if isinstance(value, (tuple, list)) and len(value) == len(names):
        return dict(zip(names, value, strict=True))
    if isinstance(value, dict):
        return {name: value[name] for name in names if name in value}
    return {names[0]: value}
