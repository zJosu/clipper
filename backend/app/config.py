"""Application configuration loaded from environment variables (prefix ``CLIPPER_``) and ``.env``."""

from __future__ import annotations

import shutil
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent


def _default_ffmpeg(name: str) -> str:
    """Prefer Homebrew's keg-only ``ffmpeg-full`` (has libass) over whatever is on PATH."""
    full = Path(f"/opt/homebrew/opt/ffmpeg-full/bin/{name}")
    if full.exists():
        return str(full)
    return shutil.which(name) or name


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CLIPPER_",
        env_file=(REPO_DIR / ".env", BACKEND_DIR / ".env"),
        extra="ignore",
        populate_by_name=True,
    )

    # Server
    host: str = "127.0.0.1"
    port: int = 8000
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"])
    log_level: str = "INFO"
    log_json: bool = True

    # Storage
    data_dir: Path = REPO_DIR / "data"
    fonts_dir: Path = BACKEND_DIR / "assets" / "fonts"
    # motion graphics layer (HyperFrames): Node package with the composition template, Node.js binary, workers
    motion_dir: Path = REPO_DIR / "motion"
    node_bin: str = "node"
    motion_workers: int = Field(default=4, ge=1, le=8)

    # Binaries
    ffmpeg_bin: str = Field(default_factory=lambda: _default_ffmpeg("ffmpeg"))
    ffprobe_bin: str = Field(default_factory=lambda: _default_ffmpeg("ffprobe"))

    # AI models
    ollama_url: str = "http://127.0.0.1:11434"
    llm_model: str = "qwen3.5:9b"
    vision_model: str | None = "qwen3.5:9b"  # empty / None disables keyframe captioning
    llm_timeout_s: float = 600.0
    # How long Ollama keeps the model loaded after a request (Ollama's own default is 5m). Long enough to bridge
    # the gaps between captions → analysis windows → subtitle translation and consecutive jobs; "0" unloads now.
    llm_keep_alive: str = "15m"
    whisper_model: str = "mlx-community/whisper-large-v3-turbo"

    # Optional cloud LLM (OpenAI Responses API). Whisper always stays local; only the text/vision model moves.
    # "ollama" (default, free, private) or "openai"; the Settings screen can override it per installation.
    llm_provider: Literal["ollama", "openai"] = "ollama"
    # Read from OPENAI_API_KEY (the usual name) or CLIPPER_OPENAI_API_KEY, in the environment or `.env`.
    openai_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("CLIPPER_OPENAI_API_KEY", "OPENAI_API_KEY")
    )
    openai_base_url: str = "https://api.openai.com/v1"
    openai_llm_model: str = "gpt-6.2-sol"  # moments, hooks, publish texts, translations
    openai_vision_model: str = "gpt-6-luna"  # keyframe captions (cheap, accepts images)
    openai_timeout_s: float = 300.0
    openai_reasoning_effort: str = "low"

    # Resource limits (MacBook Air: fanless, 16 GB)
    max_pipeline_jobs: int = 1
    max_render_jobs: int = 1
    max_ffmpeg_procs: int = 2
    analysis_proxy_width: int = 320
    analysis_fps: float = 6.0
    min_free_disk_gb: float = 2.0

    # Behaviour
    auto_resume: bool = True
    prefer_hw_encoder: bool = True
    prevent_idle_sleep: bool = True  # macOS: hold `caffeinate -i` while jobs run

    @property
    def db_path(self) -> Path:
        return self.data_dir / "clipper.db"


@lru_cache
def get_settings() -> Settings:
    return Settings()
