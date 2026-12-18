"""Declarative workflow loading, identity and whole-matrix preflight."""

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from .adapters import ADAPTERS, validate_node
from .models import NodeSpec, RecipeSpec, TrackSpec

RECIPES_DIR = Path(__file__).resolve().parents[1] / "recipes"
EFFORT_ORDER = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
_EFFORT_LABELS = {
    "off": "Off",
    "minimal": "Minimal",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "XHigh",
    "max": "Max",
}
_AGY_EFFORTS = {"low", "medium", "high", "xhigh"}
_EFFORT_SUFFIX_RE = re.compile(r"-(off|minimal|low|medium|high|xhigh|max)$", re.IGNORECASE)
_EFFORT_WORD_RE = re.compile(r"\s+(off|minimal|low|medium|high|xhigh|max)$", re.IGNORECASE)
ROLES = {"scout", "plan", "code", "review", "rework"}
CODING_ROLES = {
    "solo": {"code"},
    "plan_code": {"plan", "code"},
    "scout_plan_code": {"scout", "plan", "code"},
    "plan_zerg": {"plan", "code"},
    "pipeline_review": {"plan", "code", "review"},
    "dual_review": {"code"},
}


def _node(data: dict) -> NodeSpec:
    if not isinstance(data, dict) or data.keys() - {"harness", "model", "effort", "extra_args", "command_template"}:
        raise ValueError("Invalid node fields")
    for key in ("extra_args", "command_template"):
        if not isinstance(data.get(key, []), list):
            raise ValueError(f"Expected argv list for {key}")
    node = NodeSpec(data.get("harness"), data.get("model"), data.get("effort"),
                    tuple(data.get("extra_args", [])), tuple(data.get("command_template", [])))
    validate_node(node)
    return node


def parse_recipe(data: dict) -> RecipeSpec:
    if not isinstance(data, dict) or data.get("schema_version") != 2:
        raise ValueError("Expected recipe schema_version 2")
    if data.keys() - {"schema_version", "id", "name", "author", "description", "topology", "nodes", "reviewers"}:
        raise ValueError("Unknown recipe fields")
    name = data.get("id")
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", name):
        raise ValueError("Invalid recipe id")
    if any(not isinstance(data.get(k, ""), str) for k in ("name", "author", "description")):
        raise ValueError("Invalid recipe display metadata")
    topology = data.get("topology")
    if not isinstance(topology, str) or topology not in CODING_ROLES:
        raise ValueError(f"Unknown topology: {topology!r}")
    nodes, reviewers = data.get("nodes"), data.get("reviewers", [])
    if not isinstance(nodes, dict) or nodes.keys() - ROLES:
        raise ValueError("Expected nodes with known roles")
    if not isinstance(reviewers, list) or len(reviewers) > 4:
        raise ValueError("Expected a list of at most 4 reviewers")
    if not nodes and not reviewers:
        raise ValueError("Recipe has no nodes or reviewers")
    return RecipeSpec(name, topology, {k: _node(v) for k, v in nodes.items()}, tuple(map(_node, reviewers)),
                      data.get("name") or name, data.get("author", ""), data.get("description", ""))


def load_recipe(value: str | Path) -> RecipeSpec:
    path = Path(value)
    if isinstance(value, str) and re.fullmatch(r"[\w.-]+", value) and not value.endswith(".json"):
        path = RECIPES_DIR / f"{value}.json"
    return parse_recipe(json.loads(path.read_text(encoding="utf-8-sig")))


def list_recipes() -> list[RecipeSpec]:
    return [load_recipe(path) for path in sorted(RECIPES_DIR.glob("*.json"))]


def recipe_fingerprint(recipe: RecipeSpec | dict) -> str:
    if isinstance(recipe, dict):
        recipe = parse_recipe(recipe)
    data = recipe.to_dict()
    identity = {key: data[key] for key in ("topology", "nodes", "reviewers")}
    canonical = json.dumps(identity, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def review_nodes(recipe: RecipeSpec) -> tuple[NodeSpec, ...]:
    if recipe.topology != "solo" and recipe.reviewers:
        return recipe.reviewers
    return (recipe.nodes.get("review") or recipe.nodes["code"],)


def expand_recipe_efforts(recipe: RecipeSpec, efforts: Sequence[str]) -> list[RecipeSpec]:
    """Expand a solo recipe into one RecipeSpec per requested reasoning effort tier."""
    if recipe.topology != "solo":
        raise ValueError(f"Effort sweep requires a solo recipe: {recipe.id} ({recipe.topology})")
    if "code" not in recipe.nodes:
        raise ValueError(f"Effort sweep requires nodes.code: {recipe.id}")
    if isinstance(efforts, (str, bytes)):
        raise ValueError("Efforts must be a sequence of effort names, not a string")

    normalized: list[str] = []
    for raw in efforts:
        effort = raw.strip().lower() if isinstance(raw, str) else ""
        if effort not in EFFORT_ORDER:
            raise ValueError(f"Invalid effort {raw!r}. Choices: {', '.join(EFFORT_ORDER)}")
        if effort not in normalized:
            normalized.append(effort)
    if not normalized:
        raise ValueError("Effort list must not be empty")

    code = recipe.nodes["code"]
    adapter = ADAPTERS[code.harness]
    if adapter.effort_mode is None:
        raise ValueError(f"Harness {code.harness!r} does not support effort sweep")

    if adapter.effort_mode == "slug":
        current_effort = adapter.model_effort(code.model, code.effort)
        base_model = _EFFORT_SUFFIX_RE.sub("", code.model)
    else:
        current_effort = code.effort.lower() if code.effort else None
        base_model = code.model

    if current_effort and recipe.id.lower().endswith(f"-{current_effort}"):
        base_id = recipe.id[: -(len(current_effort) + 1)]
    elif current_effort is None:
        base_id = _EFFORT_SUFFIX_RE.sub("", recipe.id)
    else:
        base_id = recipe.id

    display_name = recipe.name or recipe.id
    if current_effort:
        current_word_re = re.compile(rf"\s+{re.escape(current_effort)}$", re.IGNORECASE)
        base_name = current_word_re.sub("", display_name)
    else:
        base_name = _EFFORT_WORD_RE.sub("", display_name)

    expanded: list[RecipeSpec] = []
    for effort in normalized:
        if adapter.effort_mode == "slug" and effort not in _AGY_EFFORTS:
            raise ValueError(
                f"{code.harness} does not support effort {effort!r}; "
                f"allowed: {', '.join(sorted(_AGY_EFFORTS))}"
            )
        if effort == current_effort:
            validate_node(code)
            expanded.append(recipe)
            continue
        if adapter.effort_mode == "slug":
            new_node = replace(code, model=f"{base_model}-{effort}", effort=None)
        else:
            new_node = replace(code, effort=effort)
        validate_node(new_node)
        new_nodes = dict(recipe.nodes, code=new_node)
        expanded.append(replace(
            recipe,
            id=f"{base_id}-{effort}",
            name=f"{base_name} {_EFFORT_LABELS[effort]}",
            nodes=new_nodes,
        ))
    return expanded


def validate_compatibility(recipe: RecipeSpec, track: TrackSpec) -> None:
    topology = recipe.topology
    prefix = f"{recipe.id} ({topology}) on {track.id}"
    if topology not in CODING_ROLES or len(recipe.reviewers) > 4 or recipe.nodes.keys() - ROLES:
        raise ValueError(f"Invalid recipe: {prefix}")
    for node in (*recipe.nodes.values(), *recipe.reviewers):
        validate_node(node)
    if track.kind == "coding":
        missing = CODING_ROLES[topology] - recipe.nodes.keys()
        if track.scout_dirs and topology in ("plan_zerg", "pipeline_review") and "scout" not in recipe.nodes:
            missing.add("scout")
        if missing:
            raise ValueError(f"{prefix} requires nodes: {', '.join(sorted(missing))}")
    elif track.kind == "turing":
        if topology not in ("solo", "plan_code", "plan_zerg", "pipeline_review"):
            raise ValueError(f"{prefix} does not support turing tracks")
        if not {"code", "review"} & recipe.nodes.keys():
            raise ValueError(f"{prefix} requires nodes.code or nodes.review")
    elif track.kind == "review":
        if topology in ("plan_code", "scout_plan_code"):
            raise ValueError(f"{prefix} does not support review tracks")
        minimum = {"pipeline_review": 1, "dual_review": 2}.get(topology, 0)
        if len(recipe.reviewers) < minimum:
            raise ValueError(f"{prefix} requires {minimum}–4 reviewers")
        if (topology == "solo" or not recipe.reviewers) and not {"review", "code"} & recipe.nodes.keys():
            raise ValueError(f"{prefix} requires nodes.review or nodes.code")
    else:
        raise ValueError(f"Unknown track kind: {track.kind}")
