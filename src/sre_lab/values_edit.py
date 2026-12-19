"""Edits a Helm values file while keeping its comments and layout."""

from io import StringIO
from typing import Any

from ruamel.yaml import YAML


def set_value(text: str, dotted_path: str, value: Any) -> str:
    """Set one value, creating the missing parent keys."""
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.width = 10_000  # never re-wrap long lines
    yaml.indent(mapping=2, sequence=4, offset=2)
    document = yaml.load(text) or {}

    *parents, last = dotted_path.split(".")
    node = document
    for key in parents:
        if node.get(key) is None:
            node[key] = {}
        node = node[key]
    node[last] = value

    output = StringIO()
    yaml.dump(document, output)
    return output.getvalue()
