"""Setup wizard API — writes the destination/provider choice to state/config.json
and the secrets to worker/.env. No external calls (live 'Test connection' via
/api/setup/test/*). Secret keys are allowlisted to prevent arbitrary env injection."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import conn_check, envfile, paths
from app.models_catalog import catalog_with_costs, whisper_models
from plaud_worker.appconfig import TRANSCRIPTION_PROVIDERS, AppConfig

router = APIRouter(prefix="/api/setup")

_ALLOWED_SECRETS = {
    "NOTION_TOKEN", "OPENAI_API_KEY", "OPENAI_API_KEY_PERSONAL", "ANTHROPIC_API_KEY",
    "HF_TOKEN", "DEEPINFRA_API_KEY",
}


@router.get("/status")
def status() -> dict:
    sd = paths.state_dir()
    cfg = AppConfig.load(sd)
    return {
        "configured": (sd / "config.json").exists(),
        "destination": cfg.destination,
        "summarizer_provider": cfg.summarizer_provider,
        "summarizer_model": cfg.summarizer_model,
        "whisper_model": cfg.whisper_model,
        "transcription_provider": cfg.transcription_provider,
    }


@router.get("/models")
def models() -> dict:
    return {**catalog_with_costs(), "whisper_models": whisper_models()}


class ConfigIn(BaseModel):
    destination: str
    summarizer_provider: str
    summarizer_model: str
    whisper_model: str = ""
    transcription_provider: str = "local"
    speaker_naming_enabled: bool = True
    notion_parent_page_id: str | None = None


@router.post("/config")
def write_config(body: ConfigIn) -> dict:
    if body.transcription_provider not in TRANSCRIPTION_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail=f"transcription_provider must be one of {list(TRANSCRIPTION_PROVIDERS)}",
        )
    AppConfig(
        destination=body.destination,
        speaker_naming_enabled=body.speaker_naming_enabled,
        summarizer_provider=body.summarizer_provider,
        summarizer_model=body.summarizer_model,
        whisper_model=body.whisper_model,
        transcription_provider=body.transcription_provider,
        notion_parent_page_id=body.notion_parent_page_id,
    ).save(paths.state_dir())
    return {"ok": True}


class SecretsIn(BaseModel):
    values: dict[str, str]


@router.post("/secrets")
def write_secrets(body: SecretsIn) -> dict:
    bad = sorted(set(body.values) - _ALLOWED_SECRETS)
    if bad:
        raise HTTPException(status_code=400, detail=f"unknown secret keys: {bad}")
    if any(("\n" in v) or ("\r" in v) for v in body.values.values()):
        raise HTTPException(status_code=400, detail="secret values must not contain newlines")
    envfile.upsert(paths.worker_env(), body.values)
    return {"ok": True, "written": sorted(body.values)}


class TokenIn(BaseModel):
    token: str


class KeyIn(BaseModel):
    key: str


@router.post("/test/notion")
def test_notion(body: TokenIn) -> dict:
    return conn_check.check_notion(body.token)


@router.post("/test/openai")
def test_openai(body: KeyIn) -> dict:
    return conn_check.check_openai(body.key)


@router.post("/test/anthropic")
def test_anthropic(body: KeyIn) -> dict:
    return conn_check.check_anthropic(body.key)


@router.post("/test/hf")
def test_hf(body: TokenIn) -> dict:
    return conn_check.check_hf(body.token)


@router.post("/test/deepinfra")
def test_deepinfra(body: KeyIn) -> dict:
    return conn_check.check_deepinfra(body.key)
