"""Deterministic catalogs and blueprints for the Mulaqat adaptive interview."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

INTERVIEW_TYPES = (
    "recruiter", "behavioral", "technical", "hiring_manager", "system_design", "full",
)
ROLE_FAMILIES = (
    "software", "data", "product", "design", "sales", "marketing", "finance", "consulting", "campus",
)
SENIORITIES = ("entry", "mid", "senior", "lead")
DURATIONS = (10, 20, 30, 45, 60)
MAX_JOB_DESCRIPTION_CHARS = 6000

ROLE_COMPETENCIES: dict[str, tuple[str, ...]] = {
    "software": ("technical_fundamentals", "delivery_impact", "debugging_judgment", "collaboration"),
    "data": ("analytical_reasoning", "data_quality", "modeling_judgment", "stakeholder_communication"),
    "product": ("product_sense", "prioritization", "metrics_reasoning", "cross_functional_leadership"),
    "design": ("user_empathy", "design_process", "critique_reasoning", "cross_functional_collaboration"),
    "sales": ("discovery", "objection_handling", "commercial_impact", "relationship_building"),
    "marketing": ("customer_insight", "campaign_strategy", "measurement", "creative_judgment"),
    "finance": ("financial_reasoning", "risk_judgment", "accuracy", "business_communication"),
    "consulting": ("structured_problem_solving", "hypothesis_driven_reasoning", "client_communication", "impact"),
    "campus": ("learning_agility", "fundamentals", "initiative", "teamwork"),
}

ROUND_OBJECTIVES: dict[str, tuple[str, ...]] = {
    "recruiter_screen": ("motivation_and_fit", "career_narrative", "role_expectations"),
    "behavioral": ("ownership", "collaboration", "learning_from_setbacks"),
    "technical_depth": ("core_knowledge", "applied_reasoning", "tradeoff_judgment"),
    "hiring_manager": ("scope_and_impact", "execution_judgment", "team_contribution"),
    "system_design": ("requirements_clarification", "architecture_tradeoffs", "reliability_and_scale"),
}

FORMAT_ROUNDS: dict[str, tuple[str, ...]] = {
    "recruiter": ("recruiter_screen",),
    "behavioral": ("behavioral",),
    "technical": ("technical_depth",),
    "hiring_manager": ("hiring_manager",),
    "system_design": ("system_design",),
    "full": ("recruiter_screen", "technical_depth", "behavioral", "hiring_manager", "system_design"),
}

ROUND_LABELS = {
    "recruiter_screen": "Recruiter screen",
    "behavioral": "Behavioral interview",
    "technical_depth": "Technical depth",
    "hiring_manager": "Hiring manager interview",
    "system_design": "Spoken system design (discussion only; no coding)",
}


@dataclass(frozen=True)
class InterviewRound:
    id: str
    label: str
    objectives: tuple[str, ...]
    turn_budget: int
    duration_minutes: int
    max_probes: int

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["objectives"] = list(self.objectives)
        return data


@dataclass(frozen=True)
class InterviewBlueprint:
    schema_version: int
    interview_type: str
    role_family: str
    target_role: str
    seniority: str
    duration_minutes: int
    initial_difficulty: int
    total_turn_budget: int
    max_probes: int
    role_competencies: tuple[str, ...]
    rounds: tuple[InterviewRound, ...]
    spoken_only: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "role_competencies": list(self.role_competencies),
            "rounds": [round_.to_dict() for round_ in self.rounds],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "InterviewBlueprint":
        return cls(
            schema_version=int(data.get("schema_version", 1)),
            interview_type=str(data["interview_type"]),
            role_family=str(data["role_family"]),
            target_role=str(data["target_role"]),
            seniority=str(data["seniority"]),
            duration_minutes=int(data["duration_minutes"]),
            initial_difficulty=int(data["initial_difficulty"]),
            total_turn_budget=int(data["total_turn_budget"]),
            max_probes=int(data["max_probes"]),
            role_competencies=tuple(data.get("role_competencies", ())),
            rounds=tuple(
                InterviewRound(
                    id=str(item["id"]),
                    label=str(item["label"]),
                    objectives=tuple(item.get("objectives", ())),
                    turn_budget=int(item["turn_budget"]),
                    duration_minutes=int(item["duration_minutes"]),
                    max_probes=int(item["max_probes"]),
                )
                for item in data.get("rounds", ())
            ),
            spoken_only=bool(data.get("spoken_only", True)),
        )


def validate_setup(config: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize setup for both direct engine and API callers."""
    normalized = dict(config)
    interview_type = str(normalized.get("interview_type", "behavioral"))
    role_family = str(normalized.get("role_family", "software"))
    seniority = str(normalized.get("seniority", "mid"))
    duration = int(normalized.get("duration", 20))
    difficulty = int(normalized.get("difficulty", 3))
    target_role = str(normalized.get("target_role", "")).strip()
    job_description = str(normalized.get("job_description") or "").strip()

    if interview_type not in INTERVIEW_TYPES:
        raise ValueError(f"Unsupported interview_type: {interview_type}")
    if role_family not in ROLE_FAMILIES:
        raise ValueError(f"Unsupported role_family: {role_family}")
    if seniority not in SENIORITIES:
        raise ValueError(f"Unsupported seniority: {seniority}")
    if duration not in DURATIONS:
        raise ValueError(f"Duration must be one of {DURATIONS}.")
    if interview_type == "full" and duration < 20:
        raise ValueError("A full interview requires at least 20 minutes.")
    if not 1 <= difficulty <= 5:
        raise ValueError("Difficulty must be between 1 and 5.")
    if not target_role or len(target_role) > 200:
        raise ValueError("target_role is required and must be at most 200 characters.")
    if len(job_description) > MAX_JOB_DESCRIPTION_CHARS:
        raise ValueError(f"job_description must be at most {MAX_JOB_DESCRIPTION_CHARS} characters.")

    resume_artifact_id = normalized.get("resume_artifact_id")
    if resume_artifact_id is not None:
        resume_artifact_id = int(resume_artifact_id)
        if resume_artifact_id <= 0:
            raise ValueError("resume_artifact_id must be a positive integer.")

    return {
        "interview_type": interview_type,
        "role_family": role_family,
        "target_role": target_role,
        "seniority": seniority,
        "duration": duration,
        "difficulty": difficulty,
        "resume_artifact_id": resume_artifact_id,
        "job_description": job_description,
    }


def build_interview_blueprint(config: dict[str, Any]) -> InterviewBlueprint:
    """Build the same blueprint for the same validated setup every time."""
    setup = validate_setup(config)
    round_ids = FORMAT_ROUNDS[setup["interview_type"]]
    # Roughly one substantive answer per 2.5 minutes, with enough turns for
    # every full-interview round and at least two competencies in one-round modes.
    total_turns = max(len(round_ids), 2, round(setup["duration"] / 2.5))
    max_probes = 1 if setup["difficulty"] >= 4 else 2
    base, remainder = divmod(total_turns, len(round_ids))
    duration_base, duration_remainder = divmod(setup["duration"], len(round_ids))
    role_objectives = ROLE_COMPETENCIES[setup["role_family"]]

    rounds: list[InterviewRound] = []
    for index, round_id in enumerate(round_ids):
        generic = ROUND_OBJECTIVES[round_id]
        # Role objectives make every format role-aware while stable generic
        # objectives keep rubric semantics comparable across role families.
        objectives = tuple(dict.fromkeys((role_objectives[index % len(role_objectives)],) + generic))
        rounds.append(InterviewRound(
            id=round_id,
            label=ROUND_LABELS[round_id],
            objectives=objectives,
            turn_budget=base + (1 if index < remainder else 0),
            duration_minutes=duration_base + (1 if index < duration_remainder else 0),
            max_probes=max_probes,
        ))

    return InterviewBlueprint(
        schema_version=1,
        interview_type=setup["interview_type"],
        role_family=setup["role_family"],
        target_role=setup["target_role"],
        seniority=setup["seniority"],
        duration_minutes=setup["duration"],
        initial_difficulty=setup["difficulty"],
        total_turn_budget=total_turns,
        max_probes=max_probes,
        role_competencies=role_objectives,
        rounds=tuple(rounds),
        spoken_only=True,
    )
