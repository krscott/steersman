"""Read schema-1 generation records in memory for gallery display and Replay."""

import uuid

# One overload of Field has an untyped default argument.
from pydantic import Field  # pyright: ignore[reportUnknownVariableType]
from pydantic import BaseModel, ConfigDict

from steersman.companion import (
    Companion,
    ModelReference,
    Object,
    Output,
    PromptNode,
    Text,
    Workflow04,
    decode_json,
    validate_companion,
)


def _linked(inputs: Object, key: str, node: str, slot: int = 0) -> bool:
    value = inputs.get(key)
    return isinstance(value, list) and value == [node, slot] and type(value[1]) is int


class LegacyWorkflow(Workflow04):
    """An in-memory projection. Never write it back as a native companion."""

    @property
    def dimensions(self) -> tuple[int, int]:
        inputs = self.extra.steersman_output.resolved_inputs
        width, height = inputs["width"], inputs["height"]
        assert isinstance(width, int) and isinstance(height, int)
        return width, height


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
        sampler = prompt["3"].inputs
        latent = prompt["5"].inputs
        if (
            _Sampling.model_validate(sampler).seed != request.seed
            or not _linked(sampler, "model", "4")
            or not _linked(sampler, "latent_image", "5")
            or not _linked(sampler, "positive", "6")
            or not _linked(sampler, "negative", "7")
            or any(
                not _linked(
                    prompt[k].inputs,
                    "clip",
                    "10" if separate else "4",
                    0 if separate else 1,
                )
                for k in ("6", "7")
            )
            or not _linked(
                prompt["8"].inputs,
                "vae",
                "11" if separate else "4",
                0 if separate else 2,
            )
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
            or not _linked(prompt["8"].inputs, "samples", "3")
            or not _linked(prompt["9"].inputs, "images", "8")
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
            resolved_inputs={**request.model_dump(), "expanded_prompt": caption},
            models=[ModelReference(name=name, sources=[]) for name in self.model_files],
            tags=[],
            favorite=False,
        )


def gallery_companion(data: bytes) -> Companion:
    obj = decode_json(data, reject_duplicates=True)
    if (
        isinstance(obj, dict)
        and isinstance(extra := obj.get("extra"), dict)
        and "steersman_output" not in extra
        and "generation" in extra
    ):
        if "steersman_result" in extra:
            raise ValueError("Ambiguous companion")
        generation = _Generation.model_validate(extra["generation"])
        submitted = extra["generation"]
        assert isinstance(submitted, dict)
        workflow = submitted.get("submitted_workflow", obj)
        if not isinstance(workflow, dict):
            raise ValueError("Invalid submitted workflow")
        output = generation.output(workflow.get("id"))
        extra["steersman_output"] = output.model_dump()
        record = LegacyWorkflow.model_validate(obj)
        if len(record.nodes) != len(output.prompt) or {
            str(n.id): n.type for n in record.nodes
        } != {k: n.class_type for k, n in output.prompt.items()}:
            raise ValueError("Legacy workflow disagrees with frozen prompt")
        return record
    return validate_companion(obj)
