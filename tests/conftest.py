from typing import Any

import pytest


@pytest.fixture
def snapshot() -> dict[str, Any]:
    return {
        "version": 0.4,
        "last_node_id": 7,
        "last_link_id": 0,
        "nodes": [
            {
                "id": 7,
                "type": "CustomGenerator",
                "pos": [10, 20],
                "size": {"0": 100, "1": 80},
                "flags": {},
                "order": 0,
                "mode": 0,
                "properties": {},
                "widgets_values": [42, "🌲"],
            }
        ],
        "links": [],
        "extension": {"nested": [True, None, 1.5]},
        "extra": {
            "steersman": {"form": [{"widget": "text"}]},
            "steersman_output": {
                "version": 1,
                "original_suffix": ".png",
                "batch_id": "run-a",
                "batch_size": 3,
                "batch_index": 1,
                "resolved_inputs": {"text": "🌲"},
                "seed": 42,
                "prompt": {
                    "7": {
                        "class_type": "CustomGenerator",
                        "inputs": {"seed": 42, "text": "🌲", "count": 3},
                        "_meta": {"title": "Generate"},
                    }
                },
                "models": [{"name": "forest", "sources": ["repo/forest"]}],
                "versions": {"comfyui": "0.3.0"},
                "tags": ["trees"],
                "favorite": True,
            },
        },
    }
