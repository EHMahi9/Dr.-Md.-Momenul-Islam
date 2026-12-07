"""
Phase 3 Stage 3.2 - P1-4 Frontend Architecture Reconciliation & Audio Ingest Specification.
Reconciles:
1. Frontend framework disposition: Authoritatively maintains the existing React 18 + Vite 5 SPA.
2. Audio Ingest API Contract: Validates browser WebM Opus ingest, file size bounds, and server-side 16 kHz PCM transcoding.
"""

from typing import Tuple, Dict, Any
from pydantic import BaseModel, Field, field_validator


class AudioIngestConfig(BaseModel):
    accepted_mimes: list[str] = ["audio/webm", "audio/webm;codecs=opus", "audio/ogg", "audio/wav"]
    max_duration_seconds: float = 120.0
    max_payload_bytes: int = 5 * 1024 * 1024  # 5 MiB
    target_sample_rate: int = 16000           # 16 kHz mono PCM for Whisper ASR
    target_channels: int = 1


class AudioUploadMetadata(BaseModel):
    mime_type: str
    file_size_bytes: int = Field(..., gt=0)
    client_duration_seconds: float = Field(..., gt=0.0)

    @field_validator("mime_type")
    @classmethod
    def validate_mime(cls, v: str) -> str:
        clean = v.split(";")[0].strip().lower()
        if clean not in ["audio/webm", "audio/ogg", "audio/wav"]:
            raise ValueError(f"Unsupported audio MIME type '{v}'. Expected audio/webm or audio/ogg.")
        return v


class AudioTranscodingContract:
    @staticmethod
    def validate_and_plan_transcode(upload: AudioUploadMetadata, config: AudioIngestConfig) -> Dict[str, Any]:
        """
        Validates client audio upload against API boundary limits and
        specifies the required server-side FFmpeg transcoding pipeline.
        """
        if upload.file_size_bytes > config.max_payload_bytes:
            raise ValueError(f"Payload size {upload.file_size_bytes} exceeds 5 MiB limit.")

        if upload.client_duration_seconds > config.max_duration_seconds:
            raise ValueError(f"Audio duration {upload.client_duration_seconds}s exceeds 120s limit.")

        # Transcode specification for Whisper ASR
        ffmpeg_cmd = (
            f"ffmpeg -i input_client.{upload.mime_type.split('/')[-1]} "
            f"-ar {config.target_sample_rate} -ac {config.target_channels} "
            f"-f wav -acodec pcm_s16le output_whisper.wav"
        )

        return {
            "status": "ACCEPTED",
            "source_mime": upload.mime_type,
            "target_format": "WAV_PCM_S16LE",
            "target_sample_rate": config.target_sample_rate,
            "target_channels": config.target_channels,
            "ffmpeg_pipeline": ffmpeg_cmd
        }
