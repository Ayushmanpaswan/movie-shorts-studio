from typing import List, Literal, Optional
from pydantic import BaseModel, Field


class TimeRangeInput(BaseModel):
    start: str = Field(..., description="Start time (HH:MM:SS, MM:SS, or seconds)")
    end: str = Field(..., description="End time (HH:MM:SS, MM:SS, or seconds)")


class CustomSegmentInput(BaseModel):
    start: str = Field(..., description="Start time (HH:MM:SS, MM:SS, or seconds)")
    end: str = Field(..., description="End time (HH:MM:SS, MM:SS, or seconds)")
    title: Optional[str] = Field(default=None, description="Optional label for this clip")


class CreateJobRequest(BaseModel):
    source_path: str = Field(..., description="Local path to the source movie file")
    cutting_mode: Literal["fixed", "scene", "custom", "viral"] = "fixed"

    # Pre-trim / exclude unwanted parts from main movie
    start_at: Optional[str] = None
    end_at: Optional[str] = None
    exclude_ranges: List[TimeRangeInput] = Field(default_factory=list)
    keep_intervals: List[TimeRangeInput] = Field(default_factory=list)

    # Fixed duration mode options
    clip_duration: float = Field(default=45.0, ge=3.0, le=600.0)
    overlap_seconds: float = Field(default=0.0, ge=0.0, le=30.0)
    max_clips: int = Field(default=0, ge=0, le=500, description="0 means entire movie")

    # Scene detection mode options
    scene_threshold: float = Field(default=27.0, ge=5.0, le=80.0)
    min_scene_seconds: float = Field(default=15.0, ge=3.0, le=120.0)
    max_scene_seconds: float = Field(default=58.0, ge=10.0, le=300.0)

    # AI Viral Clips Finder options
    viral_clip_duration: float = Field(default=40.0, ge=5.0, le=120.0)
    viral_analyze_speech: bool = False
    viral_ai_provider: Literal["local_free", "gemini_free", "groq_free"] = "local_free"
    viral_api_key: Optional[str] = None

    # Custom timestamps mode options
    custom_segments: List[CustomSegmentInput] = Field(default_factory=list)

    # Framing / Crop options
    crop_mode: Literal[
        "vertical_blur",
        "vertical_center",
        "vertical_smart_face",
        "vertical_custom_bg",
        "original",
    ] = "vertical_blur"
    background_media_path: Optional[str] = None
    quality: Literal["fast", "balanced", "high"] = "fast"

    # AI Subtitles options
    enable_subtitles: bool = False
    whisper_model: Literal["tiny", "base", "small"] = "base"
    subtitle_language: str = "auto"
    subtitle_style: Literal["modern_yellow", "clean_white", "box_caption"] = "modern_yellow"

    # Part label overlay
    add_part_label: bool = True
    part_label_prefix: str = "Part"

    # Global custom text on every generated short
    global_text: Optional[str] = Field(default=None, max_length=200)
    global_text_position: Literal["top", "middle", "bottom"] = "bottom"
    global_text_color: Literal["yellow", "white", "cyan", "red", "green"] = "yellow"
    global_text_style: Literal["box", "outline", "yellow_banner", "neon_glow", "red_alert"] = "box"
    global_text_size: Literal["small", "medium", "large"] = "medium"
    global_text_font: str = Field(default="Nirmala UI", max_length=60)

    # Transformative Creator Templates & Audio Modes
    creator_template: Literal["standard", "recap_frame", "fact_card", "reaction_split"] = "standard"
    add_progress_bar: bool = False
    watermark_text: Optional[str] = Field(default=None, max_length=60)
    audio_mode: Literal["original", "mute", "replace_audio", "mix_voiceover"] = "original"
    custom_audio_path: Optional[str] = None
    original_audio_volume: float = Field(default=0.15, ge=0.0, le=1.0)
    bgm_mode: Literal["none", "preset_lofi", "preset_suspense", "preset_upbeat", "custom"] = "none"
    bgm_audio_path: Optional[str] = None
    bgm_volume: float = Field(default=0.20, ge=0.0, le=1.0)


class ProbeLocalRequest(BaseModel):
    file_path: str


class TextOverlayInput(BaseModel):
    text: str = Field(..., min_length=1, max_length=200)
    start: float = Field(default=0.0, ge=0.0)
    end: float = Field(default=5.0, ge=0.1)
    position: Literal["top", "middle", "bottom"] = "middle"
    color: Literal["yellow", "white", "cyan", "red", "green"] = "yellow"
    style: Literal["box", "outline", "yellow_banner", "neon_glow", "red_alert"] = "box"
    size: Literal["small", "medium", "large"] = "medium"
    font_family: str = Field(default="Nirmala UI", max_length=60)


class EditClipRequest(BaseModel):
    trim_start: float = Field(default=0.0, ge=0.0)
    trim_end: Optional[float] = Field(default=None, ge=0.2)
    filter_preset: Literal[
        "none",
        "cinematic",
        "vibrant",
        "warm",
        "cool",
        "bw",
        "vintage",
        "sharpen",
    ] = "none"
    brightness: float = Field(default=0.0, ge=-0.3, le=0.3)
    contrast: float = Field(default=1.0, ge=0.7, le=1.6)
    saturation: float = Field(default=1.0, ge=0.0, le=2.0)
    speed: float = Field(default=1.0, ge=0.75, le=2.0)
    volume: float = Field(default=1.0, ge=0.0, le=2.5)
    fade_in_out: bool = False
    text_overlays: List[TextOverlayInput] = Field(default_factory=list)
    keep_part_label: Optional[bool] = None
    keep_subtitles: Optional[bool] = None
    creator_template: Optional[Literal["standard", "recap_frame", "fact_card", "reaction_split"]] = None
    add_progress_bar: Optional[bool] = None
    watermark_text: Optional[str] = Field(default=None, max_length=60)
    audio_mode: Optional[Literal["original", "mute", "replace_audio", "mix_voiceover"]] = None
    custom_audio_path: Optional[str] = None
    original_audio_volume: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    bgm_mode: Optional[Literal["none", "preset_lofi", "preset_suspense", "preset_upbeat", "custom"]] = None
    bgm_audio_path: Optional[str] = None
    bgm_volume: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    background_media_path: Optional[str] = None


class ViralScanRequest(BaseModel):
    source_path: str
    target_duration: float = Field(default=40.0, ge=5.0, le=120.0)
    max_clips: int = Field(default=6, ge=1, le=50)
    keep_intervals: List[TimeRangeInput] = Field(default_factory=list)
    start_at: Optional[str] = None
    end_at: Optional[str] = None
    exclude_ranges: List[TimeRangeInput] = Field(default_factory=list)
    analyze_speech: bool = False
    ai_provider: Literal["local_free", "gemini_free", "groq_free"] = "local_free"
    api_key: Optional[str] = None


class ApplyEditAllRequest(EditClipRequest):
    include_trim: bool = False
    source_clip_duration: Optional[float] = None


class SplitClipRequest(BaseModel):
    split_mode: Literal["at_time", "equal_parts", "chunk_seconds"] = "equal_parts"
    split_at: Optional[float] = Field(default=None, ge=0.5)
    parts_count: int = Field(default=2, ge=2, le=20)
    chunk_seconds: float = Field(default=15.0, ge=2.0, le=300.0)
