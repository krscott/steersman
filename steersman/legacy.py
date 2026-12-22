"""Convert the fixed schema-1 PNG workflows to native editable companions."""

import json
import uuid
from typing import Any, cast

# One overload of Field has an untyped default argument.
from pydantic import Field  # pyright: ignore[reportUnknownVariableType]
from pydantic import BaseModel, ConfigDict

from steersman.companion import (
    ModelReference,
    Object,
    Output,
    PromptNode,
    ResultIdentity,
    Text,
)
from steersman.form import Form, FormField, read_form
from steersman.generation import record_companion
from steersman.registry import ModelName


class _Request(BaseModel):
    model_config = ConfigDict(strict=True)
    model: Text
    positive: str
    negative: str
    width: int = Field(ge=256, le=2048, multiple_of=64)
    height: int = Field(ge=256, le=2048, multiple_of=64)
    batch_size: int = Field(ge=1, le=8)
    seed: int = Field(ge=0, lt=2**53)
    expanded_prompt: Text | None = None


class _Sampling(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    seed: int
    steps: int = Field(gt=0)
    cfg: float = Field(ge=0)
    sampler_name: Text
    scheduler: Text
    denoise: float = Field(ge=0, le=1)


class _Generation(BaseModel):
    model_config = ConfigDict(strict=True)
    schema_version: int = Field(ge=1, le=1)
    request: _Request
    model_files: list[Text] = Field(min_length=1)
    prompt_id: Text
    batch_id: Text | None = None
    batch_index: int
    expanded_prompt: Text | None = None
    api_prompt: dict[str, PromptNode]

    def output(self, workflow_id: object) -> Output:
        # The legacy writer assigned a workflow ID per generation.
        if "batch_id" in self.model_fields_set:
            if not self.batch_id:
                raise ValueError("Invalid batch ID")
            batch = uuid.UUID(self.batch_id)
        elif isinstance(workflow_id, str) and workflow_id.strip():
            batch = uuid.uuid5(uuid.NAMESPACE_URL, workflow_id)
        else:
            raise ValueError("Missing workflow ID")

        request = self.request
        flux = request.model == "flux3-klein"
        caption = self.expanded_prompt or request.expanded_prompt
        if flux != bool(caption) or (
            request.expanded_prompt and request.expanded_prompt != caption
        ):
            raise ValueError("Missing or inconsistent frozen caption")

        # Only the frozen API graph is executable. The submitted graph may
        # still contain the caption generator and its preview output.
        kinds = {
            "3": "KSampler",
            "5": "EmptyFlux2LatentImage" if flux else "EmptyLatentImage",
            "6": "CLIPTextEncode",
            "7": "CLIPTextEncode",
            "8": "VAEDecode",
            "9": "SaveImage",
        }
        separate = flux or request.model in {"anima-aesthetic", "anima-turbo"}
        if separate:
            loaders = [
                ("4", "diffusion_models", "unet_name"),
                ("10", "text_encoders", "clip_name"),
                ("11", "vae", "vae_name"),
            ]
            kinds.update({"4": "UNETLoader", "10": "CLIPLoader", "11": "VAELoader"})
        elif request.model in {"sdxl-base", "animagine-xl", "realvisxl"}:
            kinds["4"] = "CheckpointLoaderSimple"
            loaders = [("4", "checkpoints", "ckpt_name")]
        else:
            raise ValueError("Unsupported legacy model")
        prompt = self.api_prompt
        if {k: n.class_type for k, n in prompt.items()} != kinds:
            raise ValueError("Unsupported legacy prompt")
        for key, folder, field in loaders:
            name = prompt[key].inputs.get(field)
            if (
                not isinstance(name, str)
                or not name.strip()
                or f"{folder}/{name}" not in self.model_files
            ):
                raise ValueError("Legacy model list disagrees with loader")
            ModelName(folder=folder, name=name)
        sampler = prompt["3"].inputs
        latent = prompt["5"].inputs
        if (
            _Sampling.model_validate(sampler).seed != request.seed
            or any(
                type(latent.get(k)) is not int or latent[k] != v
                for k, v in dict(
                    width=request.width,
                    height=request.height,
                    batch_size=request.batch_size,
                ).items()
            )
            or prompt["6"].inputs.get("text") != (caption or request.positive)
            or prompt["7"].inputs.get("text") != request.negative
        ):
            raise ValueError("Legacy request disagrees with frozen prompt")
        return Output(
            version=1,
            original_suffix=".png",
            batch_id=batch.hex,
            batch_index=self.batch_index,
            batch_size=request.batch_size,
            seed=request.seed,
            prompt=prompt,
            resolved_inputs={},
            models=[ModelReference(name=name, sources=[]) for name in self.model_files],
            tags=[],
            favorite=False,
        )


# The schema-1 writer used positional widgets. The seed control isn't an API input.
_WIDGETS = {
    "KSampler": "seed control steps cfg sampler_name scheduler denoise",
    "EmptyLatentImage": "width height batch_size",
    "EmptyFlux2LatentImage": "width height batch_size",
    "CLIPTextEncode": "text",
    "CheckpointLoaderSimple": "ckpt_name",
    "UNETLoader": "unet_name weight_dtype",
    "CLIPLoader": "clip_name type device",
    "VAELoader": "vae_name",
    "VAEDecode": "",
    "SaveImage": "filename_prefix",
}


def _check_graph(graph: dict[str, Any], output: Output) -> None:
    links = {row[0]: row for row in graph["links"]}
    nodes = {str(n["id"]): n for n in graph["nodes"]}
    if (
        len(nodes) != len(graph["nodes"])
        or nodes.keys() != output.prompt.keys()
        or len(links) != len(graph["links"])
    ):
        raise ValueError
    clip = ["10", 0] if "10" in nodes else ["4", 1]
    edges = {
        "3": {
            "model": ["4", 0],
            "positive": ["6", 0],
            "negative": ["7", 0],
            "latent_image": ["5", 0],
        },
        "6": {"clip": clip},
        "7": {"clip": clip},
        "8": {"samples": ["3", 0], "vae": ["11", 0] if "11" in nodes else ["4", 2]},
        "9": {"images": ["8", 0]},
    }
    for key, node in nodes.items():
        step = output.prompt[key]
        if (
            step.model_extra
            or node["type"] != step.class_type
            or "widgets_values_form" in node
            or node["properties"].get("Node name for S&R", step.class_type)
            != step.class_type
            or node["mode"] != 0
            or not isinstance(node.get("widgets_values", []), list)
        ):
            raise ValueError
        inputs = dict(
            zip(
                _WIDGETS[step.class_type].split(),
                node.get("widgets_values", []),
                strict=True,
            )
        )
        if inputs.pop("control", "fixed") != "fixed":
            raise ValueError
        if step.class_type not in {
            "KSampler",
            "EmptyLatentImage",
            "EmptyFlux2LatentImage",
        } and any(not isinstance(v, str) for v in inputs.values()):
            raise ValueError
        expected = edges.get(key, {})
        sockets = node.get("inputs", [])
        if [socket["name"] for socket in sockets] != list(expected):
            raise ValueError
        for index, socket in enumerate(sockets):
            if "widget" in socket or type(socket["link"]) is not int:
                raise ValueError
            row = links.pop(socket["link"])
            if (
                row[3:5] != [node["id"], index]
                or [str(row[1]), row[2]] != expected[socket["name"]]
            ):
                raise ValueError
            inputs[socket["name"]] = [str(row[1]), row[2]]
        if json.dumps(inputs, sort_keys=True) != json.dumps(
            step.inputs, sort_keys=True
        ):
            raise ValueError
    if links:
        raise ValueError


def convert(graph: Object, digest: str | None, size: tuple[int, int] | None) -> bytes:
    extra = graph["extra"]
    if not isinstance(extra, dict) or extra.keys() - {"generation", "ds"}:
        raise ValueError
    if "ds" in extra:
        viewport = extra["ds"]
        if not isinstance(viewport, dict) or viewport.keys() - {"offset", "scale"}:
            raise ValueError
    raw = extra.pop("generation")
    if not isinstance(raw, dict):
        raise ValueError
    generation = _Generation.model_validate(raw)
    submitted = raw.get("submitted_workflow", graph)
    if not isinstance(submitted, dict):
        raise ValueError
    output = generation.output(submitted.get("id"))
    request = generation.request
    if size is not None and size != (request.width, request.height):
        raise ValueError
    positive = "expanded_prompt" if request.model == "flux3-klein" else "positive"
    fields = [
        FormField(key=positive, kind="text", node_id=6, input="text"),
        FormField(key="negative", kind="text", node_id=7, input="text"),
        FormField(key="seed", kind="integer", node_id=3, input="seed"),
        *(
            FormField(key=k, kind="integer", node_id=5, input=k)
            for k in ("width", "height", "batch_size")
        ),
    ]
    extra["steersman"] = Form(version=1, fields=fields).model_dump(
        exclude_defaults=True
    )
    output.resolved_inputs = {
        f.key: output.prompt[str(f.node_id)].inputs[f.input] for f in fields
    }
    identity = (
        ResultIdentity(node="9", index=output.batch_index, sha256=digest)
        if digest
        else None
    )
    data = record_companion(graph, output, identity)
    if graph["version"] != 0.4 or "definitions" in graph:
        raise ValueError
    read_form(graph)
    _check_graph(cast(dict[str, Any], graph), output)
    return data
