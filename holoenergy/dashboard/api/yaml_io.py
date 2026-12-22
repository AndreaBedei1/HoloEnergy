"""Safe YAML/JSON import and export of robot and mission documents.

Import refuses anchors and aliases (no billion-laughs expansion), caps the node count and the
text size, and returns documents in the same schema the Python API reads
(``load_config(data=...)`` for robots, ``Mission.from_mapping`` for missions).
"""

from __future__ import annotations

import yaml

from .errors import (
    CONFIG_ERRORS,
    MAX_TEXT_BYTES,
    MAX_YAML_NODES,
    check_robot_shape,
    config_failure,
    error,
    plain,
    require_mapping,
)


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader without anchors or aliases and with a node budget."""

    def compose_node(self, parent, index):
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None):
            raise yaml.composer.ComposerError(
                None, None, "YAML anchors and aliases are not accepted", event.start_mark
            )
        self._node_count = getattr(self, "_node_count", 0) + 1
        if self._node_count > MAX_YAML_NODES:
            raise yaml.composer.ComposerError(
                None, None, f"more than {MAX_YAML_NODES} YAML nodes", event.start_mark
            )
        return super().compose_node(parent, index)


def load_text(text):
    """Mapping parsed from YAML or JSON text (JSON is YAML); refusals are plain ApiErrors."""
    if not isinstance(text, str) or len(text) > MAX_TEXT_BYTES:
        raise error(400, "text must be a YAML or JSON document under 2 MB", None, "invalid text")
    loader = _StrictLoader(text)
    try:
        data = loader.get_single_data()
    except yaml.composer.ComposerError as exc:
        if "single document" in str(exc):
            raise error(
                422,
                "The file contains several YAML documents ('---' separators).",
                "Keep one robot or mission per file.",
                "multiple documents",
            ) from exc
        raise error(
            422,
            "The file uses YAML anchors or aliases (&name, *name) or is too large; the importer "
            "does not accept them.",
            "Write repeated values out in full.",
            str(exc),
        ) from exc
    except yaml.YAMLError as exc:
        raise error(
            422, "The file is not valid YAML or JSON.", "Check indentation and quoting.", str(exc)
        ) from exc
    finally:
        loader.dispose()
    if not isinstance(data, dict):
        raise error(
            422,
            "The file must contain a mapping at the top level.",
            "A robot or mission file starts with 'name:' style settings, not a list or a value.",
            type(data).__name__,
        )
    return data


def dump(document):
    return yaml.safe_dump(plain(document), sort_keys=False, allow_unicode=True)


def to_yaml(body):
    kind = body.get("kind")
    if kind not in ("robot", "mission"):
        raise error(400, "kind must be robot or mission", None, str(kind))
    document = require_mapping(body, "document")
    if kind == "mission":
        from ...mission import Mission

        try:
            document = Mission.from_mapping(document).to_mapping()
        except CONFIG_ERRORS as exc:
            raise config_failure(exc) from exc
    return {"yaml": dump(document)}


def import_document(body):
    data = load_text(body.get("text"))
    kind = "mission" if "phases" in data and "battery" not in data else "robot"
    if kind == "mission":
        from ...mission import Mission

        try:
            data = Mission.from_mapping(data).to_mapping()
        except CONFIG_ERRORS as exc:
            raise config_failure(exc) from exc
    else:
        check_robot_shape(data)
    return {"kind": kind, "document": plain(data)}
