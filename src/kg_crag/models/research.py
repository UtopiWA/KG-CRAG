"""科研证据处理的资源配置。"""

from pathlib import PurePath

from pydantic import Field, field_validator

from kg_crag.models.domain import StrictModel


class ResearchConfig(StrictModel):
    enabled: bool = True
    max_input_chars: int = Field(default=36000, ge=8000, le=256000)
    max_sources: int = Field(default=16, ge=4, le=80)
    simple_input_chars: int = Field(default=14000, ge=4000, le=64000)
    simple_max_sources: int = Field(default=8, ge=2, le=40)
    source_window_chars: int = Field(default=1800, ge=500, le=12000)
    max_pages: int = Field(default=12, ge=1, le=40)
    max_tables: int = Field(default=12, ge=1, le=30)
    timeout_seconds: float = Field(default=60, gt=0, le=120)
    max_output_tokens: int = Field(default=4000, ge=1000, le=8000)
    max_repairs: int = Field(default=1, ge=0, le=2)
    prompt_path: str = "prompts/research-evidence-v2.txt"

    @field_validator("prompt_path")
    @classmethod
    def repository_prompt(cls, value: str) -> str:
        path = PurePath(value)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("research prompt must remain inside the repository")
        return path.as_posix()


class SemanticAssessmentConfig(StrictModel):
    enabled: bool = False
    max_sources: int = Field(default=16, ge=1, le=40)
    max_input_chars: int = Field(default=24000, ge=4000, le=64000)
    source_window_chars: int = Field(default=3000, ge=500, le=12000)
    timeout_seconds: float = Field(default=25, gt=0, le=60)
    max_output_tokens: int = Field(default=2400, ge=512, le=4000)
    prompt_path: str = "prompts/semantic-support-v1.txt"

    @field_validator("prompt_path")
    @classmethod
    def repository_prompt(cls, value: str) -> str:
        return ResearchConfig.repository_prompt(value)
