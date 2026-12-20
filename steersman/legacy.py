"""Read schema-1 generation records in memory for gallery display and Replay."""

import uuid

# One overload of Field has an untyped default argument.
from pydantic import Field  # pyright: ignore[reportUnknownVariableType]
from pydantic import BaseModel, ConfigDict

from steersman.companion import (
    Companion,
    ModelReference,
    Output,
    PromptNode,
    Text,
    Workflow04,
    decode_json,
    validate_companion,
)


class LegacyWorkflow(Workflow04):
    """An in-memory projection. Never write it back as a native companion."""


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
        if flux or request.model in {"anima-aesthetic", "anima-turbo"}:
            kinds.update({"4": "UNETLoader", "10": "CLIPLoader", "11": "VAELoader"})
        elif request.model in {"sdxl-base", "animagine-xl", "realvisxl"}:
            kinds["4"] = "CheckpointLoaderSimple"
        prompt = self.api_prompt
        if "4" not in kinds or {k: n.class_type for k, n in prompt.items()} != kinds:
            raise ValueError("Unsupported legacy prompt")
        sampler = prompt["3"].inputs
        latent = prompt["5"].inputs
        if (
            type(sampler.get("seed")) is not int
            or sampler.get("seed") != request.seed
            or sampler.get("latent_image") != ["5", 0]
            or sampler.get("positive") != ["6", 0]
            or sampler.get("negative") != ["7", 0]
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
            or prompt["8"].inputs.get("samples") != ["3", 0]
            or prompt["9"].inputs.get("images") != ["8", 0]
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
