"""Export a saved ComfyUI graph against the connected server's node catalog."""

import logging
import sys
from copy import deepcopy
from dataclasses import dataclass
from importlib import import_module
from importlib.metadata import version
from importlib.util import find_spec, module_from_spec
from typing import Any, cast

from steersman.comfyui import ComfyUI, Document
from steersman.companion import ModelReference
from steersman.form import Form, media_fields
from steersman.model_files import MODEL_LOADERS, model_field, output_classes

# The upstream modules lack type stubs. Keep their dynamic API at this boundary.
_engine = import_module("comfy_cli.cql.engine")


@dataclass(frozen=True)
class Export:
    """Matching editable and executable graphs from the same workflow."""

    workflow: Document
    prompt: Document
    models: list[ModelReference]
    versions: dict[str, str]
    sinks: set[str] | None = None
    text_fields: frozenset[str] = frozenset()


class _InvalidWorkflow(ValueError):
    pass


class _Diagnostics(logging.LoggerAdapter[logging.Logger]):
    # The converter reports skipped nodes and dropped values only through its
    # logger. Intercept before level filtering, without formatting private data.
    def log(self, level: int, msg: object, *args: object, **kwargs: Any) -> None:
        error = sys.exception()
        if kwargs.get("exc_info") and isinstance(error, _InvalidWorkflow):
            raise error from None
        raise _InvalidWorkflow(
            "Ambiguous workflow conversion. Re-save in ComfyUI."
        ) from None


def _load_converter() -> Any:
    # Keep stricter diagnostics local to this exporter. Other users of the
    # upstream module retain its normal logging and option normalization.
    spec = find_spec("comfy_cli.workflow_to_api")
    if not spec or not spec.loader:
        raise ImportError("Install the Steersman conversion package.")
    module: Any = module_from_spec(spec)
    spec.loader.exec_module(module)
    module.logger = _Diagnostics(module.logger)
    normalize = module._normalize_combo_values

    def exact_options(schema: object, inputs: Document) -> None:
        # A case-insensitive match can select a different file. Check at the
        # point of normalization, including primitives and expanded subgraphs.
        original = inputs.copy()
        normalize(schema, inputs)
        if inputs != original:
            raise _InvalidWorkflow("Reselect the exact option in ComfyUI.")

    module._normalize_combo_values = exact_options
    return module


_converter = _load_converter()


def _conversion_graph(workflow: dict[str, Any]) -> dict[str, Any]:
    # The pinned converter reads array links at the top level, even for v1.
    links = workflow.get("links", [])
    if workflow["version"] == 1:
        links = [
            [
                row["id"],
                row["origin_id"],
                int(row["origin_slot"]),
                row["target_id"],
                int(row["target_slot"]),
                row["type"],
            ]
            for row in links
        ]
    by_id = {row[0]: row for row in links}
    ids = {str(n["id"]) for n in workflow["nodes"]}
    if len(by_id) != len(links):
        raise _InvalidWorkflow("Duplicate link ID. Re-save in ComfyUI.")
    for node in workflow["nodes"]:
        for index, socket in enumerate(node.get("inputs", [])):
            link = socket.get("link")
            if link is None:
                continue
            row = by_id.get(link)
            if (
                not row
                or str(row[1]) not in ids
                or (str(row[3]), int(row[4])) != (str(node["id"]), index)
            ):
                raise _InvalidWorkflow(
                    "Unresolved input link. Reconnect or re-save in ComfyUI."
                )
    return {**workflow, "links": links}


def _check_layout(graph: Any, info: dict[str, Any], workflow: dict[str, Any]) -> None:
    seen: set[str] = set()
    for node in workflow["nodes"]:
        key = str(node["id"])
        if key in seen:
            raise _InvalidWorkflow("Duplicate workflow node ID. Re-save in ComfyUI.")
        seen.add(key)
        kind = node["type"]
        alias = node.get("properties", {}).get("Node name for S&R")
        if alias != kind and alias in info:
            raise _InvalidWorkflow("Conflicting node classes. Re-save in ComfyUI.")
        values = node.get("widgets_values")
        if (
            node.get("mode") in (2, 4)
            or kind not in info
            or not isinstance(values, list)
            or not values
        ):
            continue
        values = node["widgets_values"]  # Retain the dynamic JSON element type.
        schema = info[kind]
        for section in ("required", "optional"):
            names = schema["input"].get(section, {})
            order = schema.get("input_order", {}).get(section, [])
            if len(order) != len(names) or set(order) != names.keys():
                raise _InvalidWorkflow(
                    "Missing or invalid input_order in /object_info. Update ComfyUI."
                )
        saved = _engine.saved_widget_order(node, graph, kind)
        layout = graph.widget_order_for_node(kind, values, saved)
        markers = _engine.saved_widget_order(node)
        # Socket markers can be partial and omit seed controls. Every marker
        # must still occur in order within the saved portion of the layout.
        filled = layout[: len(values)]
        if "widgets_values_form" in node:
            conflict = markers != filled
        else:
            conflict = bool(markers) and markers != [k for k in filled if k in markers]
            if len(values) < len(layout):
                # An omitted editable widget could be a new input anywhere
                # in the catalog. Only accept a corroborated saved prefix.
                editable = set(graph.editable_widget_names(kind, values, saved))
                if editable.difference(filled):
                    conflict = markers != [k for k in filled if k in editable]
        if conflict:
            raise _InvalidWorkflow(
                "Conflicting saved widget order. Re-save in ComfyUI."
            )
        if len(values) > len(layout) or any(
            name == "control_after_generate"
            and value not in ("fixed", "randomize", "increment", "decrement")
            for name, value in zip(layout, values)
        ):
            raise _InvalidWorkflow(
                "Unsupported widget layout or seed control. Re-save in ComfyUI."
            )


def _models(workflow: dict[str, Any], prompt: dict[str, Any]) -> list[ModelReference]:
    catalog: dict[str, list[str]] = {}

    def collect(owner: Document) -> None:
        items = owner.get("models")
        if not isinstance(items, list):
            return
        for item in items:
            if not isinstance(item, dict):
                continue
            name, url = item.get("name"), item.get("url")
            if isinstance(name, str) and name.strip():
                urls = catalog.setdefault(name, [])
                if isinstance(url, str) and url.strip() and url not in urls:
                    urls.append(url)

    collect(workflow)
    for graph in [workflow, *workflow.get("definitions", {}).get("subgraphs", [])]:
        for node in graph["nodes"]:
            collect(node.get("properties", {}))
    names: dict[str, None] = {}
    for node in prompt.values():
        for key, value in node["inputs"].items():
            if not isinstance(value, str) or not value.strip():
                continue
            if value in catalog or model_field(key):
                names[value] = None
    return [ModelReference(name=name, sources=catalog.get(name, [])) for name in names]


def export_workflow(
    client: ComfyUI, workflow: Document, form: Form | None, overrides: Document
) -> Export:
    """Resolve form targets and saved settings without submitting a job."""
    return export_with_catalog(client.object_info(), workflow, form, overrides)


def export_with_catalog(
    raw: Document, workflow: Document, form: Form | None, overrides: Document
) -> Export:
    try:
        info = _engine.migrate_default_input(raw)
        media = {str(f.node_id): f for f in media_fields(form)}
        named_images: dict[int, Document] = {}
        loaders = ("LoadImage", "LoadImageMask")
        # Resolve filenames literally. The live catalog can omit missing
        # models or change image defaults after an upload.
        filenames = {kind: spec[1:] for kind, spec in MODEL_LOADERS.items()}
        if media:
            filenames.update({kind: ("image",) for kind in loaders})
        info = info.copy()
        for kind, fields in filenames.items():
            if kind not in info:
                continue
            info[kind] = deepcopy(info[kind])
            for field_name in fields:
                spec = info[kind].get("input", {}).get("required", {}).get(field_name)
                if not spec:
                    continue
                if isinstance(spec[0], list):
                    spec[0] = "COMBO"
                if len(spec) > 1:
                    spec[1].pop("options", None)
                    spec[1].pop("default", None)
        if media:
            for index, node in enumerate(cast(Any, workflow)["nodes"]):
                field = media.get(str(node["id"]))
                if not field:
                    continue
                if node["type"] != "LoadImage":
                    raise _InvalidWorkflow("Media fields require LoadImage.image")
                if field.key in overrides and isinstance(
                    node.get("widgets_values"), dict
                ):
                    named_images[index] = node["widgets_values"] | {
                        "image": overrides[field.key]
                    }
        graph = _engine.Graph.from_object_info(info)
        _check_layout(graph, info, workflow)
        for definition in (
            cast(Any, workflow).get("definitions", {}).get("subgraphs", [])
        ):
            _check_layout(graph, info, definition)
        schema = graph.get_template_schema("", workflow)
        if schema.get("warnings"):
            raise _InvalidWorkflow("Unreadable saved widget order. Re-save in ComfyUI.")
        slots = {s["address"]: s for s in schema["slots"] if "linked_from" not in s}
        changes: Document = {}
        text_fields: set[str] = set()
        kinds = {
            "INT": "integer",
            "FLOAT": "number",
            "NUMBER": "number",
            "BOOLEAN": "boolean",
            "STRING": "text",
        }
        for field in form.fields if form else []:
            address = f"{field.node_id}.{field.input}"
            slot = slots.get(address)
            # A seed is an integer widget that the Generator can randomize.
            if not slot or (
                slot["type"] != "INT"
                if field.kind == "seed"
                else kinds.get(slot["type"], field.kind) != field.kind
            ):
                raise _InvalidWorkflow(
                    "Check the form target and kind against editable ComfyUI widgets."
                )
            if slot["type"] == "STRING":
                text_fields.add(field.key)
            if field.key in overrides:
                changes[address] = overrides[field.key]
        # A selector rebuilds its dependent widgets. Its address prefixes theirs.
        edited, notes = graph.apply_slots(workflow, dict(sorted(changes.items())))
        if any(note.get("code") != "dynamic_combo_roster_rebuilt" for note in notes):
            raise _InvalidWorkflow(
                "Check form values against the target widget options."
            )
        # apply_slots can flatten named widgets and discard extension keys.
        for index, values in named_images.items():
            edited["nodes"][index]["widgets_values"] = values
        prompt = _converter.convert_ui_to_api(_conversion_graph(edited), info)
        if media:
            for step in prompt.values():
                if step["class_type"] in loaders:
                    image = step["inputs"].get("image")
                    if not isinstance(image, list) and not (
                        isinstance(image, str) and image.strip()
                    ):
                        raise _InvalidWorkflow(
                            "Choose an image for every image loader in ComfyUI."
                        )
        if not prompt or not graph.validate_workflow(prompt)["valid"]:
            raise _InvalidWorkflow(
                "Invalid prompt. Check installed nodes, links and widget values in ComfyUI."
            )
        versions = {"comfy-cli": version("steersman-comfy-conversion")}
        frontend = edited.get("extra", {}).get("frontendVersion")
        if frontend:
            versions["frontend"] = frontend
        return Export(
            edited,
            prompt,
            _models(edited, prompt),
            versions,
            output_classes(raw),
            frozenset(text_fields),
        )
    except _InvalidWorkflow:
        raise
    except ImportError:
        # Catalog misses can lazily import the CLI’s cloud model lookup.
        raise ValueError(
            "Unsupported converter feature. Check installed models and node options."
        ) from None
    except Exception:
        raise ValueError(
            "Cannot export workflow. Check /object_info and re-save in ComfyUI."
        ) from None
