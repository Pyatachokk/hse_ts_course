from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


DEFAULT_MAX_REQUEST_BYTES = 25 * 1024 * 1024
DEFAULT_CHUNK_SECONDS = 600
DEFAULT_SPLIT_BITRATE = "64k"
SPLIT_MODES = {"auto", "always", "never"}


@dataclass(frozen=True)
class Provider:
    api_key: str
    model: str
    base_url: str
    name: str = "openai-compatible"


def die(message: str) -> None:
    print(f"Error: {message}", file=sys.stderr)
    raise SystemExit(1)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Transcribe audio with an OpenAI-compatible Audio API."
    )
    parser.add_argument("audio", nargs="+", help="Audio files to transcribe.")
    parser.add_argument(
        "--repo",
        type=Path,
        default=None,
        help="Repository root. Used to resolve relative paths. Defaults to nearest parent with .git.",
    )
    parser.add_argument("--out", help="Output path for a single audio file.")
    parser.add_argument("--out-dir", help="Output directory for multiple transcripts.")
    parser.add_argument(
        "--language",
        default=None,
        help="Language hint. Defaults to LECTURE_TRANSCRIBE_LANGUAGE from .env.",
    )
    parser.add_argument(
        "--response-format",
        default=None,
        help="API response format. Defaults to LECTURE_TRANSCRIBE_RESPONSE_FORMAT from .env.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing transcript files.",
    )
    parser.add_argument(
        "--split-mode",
        choices=sorted(SPLIT_MODES),
        default="auto",
        help="Local ffmpeg splitting mode for large audio.",
    )
    parser.add_argument(
        "--chunk-seconds",
        type=int,
        default=None,
        help="Seconds per local ffmpeg chunk (default: 600 or the duration limit if shorter).",
    )
    parser.add_argument(
        "--split-bitrate",
        default=DEFAULT_SPLIT_BITRATE,
        help="Bitrate for local MP3 chunks.",
    )
    parser.add_argument(
        "--max-request-bytes",
        type=int,
        default=DEFAULT_MAX_REQUEST_BYTES,
        help="Split audio above this request size in auto mode (default: 25 MiB).",
    )
    parser.add_argument(
        "--max-request-seconds",
        type=int,
        help="Also split audio above this duration in auto mode (default: no limit).",
    )
    parser.add_argument("--ffmpeg", help="Optional ffmpeg executable path.")
    parser.add_argument("--ffprobe", help="Optional ffprobe executable path.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve provider and output paths without calling the API.",
    )
    return parser.parse_args()


def find_repo_root(start: Path) -> Path:
    current = start.resolve()
    if current.is_file():
        current = current.parent
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate
    raise SystemExit(f"Could not find repository root from {start}")


def resolve_repo(repo_arg: Path | None) -> Path:
    if repo_arg is not None:
        return repo_arg.resolve()
    return find_repo_root(Path.cwd())


def config_value(name: str) -> str:
    return os.environ.get(name, "")


def normalize_base_url(value: str) -> str:
    base_url = value.strip().rstrip("/")
    audio_suffix = "/audio/transcriptions"
    if base_url.endswith(audio_suffix):
        return base_url[: -len(audio_suffix)].rstrip("/")
    return base_url


def require_config(name: str) -> str:
    value = config_value(name).strip()
    if not value:
        die(f"Set {name} to use the OpenAI-compatible transcription API.")
    return value


def resolve_provider() -> Provider:
    api_key = require_config("OPENAI_COMPATIBLE_API_KEY")
    base_url = normalize_base_url(require_config("OPENAI_COMPATIBLE_BASE_URL"))
    try:
        url = urlsplit(base_url)
        if url.scheme not in {"http", "https"} or not url.hostname:
            raise ValueError
    except ValueError:
        die("OPENAI_COMPATIBLE_BASE_URL must be an absolute HTTP or HTTPS URL.")
    return Provider(
        api_key=api_key,
        base_url=base_url,
        model=require_config("OPENAI_COMPATIBLE_TRANSCRIBE_MODEL"),
    )


def mask_key(value: str) -> str:
    if len(value) <= 8:
        return "***"
    return f"{value[:4]}...{value[-4:]}"


def resolve_audio(path_value: str, repo: Path) -> Path:
    path = Path(path_value)
    if not path.is_absolute():
        path = repo / path
    path = path.resolve()
    if not path.exists():
        die(f"Audio file not found: {path}")
    if not path.is_file():
        die(f"Audio input is not a file: {path}")
    return path


def output_for_audio(audio_path: Path, args: argparse.Namespace, repo: Path) -> Path:
    if args.out:
        if len(args.audio) > 1:
            die("--out supports only one audio input.")
        out_path = Path(args.out)
        if not out_path.is_absolute():
            out_path = repo / out_path
        return out_path

    if args.out_dir:
        out_dir = Path(args.out_dir)
        if not out_dir.is_absolute():
            out_dir = repo / out_dir
    else:
        out_dir = audio_path.parent
    return out_dir / f"{audio_path.stem}.transcript.txt"


def validate_positive(value: int | None, option_name: str) -> None:
    if value is not None and value <= 0:
        die(f"{option_name} must be positive.")


def find_ffprobe(args: argparse.Namespace) -> str:
    candidates = [args.ffprobe]
    if args.ffmpeg:
        candidates.append(str(Path(args.ffmpeg).with_name("ffprobe")))
    candidates.append(shutil.which("ffprobe"))
    for candidate in candidates:
        if candidate:
            return candidate
    return ""


def audio_duration_seconds(path: Path, args: argparse.Namespace) -> float:
    ffprobe = find_ffprobe(args)
    if not ffprobe:
        die("ffprobe was not found on PATH; install ffprobe or pass --ffprobe.")

    command = [
        ffprobe,
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "json",
        str(path),
    ]
    result = subprocess.run(command, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        die(f"ffprobe failed for {path}: {result.stderr.strip()}")

    try:
        duration = float(json.loads(result.stdout)["format"]["duration"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        die(f"Could not read audio duration from ffprobe output for {path}: {exc}")
    if duration <= 0:
        die(f"ffprobe returned a non-positive duration for {path}: {duration}")
    return duration


def should_split(path: Path, args: argparse.Namespace) -> bool:
    if args.split_mode == "always":
        return True
    if args.split_mode == "never":
        return False

    if path.stat().st_size > args.max_request_bytes:
        return True
    return (
        args.max_request_seconds is not None
        and audio_duration_seconds(path, args) > args.max_request_seconds
    )


def find_ffmpeg(args: argparse.Namespace) -> str:
    candidates = [args.ffmpeg, shutil.which("ffmpeg")]
    for candidate in candidates:
        if candidate:
            return candidate
    return ""


def split_audio(path: Path, args: argparse.Namespace, work_dir: Path) -> list[Path]:
    ffmpeg = find_ffmpeg(args)
    if not ffmpeg:
        die("ffmpeg was not found on PATH; install ffmpeg or pass --ffmpeg.")

    chunk_dir = work_dir / "chunks"
    chunk_dir.mkdir(parents=True, exist_ok=True)
    pattern = chunk_dir / "chunk_%03d.mp3"
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(path),
        "-vn",
        "-ac",
        "1",
        "-c:a",
        "libmp3lame",
        "-b:a",
        args.split_bitrate,
        "-f",
        "segment",
        "-segment_time",
        str(args.chunk_seconds),
        "-reset_timestamps",
        "1",
        str(pattern),
    ]
    subprocess.run(command, check=True)
    chunks = sorted(chunk_dir.glob("chunk_*.mp3"))
    if not chunks:
        die(f"ffmpeg produced no chunks for {path}")
    if any(chunk.stat().st_size > args.max_request_bytes for chunk in chunks):
        die("Generated chunks exceed the request size; reduce --chunk-seconds.")
    return chunks


def create_client(provider: Provider) -> Any:
    try:
        from openai import OpenAI
    except ImportError:
        die("openai package is not installed. Run with `uv run --with openai ...`.")

    return OpenAI(api_key=provider.api_key, base_url=provider.base_url)


def format_result(result: Any) -> str:
    if isinstance(result, str):
        return result
    text = getattr(result, "text", None)
    if isinstance(text, str):
        return text
    if hasattr(result, "model_dump"):
        return json.dumps(result.model_dump(), ensure_ascii=False, indent=2)
    return str(result)


def transcribe_one(client: Any, audio_path: Path, provider: Provider, args: argparse.Namespace) -> str:
    payload: dict[str, Any] = {"model": provider.model}
    if args.response_format:
        payload["response_format"] = args.response_format
    if args.language:
        payload["language"] = args.language

    with audio_path.open("rb") as audio_file:
        result = client.audio.transcriptions.create(file=audio_file, **payload)
    return format_result(result)


def transcribe_audio(client: Any, audio_path: Path, provider: Provider, args: argparse.Namespace) -> str:
    if not should_split(audio_path, args):
        return transcribe_one(client, audio_path, provider, args)

    with tempfile.TemporaryDirectory(prefix="lecture_transcribe_chunks_") as tmp_name:
        chunks = split_audio(audio_path, args, Path(tmp_name))
        outputs: list[str] = []
        for index, chunk in enumerate(chunks, start=1):
            print(f"Transcribing chunk {index}/{len(chunks)}: {chunk}", file=sys.stderr)
            outputs.append(transcribe_one(client, chunk, provider, args))
        return "\n\n".join(output.strip() for output in outputs if output.strip())


def main() -> int:
    args = parse_args()

    repo = resolve_repo(args.repo)
    if args.language is None:
        args.language = config_value("LECTURE_TRANSCRIBE_LANGUAGE") or None
    if args.response_format is None:
        args.response_format = config_value("LECTURE_TRANSCRIBE_RESPONSE_FORMAT") or None

    provider = resolve_provider()
    validate_positive(args.chunk_seconds, "--chunk-seconds")
    validate_positive(args.max_request_bytes, "--max-request-bytes")
    validate_positive(args.max_request_seconds, "--max-request-seconds")
    if args.chunk_seconds is None:
        args.chunk_seconds = DEFAULT_CHUNK_SECONDS
        if args.max_request_seconds is not None:
            args.chunk_seconds = min(args.chunk_seconds, args.max_request_seconds)
    elif args.max_request_seconds and args.chunk_seconds > args.max_request_seconds:
        die("--chunk-seconds cannot exceed --max-request-seconds.")

    audio_paths = [resolve_audio(value, repo) for value in args.audio]
    output_paths = [output_for_audio(path, args, repo) for path in audio_paths]

    plan = {
        "provider": {
            "name": provider.name,
            "model": provider.model,
            "base_url": provider.base_url,
            "api_key": mask_key(provider.api_key),
        },
        "language": args.language,
        "chunk_seconds": args.chunk_seconds,
        "max_request_bytes": args.max_request_bytes,
        "max_request_seconds": args.max_request_seconds,
        "items": [
            {
                "audio": str(audio),
                "output": str(output),
                "size": audio.stat().st_size,
                "split": should_split(audio, args),
            }
            for audio, output in zip(audio_paths, output_paths)
        ],
    }
    if args.dry_run:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0

    client = create_client(provider)
    for audio_path, output_path in zip(audio_paths, output_paths):
        if output_path.exists() and not args.overwrite:
            print(f"skip existing: {output_path}")
            continue
        output_path.parent.mkdir(parents=True, exist_ok=True)
        transcript = transcribe_audio(client, audio_path, provider, args)
        output_path.write_text(transcript, encoding="utf-8")
        print(f"wrote: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
