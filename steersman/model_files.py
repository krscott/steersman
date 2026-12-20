"""Check literal ComfyUI loader inputs and install explicitly selected weights."""

import hashlib
import os
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

from steersman.comfyui import ComfyUI
from steersman.companion import ModelPin, Output
from steersman.registry import ModelName, identify, models

_LOADERS = {
    "CheckpointLoader": ("checkpoints", "ckpt_name"),
    "CheckpointLoaderSimple": ("checkpoints", "ckpt_name"),
    "unCLIPCheckpointLoader": ("checkpoints", "ckpt_name"),
    "LoraLoader": ("loras", "lora_name"),
    "LoraLoaderModelOnly": ("loras", "lora_name"),
    "ControlNetLoader": ("controlnet", "control_net_name"),
    "DiffControlNetLoader": ("controlnet", "control_net_name"),
    "UNETLoader": ("diffusion_models", "unet_name"),
    "CLIPLoader": ("text_encoders", "clip_name"),
    "DualCLIPLoader": ("text_encoders", "clip_name1", "clip_name2"),
    "CLIPVisionLoader": ("clip_vision", "clip_name"),
    "StyleModelLoader": ("style_models", "style_model_name"),
    "GLIGENLoader": ("gligen", "gligen_name"),
}
_FOLDERS = {spec[0] for spec in _LOADERS.values()}


class ModelError(ValueError):
    """Safe to display before prompt submission."""


@contextmanager
def _file(root: Path, model: ModelName) -> Generator[Path]:
    # Pin each directory while traversing it, including during a long download.
    if "\\" in model.name:
        raise ModelError("Use a Linux model tree with forward-slash names.")
    parts = model.name.split("/")
    with ExitStack() as stack:
        directory = root
        for component in [model.folder, *parts[:-1]]:
            fd = os.open(directory / component, os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            directory = Path("/proc/self/fd") / str(fd)
        yield directory / parts[-1]


def _required(output: Output) -> list[ModelName]:
    names: dict[ModelName, None] = {}
    for node in output.prompt.values():
        if spec := _LOADERS.get(node.class_type):
            for key in spec[1:]:
                value = node.inputs.get(key)
                if isinstance(value, str):
                    names[ModelName(folder=spec[0], name=value)] = None
    return list(names)


def preflight(
    client: ComfyUI, output: Output, root: Path | None, *, replay: bool
) -> None:
    try:
        required = _required(output)
        expected = {pin.model: pin.sha256 for pin in output.model_pins}
        if expected and (
            len(expected) != len(output.model_pins) or set(expected) != set(required)
        ):
            raise ModelError(
                "Saved model identities disagree with the prompt. Check the companion."
            )
        if expected and root is None:
            raise ModelError(
                "Restart with --models-dir to verify saved model identities."
            )
        listings = {
            folder: set(client.model_names(folder))
            for folder in dict.fromkeys(m.folder for m in required)
        }
    except ModelError:
        raise
    except (httpx.HTTPError, ValueError) as error:
        raise ModelError(
            "Check loader names and the ComfyUI /models connection."
        ) from error
    pins: list[ModelPin] = []
    for model in required:
        label = f"{model.folder}/{model.name}"
        digest = expected.get(model)
        if model.name not in listings[model.folder]:
            hint = f" SHA-256 {digest}." if digest else ""
            raise ModelError(
                f"Missing ComfyUI model {label}.{hint} Restore it or use --download-model with a registered identity."
            )
        if root is not None and (not replay or digest):
            try:
                with _file(root, model) as file:
                    if file.is_symlink():
                        raise ValueError("Symlink")
                    actual = identify(model, file).sha256
            except (OSError, ValueError) as error:
                raise ModelError(
                    f"Cannot verify {label}. Check --models-dir, regular files and registry access."
                ) from error
            if digest and actual != digest:
                raise ModelError(f"Wrong model at {label}. Restore SHA-256 {digest}.")
            pins.append(ModelPin(model=model, sha256=actual))
    if not replay:
        output.model_pins = pins


def download(root: Path, model: ModelName, sha256: str, source: str) -> None:
    """Install one registry selection. Never follow workflow metadata."""
    if model.folder not in _FOLDERS or not model.name.endswith(".safetensors"):
        raise ModelError("Select a supported loader folder and a .safetensors file.")
    if not any(
        entry.sha256 == sha256 and model in entry.names and source in entry.sources
        for entry in models()
    ):
        raise ModelError("Register this exact folder, name, SHA-256 and source first.")
    with _file(root, model) as target:
        if os.path.lexists(target):
            raise ModelError("Destination already exists. Check the installed model.")
        with NamedTemporaryFile(dir=target.parent, suffix=".tmp") as temp:
            digest = hashlib.sha256()
            with httpx.Client(
                trust_env=False,
                timeout=60,
                follow_redirects=True,
                event_hooks={"request": [_check_url]},
            ) as client:
                with client.stream("GET", source) as response:
                    response.raise_for_status()
                    for chunk in response.iter_bytes():
                        temp.write(chunk)
                        digest.update(chunk)
            temp.flush()
            os.fsync(temp.fileno())
            if digest.hexdigest() != sha256:
                raise ModelError(
                    "SHA-256 mismatch. Check the registered source and model variant."
                )
            os.link(temp.name, target)


def _check_url(request: httpx.Request) -> None:
    url = request.url
    if (
        url.scheme != "https"
        or url.userinfo
        or url.port is not None
        or not (
            url.host in {"huggingface.co", "civitai.com"}
            or url.host.endswith(
                (".huggingface.co", ".hf.co", ".civitai.com", ".civitai.net")
            )
        )
    ):
        raise ModelError("Unsupported download redirect. Check the registered source.")
