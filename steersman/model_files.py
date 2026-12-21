"""Check literal ComfyUI loader inputs and install explicitly selected weights."""

import hashlib
import os
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

from steersman.comfyui import ComfyUI, Document
from steersman.companion import ModelPin, Output
from steersman.registry import ModelName, identify, models

MODEL_LOADERS = {
    "CheckpointLoader": ("checkpoints", "ckpt_name"),
    "CheckpointLoaderSimple": ("checkpoints", "ckpt_name"),
    "unCLIPCheckpointLoader": ("checkpoints", "ckpt_name"),
    "LoraLoader": ("loras", "lora_name"),
    "LoraLoaderModelOnly": ("loras", "lora_name"),
    "ControlNetLoader": ("controlnet", "control_net_name"),
    "DiffControlNetLoader": ("controlnet", "control_net_name"),
    "VAELoader": ("vae", "vae_name"),
    "UNETLoader": ("diffusion_models", "unet_name"),
    "CLIPLoader": ("text_encoders", "clip_name"),
    "DualCLIPLoader": ("text_encoders", "clip_name1", "clip_name2"),
    "CLIPVisionLoader": ("clip_vision", "clip_name"),
    "StyleModelLoader": ("style_models", "style_model_name"),
    "GLIGENLoader": ("gligen", "gligen_name"),
}
_FOLDERS = {spec[0] for spec in MODEL_LOADERS.values()}


def model_file(folder: str, value: object) -> ModelName | None:
    if not isinstance(value, str):
        return None
    # VAELoader.load_vae routes extensionless options and these exact video
    # stems to built-ins or vae_approx, even if a matching vae file exists.
    if folder == "vae" and (
        not Path(value).suffix
        or value.rsplit(".", 1)[0]
        in {
            "taehv",
            "lighttaew2_2",
            "lighttaew2_1",
            "lighttaehy1_5",
            "taeltx_2",
            "taeh3",
        }
    ):
        return None
    return ModelName(folder=folder, name=value)


def model_field(key: str) -> bool:
    return key.rstrip("0123456789") in {
        "ckpt_name",
        "unet_name",
        "vae_name",
        "clip_name",
        "lora_name",
        "control_net_name",
        "model_name",
        "style_model_name",
        "gligen_name",
        "hypernetwork_name",
    }


def _downloadable(model: ModelName) -> bool:
    path = Path(model.name)
    return (
        model.folder in _FOLDERS
        and model_file(model.folder, model.name) is not None
        and "\\" not in model.name
        and ".git" not in path.parts
        and path.suffix == ".safetensors"
        and bool(path.stem.strip("."))
    )


class ModelError(ValueError):
    """Safe to display before prompt submission."""


@contextmanager
def _file(root: Path, model: ModelName) -> Generator[Path]:
    # Pin each directory while traversing it, including during a long download.
    if "\\" in model.name:
        raise ModelError("Use a Linux model tree with forward-slash names.")
    if not Path("/proc/self/fd").is_dir():
        raise ModelError("--models-dir requires Linux with /proc mounted.")
    parts = model.name.split("/")
    with ExitStack() as stack:
        directory = root
        for component in [model.folder, *parts[:-1]]:
            fd = os.open(directory / component, os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            directory = Path("/proc/self/fd") / str(fd)
        yield directory / parts[-1]


def output_classes(catalog: Document) -> set[str]:
    return {
        name
        for name, info in catalog.items()
        if isinstance(info, dict) and info.get("output_node") is True
    }


def active_nodes(output: Output, sinks: set[str]) -> list[str]:
    """ComfyUI executes only output nodes and their ancestors."""
    pending = [key for key, node in output.prompt.items() if node.class_type in sinks]
    seen: dict[str, None] = {}
    while pending:
        key = pending.pop()
        if key in seen or key not in output.prompt:
            continue
        seen[key] = None
        node = output.prompt[key]
        for value in node.inputs.values():
            if (
                isinstance(value, list)
                and len(value) == 2
                and isinstance(value[0], str)
                and type(value[1]) is int
            ):
                pending.append(value[0])
    return list(seen)


def required_models(output: Output, sinks: set[str]) -> list[ModelName]:
    active = active_nodes(output, sinks)
    if not active:
        raise ModelError(
            "Cannot determine required models. Check installed ComfyUI output nodes and /object_info."
        )
    names: dict[ModelName, None] = {}
    for key in active:
        node = output.prompt[key]
        if spec := MODEL_LOADERS.get(node.class_type):
            for field in spec[1:]:
                if model := model_file(spec[0], node.inputs.get(field)):
                    names[model] = None
    return list(names)


def preflight(
    client: ComfyUI,
    output: Output,
    root: Path | None,
    *,
    replay: bool,
    sinks: set[str] | None = None,
) -> None:
    expected = {pin.model: pin.sha256 for pin in output.model_pins}
    if not expected and not any(
        node.class_type in MODEL_LOADERS for node in output.prompt.values()
    ):
        return
    try:
        if expected and root is None:
            raise ModelError(
                "Restart with --models-dir to verify saved model identities."
            )
        if sinks is None:
            sinks = output_classes(client.object_info())
        required = required_models(output, sinks)
        # Older companions pinned all supported loaders except VAELoader.
        pinned = required
        if replay and not any(model.folder == "vae" for model in expected):
            pinned = [model for model in required if model.folder != "vae"]
        if expected and (
            len(expected) != len(output.model_pins) or expected.keys() != set(pinned)
        ):
            raise ModelError(
                "Saved model identities disagree with the prompt. Check installed output nodes and the companion."
            )
        listings = {
            folder: set(client.model_names(folder))
            for folder in dict.fromkeys(m.folder for m in required)
        }
    except ModelError:
        raise
    except (httpx.HTTPError, ValueError) as error:
        raise ModelError(
            "Check loader names and the ComfyUI /object_info and /models connections."
        ) from error
    pins: list[ModelPin] = []
    for model in required:
        label = f"{model.folder}/{model.name}"
        digest = expected.get(model)
        if model.name not in listings[model.folder]:
            hint = f" SHA-256 {digest}." if digest else ""
            if _downloadable(model):
                hint += " Use --download-model with a registered identity or restore it manually."
            else:
                hint += " Check the filename in ComfyUI or restore it manually."
            raise ModelError(f"Missing ComfyUI model {label}.{hint}")
        if root is not None and (not replay or digest):
            try:
                with _file(root, model) as file:
                    if file.is_symlink():
                        raise ValueError("Symlink")
                    actual = identify(model, file).sha256
            except ModelError:
                raise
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
    if not _downloadable(model):
        raise ModelError(
            "Select a supported loader folder and a .safetensors file that ComfyUI can discover."
        )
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
