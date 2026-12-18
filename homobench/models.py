"""Track contracts and serializable run results."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import NotRequired, TypedDict


@dataclass(frozen=True)
class NodeSpec:
    harness: str
    model: str
    effort: str | None = None
    extra_args: tuple[str, ...] = ()
    command_template: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        data = {"harness": self.harness, "model": self.model}
        if self.effort:
            data["effort"] = self.effort
        if self.extra_args:
            data["extra_args"] = list(self.extra_args)
        if self.command_template:
            data["command_template"] = list(self.command_template)
        return data


@dataclass(frozen=True)
class RecipeSpec:
    id: str
    topology: str
    nodes: dict[str, NodeSpec]
    reviewers: tuple[NodeSpec, ...] = ()
    name: str = ""
    author: str = ""
    description: str = ""
    schema_version: int = 2

    def to_dict(self) -> dict:
        return dict(schema_version=self.schema_version, id=self.id, name=self.name or self.id,
                    author=self.author, description=self.description, topology=self.topology,
                    nodes={k: v.to_dict() for k, v in self.nodes.items()},
                    reviewers=[node.to_dict() for node in self.reviewers])


@dataclass(frozen=True)
class SliceSpec:
    id: str
    title: str
    allowed_paths: tuple[str, ...]
    prompt: str


@dataclass(frozen=True)
class Finding:
    id: str
    weight: float
    any_keywords: tuple[str, ...]
    file_hints: tuple[str, ...] = ()
    severity: str | None = None


@dataclass(frozen=True)
class ReviewCase:
    id: str
    title: str
    dir: str
    expected_verdict: str
    required_findings: tuple[Finding, ...]
    optional_findings: tuple[Finding, ...]


@dataclass(frozen=True)
class TuringScene:
    id: str
    title: str
    prompt: str
    required_facts: tuple[Finding, ...]
    meme_keywords: tuple[str, ...]
    spam_keywords: tuple[str, ...]
    min_chars: int
    max_chars: int


@dataclass(frozen=True)
class TrackSpec:
    root: Path
    id: str
    title: str
    kind: str
    prompt: str
    description: str = ""
    allowed_paths: tuple[str, ...] = ()
    forbidden_paths: tuple[str, ...] = ()
    smoke_test_dir: str = "tests"
    hidden_test_dir: str = "hidden_tests"
    reference_deletions: tuple[str, ...] = ()
    parallel_slices: tuple[SliceSpec, ...] = ()
    scout_dirs: tuple[str, ...] = ()
    cases: tuple[ReviewCase, ...] = ()
    scenes: tuple[TuringScene, ...] = ()


@dataclass
class Changeset:
    added: dict[str, bytes] = field(default_factory=dict)
    modified: dict[str, bytes] = field(default_factory=dict)
    deleted: set[str] = field(default_factory=set)
    unified_diff: str = ""
    changed_lines: int = 0

    @property
    def all_changed_paths(self) -> set[str]:
        return self.added.keys() | self.modified.keys() | self.deleted


@dataclass
class AgentCallResult:
    ok: bool
    timed_out: bool = False
    response: str = ""
    duration_seconds: float = 0.0
    input_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    cache_read_tokens: int | None = None
    model: str = ""
    backend: str = ""
    external_quota: bool = False
    raw_error: str | None = None
    phase: str = ""
    harness: str = ""
    effort: str | None = None
    reported_cost_usd: float | None = None


CallTrace = AgentCallResult


@dataclass
class TestResult:
    tests_run: int = 0
    passed: int = 0
    failures: int = 0
    errors: int = 0
    skipped: int = 0
    discovery_errors: int = 0
    details: str = ""
    runner_error: str | None = None
    timed_out: bool = False
    test_ids: list[str] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not (self.runner_error or self.timed_out or self.discovery_errors) and self.tests_run > 0

    @property
    def pass_rate(self) -> float:
        return self.passed / self.tests_run if self.valid else 0.0

    @property
    def perfect(self) -> bool:
        return self.pass_rate == 1 and not (self.skipped or self.failures or self.errors)


@dataclass
class Score:
    pass_rate: float
    wall_seconds: float = 0.0
    shared_gemini_usd_eq: float | None = 0.0
    external_astra_calls: int = 0
    cleanliness: float | None = None
    review_f1: float | None = None
    false_block_rate: float | None = None
    finding_recall: float | None = None
    optional_hit_rate: float | None = None
    estimated_total_usd: float | None = None
    external_calls: int = 0
    passed_tests: int | None = None
    total_tests: int | None = None
    timed_out: bool = False
    turing_fact_retention: float | None = None
    turing_anti_slop: float | None = None
    turing_meme_balance: float | None = None


@dataclass
class CaseResult:
    id: str
    expected_verdict: str
    verdict: str
    required_hits: list[str]
    optional_hits: list[str]
    response: str


@dataclass
class SceneResult:
    id: str
    title: str
    response: str
    required_hits: list[str]
    fact_retention: float
    anti_slop_score: float
    meme_balance: float
    score: float


@dataclass
class RunReport:
    track: str
    workflow: str
    score: Score
    calls: list[AgentCallResult] = field(default_factory=list)
    cases: list[CaseResult | SceneResult] = field(default_factory=list)
    hidden: TestResult | None = None
    smoke: TestResult | None = None
    changed_paths: list[str] = field(default_factory=list)
    changed_lines: int = 0
    reference_diff_lines: int = 0
    unified_diff: str = ""
    workflow_violations: list[str] = field(default_factory=list)
    merge_conflicts: list[str] = field(default_factory=list)
    failed_slices: list[str] = field(default_factory=list)
    recipe_id: str = ""
    recipe_fingerprint: str = ""
    recipe: RecipeSpec | None = None
    regrade_capable: bool = False
    changes: dict | None = None
    track_hash: str = ""


class SubmissionBundle(TypedDict):
    bundle_version: int
    submission_id: str
    created_at: str
    author: str
    author_github_login: NotRequired[str]
    author_avatar_url: NotRequired[str]
    author_profile_url: NotRequired[str]
    notes: str
    mock: bool
    trust_tier: str
    environment: dict
    track_hashes: dict[str, str]
    recipes: dict[str, dict]
    runs: list[dict]


class RegradeReport(TypedDict):
    submission_id: str
    trust_tier: str
    tampered: bool
    errors: list[str]
    error: NotRequired[str]
    verified_entries: list[dict]
    runs: list[dict]
