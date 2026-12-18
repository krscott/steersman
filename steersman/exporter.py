"""Export a saved ComfyUI graph against the connected server's node catalog."""

import logging
from contextvars import ContextVar
from dataclasses import dataclass
from importlib import import_module
from importlib.metadata import version
from typing import Any, cast

from steersman.comfyui import ComfyUI, Document
from steersman.companion import ModelReference
from steersman.form import Form

# The upstream modules lack type stubs. Keep their dynamic API at this boundary.
_engine = import_module("comfy_cli.cql.engine")
_converter = import_module("comfy_cli.workflow_to_api")
_converting = ContextVar("converting", default=False)


@dataclass(frozen=True)
class Export:
    """Matching editable and executable graphs from the same workflow."""

    workflow: Document
    prompt: Document
    models: list[ModelReference]
    versions: dict[str, str]


class _InvalidWorkflow(ValueError):
    pass


def _diagnostic(record: logging.LogRecord) -> bool:
    # The converter logs skipped nodes and dropped values, sometimes verbatim.
    if _converting.get() and record.levelno >= logging.WARNING:
        raise _InvalidWorkflow("Ambiguous workflow conversion. Re-save in ComfyUI.")
    return True


_converter.logger.addFilter(_diagnostic)


def _check_layout(graph: Any, info: dict[str, Any], workflow: dict[str, Any]) -> None:
    seen: set[str] = set()
    for node in workflow["nodes"]:
        key = str(node["id"])
        if key in seen:
            raise _InvalidWorkflow("Duplicate workflow node ID. Re-save in ComfyUI.")
        seen.add(key)
        kind = node["type"]
        values = node.get("widgets_values")
        if (
            node.get("mode") in (2, 4)
            or kind not in info
            or not isinstance(values, list)
            or not values
        ):
            continue
        values = node["widgets_values"]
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
        if len(values) > len(layout) or any(
            name == "control_after_generate"
            and value not in ("fixed", "randomize", "increment", "decrement")
            for name, value in zip(layout, values)
        ):
            raise _InvalidWorkflow(
                "Unsupported widget layout or seed control. Re-save in ComfyUI."
            )


def _models(workflow: dict[str, Any], prompt: dict[str, Any]) -> list[ModelReference]:
    sources: dict[str, list[str]] = {}
    for node in prompt.values():
        for name, value in node["inputs"].items():
            if isinstance(value, str) and (
                name
                in {
                    "ckpt_name",
                    "unet_name",
                    "vae_name",
                    "clip_name",
                    "lora_name",
                    "control_net_name",
                    "model_name",
                }
                or (name.startswith("clip_name") and name[9:].isdigit())
            ):
                sources.setdefault(value, [])
    for item in [
        *workflow.get("models", []),
        *(
            m
            for n in workflow["nodes"]
            for m in n.get("properties", {}).get("models", [])
        ),
    ]:
        name = item["name"]
        urls = sources.setdefault(name, [])
        if item.get("url") and item["url"] not in urls:
            urls.append(item["url"])
    return [ModelReference(name=name, sources=urls) for name, urls in sources.items()]


def export_workflow(
    client: ComfyUI, workflow: Document, form: Form | None, overrides: Document
) -> Export:
    """Resolve form targets and saved settings without submitting a job."""
    info = client.object_info()
    token = _converting.set(True)
    try:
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
            if not slot or kinds.get(slot["type"], field.kind) != field.kind:
                raise _InvalidWorkflow(
                    "Check the form target and kind against editable ComfyUI widgets."
                )
            if field.key in overrides:
                changes[address] = overrides[field.key]
        edited, notes = graph.apply_slots(workflow, changes)
        if notes:
            raise _InvalidWorkflow(
                "Check form values against the target widget options."
            )
        prompt = _converter.convert_ui_to_api(edited, info)
        if not prompt or not graph.validate_workflow(prompt)["valid"]:
            raise _InvalidWorkflow(
                "Invalid prompt. Check installed nodes, links and widget values in ComfyUI."
            )
        versions = {"comfy-cli": version("steersman-comfy-conversion")}
        frontend = edited.get("extra", {}).get("frontendVersion")
        if frontend:
            versions["frontend"] = frontend
        return Export(edited, prompt, _models(edited, prompt), versions)
    except _InvalidWorkflow:
        raise
    except ImportError:
        raise ValueError(
            "Unsupported converter feature. Check installed models and node options."
        ) from None
    except Exception:
        raise ValueError(
            "Cannot export workflow. Check /object_info and re-save in ComfyUI."
        ) from None
    finally:
        _converting.reset(token)
