"""AssemblyAI MCP Server - Main implementation."""

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Annotated, Optional

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, WithJsonSchema

# Constants
BASE_URL = "https://api.assemblyai.com/v2"
UPLOAD_ENDPOINT = f"{BASE_URL}/upload"
TRANSCRIPT_ENDPOINT = f"{BASE_URL}/transcript"
LLM_GATEWAY_ENDPOINT = "https://llm-gateway.assemblyai.com/v1/chat/completions"
DEFAULT_LLM_MODEL = os.getenv("LLM_MODEL", "claude-sonnet-4-5-20250929")
POLL_INTERVAL = 3  # seconds between status checks
DEFAULT_TIMEOUT = 600  # 10 minutes max wait
MAX_FILE_SIZE = 2.2 * 1024**3  # 2.2GB
CHUNK_SIZE = 8192  # 8KB chunks for file upload


def get_api_key() -> str:
    """
    Load API key from ASSEMBLYAI_API_KEY environment variable.

    Returns:
        API key string

    Raises:
        ValueError: If API key is not set
    """
    api_key = os.getenv("ASSEMBLYAI_API_KEY")
    if not api_key:
        raise ValueError(
            "ASSEMBLYAI_API_KEY environment variable is required. "
            "Get your API key at https://www.assemblyai.com/dashboard"
        )
    return api_key


def _validate_file(file_path: str) -> Path:
    """
    Validate that the file exists, is readable, and meets size requirements.

    Args:
        file_path: Path to the audio/video file

    Returns:
        Path object for the validated file

    Raises:
        FileNotFoundError: If file doesn't exist
        ValueError: If file is empty or exceeds size limit
    """
    path = Path(file_path).expanduser().resolve()

    if not path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")

    if not path.is_file():
        raise ValueError(f"Path is not a file: {file_path}")

    file_size = path.stat().st_size

    if file_size == 0:
        raise ValueError(f"File is empty: {file_path}")

    if file_size > MAX_FILE_SIZE:
        size_gb = file_size / (1024**3)
        raise ValueError(
            f"File exceeds 2.2GB limit: {size_gb:.2f}GB. "
            "Consider splitting or compressing the file."
        )

    return path


async def _upload_to_assemblyai(file_path: Path, api_key: str) -> str:
    """
    Upload a file to AssemblyAI's upload endpoint.

    Args:
        file_path: Path object to the file to upload
        api_key: AssemblyAI API key

    Returns:
        Upload URL string

    Raises:
        httpx.RequestError: On network errors
        ValueError: On API errors
    """
    headers = {
        "Authorization": api_key,
        "Content-Type": "application/octet-stream",
    }

    try:
        async with httpx.AsyncClient(timeout=300.0) as client:
            with open(file_path, "rb") as f:
                # Read file in chunks for memory efficiency
                async def file_generator():
                    while chunk := f.read(CHUNK_SIZE):
                        yield chunk

                response = await client.post(
                    UPLOAD_ENDPOINT,
                    headers=headers,
                    content=file_generator(),
                )

                if response.status_code == 401 or response.status_code == 403:
                    raise ValueError(
                        "Invalid API key. Please check your ASSEMBLYAI_API_KEY "
                        "environment variable."
                    )

                if response.status_code == 429:
                    raise ValueError(
                        "Rate limit exceeded. Please try again later or upgrade "
                        "your plan at https://www.assemblyai.com/pricing"
                    )

                if response.status_code >= 500:
                    raise ValueError(
                        f"AssemblyAI service error (HTTP {response.status_code}). "
                        "Please try again later."
                    )

                if response.status_code != 200:
                    error_detail = response.text
                    try:
                        error_json = response.json()
                        error_detail = error_json.get("error", error_detail)
                    except Exception:
                        pass
                    raise ValueError(f"Upload failed: {error_detail}")

                result = response.json()
                upload_url = result.get("upload_url")

                if not upload_url:
                    raise ValueError("No upload_url in response")

                return upload_url

    except httpx.RequestError as e:
        raise ValueError(f"Network error during upload: {str(e)}")


async def _submit_transcription(
    upload_url: str,
    api_key: str,
    language_code: Optional[str] = None,
    speaker_labels: bool = False,
) -> str:
    """
    Submit a transcription job to AssemblyAI.

    Args:
        upload_url: The URL returned from file upload
        api_key: AssemblyAI API key
        language_code: Optional language code (e.g., 'en', 'es')
        speaker_labels: Whether to enable speaker diarization

    Returns:
        Transcript ID string

    Raises:
        ValueError: On API errors
    """
    headers = {
        "Authorization": api_key,
        "Content-Type": "application/json",
    }

    payload = {
        "audio_url": upload_url,
        "speaker_labels": speaker_labels,
    }

    # Only include language_code if specified
    if language_code:
        payload["language_code"] = language_code

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                TRANSCRIPT_ENDPOINT,
                headers=headers,
                json=payload,
            )

            if response.status_code == 401 or response.status_code == 403:
                raise ValueError("Invalid API key")

            if response.status_code == 400:
                error_detail = response.text
                try:
                    error_json = response.json()
                    error_detail = error_json.get("error", error_detail)
                except Exception:
                    pass
                raise ValueError(f"Invalid request: {error_detail}")

            if response.status_code == 429:
                raise ValueError("Rate limit exceeded. Try again later")

            if response.status_code >= 500:
                raise ValueError(
                    f"AssemblyAI service error (HTTP {response.status_code})"
                )

            if response.status_code != 200:
                raise ValueError(f"Transcription submission failed: {response.text}")

            result = response.json()
            transcript_id = result.get("id")

            if not transcript_id:
                raise ValueError("No transcript ID in response")

            return transcript_id

    except httpx.RequestError as e:
        raise ValueError(f"Network error: {str(e)}")


async def _poll_until_ready(
    transcript_id: str,
    api_key: str,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict:
    """
    Poll the transcript status until it's completed or times out.

    Args:
        transcript_id: The transcript ID to poll
        api_key: AssemblyAI API key
        timeout: Maximum seconds to wait (default: 600)

    Returns:
        Complete transcript object dict

    Raises:
        ValueError: On API errors or transcript processing errors
    """
    headers = {
        "Authorization": api_key,
    }

    url = f"{TRANSCRIPT_ENDPOINT}/{transcript_id}"
    start_time = asyncio.get_event_loop().time()

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            while True:
                elapsed = asyncio.get_event_loop().time() - start_time

                if elapsed >= timeout:
                    # Return partial result on timeout
                    return {
                        "status": "timeout",
                        "transcript_id": transcript_id,
                        "message": (
                            f"Transcription still processing after {timeout}s. "
                            f"Use get_transcript_status('{transcript_id}') to check later."
                        ),
                    }

                response = await client.get(url, headers=headers)

                if response.status_code == 401 or response.status_code == 403:
                    raise ValueError("Invalid API key")

                if response.status_code == 404:
                    raise ValueError(f"Transcript not found: {transcript_id}")

                if response.status_code >= 500:
                    raise ValueError(f"Service error (HTTP {response.status_code})")

                if response.status_code != 200:
                    raise ValueError(f"Failed to get status: {response.text}")

                result = response.json()
                status = result.get("status")

                if status == "completed":
                    return result

                if status == "error":
                    error_msg = result.get("error", "Unknown error")
                    raise ValueError(f"Transcription failed: {error_msg}")

                # Status is "queued" or "processing", keep polling
                await asyncio.sleep(POLL_INTERVAL)

    except httpx.RequestError as e:
        raise ValueError(f"Network error: {str(e)}")


# Initialize FastMCP server
# PORT set means a remote deployment (Railway/cloud) over streamable HTTP;
# otherwise we run locally over stdio.
REMOTE = bool(os.getenv("PORT"))
host = "0.0.0.0" if REMOTE else "127.0.0.1"
port = int(os.getenv("PORT", "8000"))

# Optional shared secret for remote deployments: the endpoint becomes /mcp/<secret>
# so the server can't be used (on our API key) by anyone who only knows the host.
MCP_SECRET = os.getenv("MCP_SECRET")

mcp = FastMCP(
    name="AssemblyAI",
    host=host,
    port=port,
    json_response=True,
    stateless_http=True,
    streamable_http_path=f"/mcp/{MCP_SECRET}" if MCP_SECRET else "/mcp",
)


class ChatGPTFile(BaseModel):
    """File object ChatGPT sends for params listed in _meta["openai/fileParams"]."""

    download_url: str
    file_id: str
    mime_type: Optional[str] = None
    file_name: Optional[str] = None


# OpenAI's plugin review wants the file param as a plain inline object declaring all
# four properties, with only download_url and file_id required (no $ref / anyOf null).
CHATGPT_FILE_SCHEMA = {
    "type": "object",
    "description": "An audio or video file the user uploaded in ChatGPT",
    "properties": {
        "download_url": {"type": "string"},
        "file_id": {"type": "string"},
        "mime_type": {"type": "string"},
        "file_name": {"type": "string"},
    },
    "required": ["download_url", "file_id"],
}


def _slim_utterances(utterances: list) -> list:
    """Drop per-word data from utterances; it is ~85% of the payload and rarely needed."""
    return [
        {k: u.get(k) for k in ("speaker", "text", "start", "end", "confidence")}
        for u in utterances
    ]


async def upload_file(file_path: str) -> str:
    """
    Upload an audio or video file to AssemblyAI.

    This tool uploads a local file to AssemblyAI's servers and returns an upload URL
    that can be used with the transcribe() tool. The file must be under 2.2GB.

    Supported formats: MP3, WAV, FLAC, MP4, WebM, and many others.

    Args:
        file_path: Absolute or relative path to the audio/video file

    Returns:
        JSON string with the upload_url

    Example:
        >>> upload_file("/path/to/audio.mp3")
        {"upload_url": "https://cdn.assemblyai.com/upload/..."}
    """
    try:
        api_key = get_api_key()
        path = _validate_file(file_path)
        upload_url = await _upload_to_assemblyai(path, api_key)

        return json.dumps({
            "upload_url": upload_url,
            "file_name": path.name,
            "file_size_mb": round(path.stat().st_size / (1024**2), 2),
        }, indent=2)

    except Exception as e:
        raise ToolError(str(e)) from e


# upload_file reads from the disk of the machine running the server. That is the
# user's machine over stdio, but on a remote deployment it would be the server's own
# filesystem, so only expose it locally. Remote clients pass a URL or file to transcribe.
if not REMOTE:
    mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, openWorldHint=False
        ),
    )(upload_file)


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, openWorldHint=True
    ),
    meta={"openai/fileParams": ["file"]},
)
async def transcribe(
    upload_url: Optional[str] = None,
    file: Annotated[Optional[ChatGPTFile], WithJsonSchema(CHATGPT_FILE_SCHEMA)] = None,
    language_code: Optional[str] = None,
    speaker_labels: bool = False,
) -> str:
    """
    Transcribe speech from an audio or video file and wait for completion.

    Pass exactly one source: upload_url (a URL from upload_file(), or any public
    audio/video URL such as mp3, wav, mp4, mov, webm) or file (a file uploaded in
    ChatGPT). Polls until the transcription is complete or times out (10 minutes).

    Args:
        upload_url: URL from upload_file(), or a public audio/video URL
        file: A file the user uploaded in ChatGPT (sent automatically by ChatGPT)
        language_code: Optional language code ('en', 'es', 'fr', etc.).
                      If not specified, language is auto-detected.
        speaker_labels: Enable speaker diarization to identify different speakers
                       (default: False)

    Returns:
        JSON string with the transcript text and metadata

    Example:
        >>> transcribe("https://cdn.assemblyai.com/upload/...", speaker_labels=True)
        {
          "status": "completed",
          "text": "Hello, how are you?",
          "words": [...],
          "utterances": [...]
        }
    """
    try:
        api_key = get_api_key()

        audio_url = file.download_url if file else upload_url
        if not audio_url:
            raise ValueError("Provide upload_url or file")

        # Submit transcription job
        transcript_id = await _submit_transcription(
            audio_url,
            api_key,
            language_code,
            speaker_labels,
        )

        # Poll until ready
        result = await _poll_until_ready(transcript_id, api_key)

        # Format response based on status
        if result.get("status") == "timeout":
            return json.dumps(result, indent=2)

        # Extract relevant fields for completed transcription
        response = {
            "status": "completed",
            "transcript_id": result.get("id"),
            "text": result.get("text", ""),
            "confidence": result.get("confidence"),
            "audio_duration": result.get("audio_duration"),
            "language_code": result.get("language_code"),
        }

        # Include speaker labels if requested
        if speaker_labels and result.get("utterances"):
            response["utterances"] = _slim_utterances(result.get("utterances"))

        # Include word-level data
        if result.get("words"):
            response["word_count"] = len(result.get("words"))
            # Don't include full words array to keep response manageable

        return json.dumps(response, indent=2)

    except Exception as e:
        raise ToolError(str(e)) from e


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, openWorldHint=False
    ),
)
async def get_transcript_status(transcript_id: str) -> str:
    """
    Get the status and results of a transcript by ID.

    Use this tool to check on a transcript that's still processing or to retrieve
    the full details of a completed transcript.

    Args:
        transcript_id: The transcript ID (from transcribe() or timeout message)

    Returns:
        JSON string with status and transcript data

    Example:
        >>> get_transcript_status("abc123")
        {
          "status": "completed",
          "text": "Full transcript text...",
          ...
        }
    """
    try:
        api_key = get_api_key()

        headers = {
            "Authorization": api_key,
        }

        url = f"{TRANSCRIPT_ENDPOINT}/{transcript_id}"

        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(url, headers=headers)

            if response.status_code == 401 or response.status_code == 403:
                raise ToolError("Invalid API key")

            if response.status_code in (400, 404):
                raise ToolError(f"Transcript not found: {transcript_id}")

            if response.status_code != 200:
                raise ToolError(f"Failed to get transcript (HTTP {response.status_code})")

            result = response.json()

            # Return formatted response
            status = result.get("status")
            response_data = {
                "status": status,
                "transcript_id": result.get("id"),
            }

            if status == "completed":
                response_data.update({
                    "text": result.get("text", ""),
                    "confidence": result.get("confidence"),
                    "audio_duration": result.get("audio_duration"),
                    "language_code": result.get("language_code"),
                    "word_count": len(result.get("words", [])),
                })

                if result.get("utterances"):
                    response_data["utterances"] = _slim_utterances(result.get("utterances"))

            elif status == "error":
                response_data["error"] = result.get("error", "Unknown error")
            else:
                # queued or processing
                response_data["message"] = f"Transcript is {status}"

            return json.dumps(response_data, indent=2)

    except ToolError:
        raise
    except httpx.RequestError as e:
        raise ToolError(f"Network error: {str(e)}") from e
    except Exception as e:
        raise ToolError(str(e)) from e


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, openWorldHint=False
    ),
)
async def ask_transcript(
    transcript_id: str,
    prompt: str,
    model: Optional[str] = None,
) -> str:
    """
    Run a prompt over a completed transcript using AssemblyAI's LLM Gateway.

    Use after transcribe() to summarize, extract action items, draft an email,
    answer questions about the recording, and similar.

    Args:
        transcript_id: ID of a completed transcript (from transcribe())
        prompt: What to do with the transcript, e.g. "Summarize in 3 bullets"
        model: Optional LLM Gateway model ID (defaults to LLM_MODEL env var)

    Returns:
        JSON string with the model's response
    """
    try:
        api_key = get_api_key()
        headers = {"Authorization": api_key}

        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.get(
                f"{TRANSCRIPT_ENDPOINT}/{transcript_id}", headers=headers
            )
            if response.status_code in (400, 404):
                raise ToolError(f"Transcript not found: {transcript_id}")
            response.raise_for_status()
            transcript = response.json()
            if transcript.get("status") != "completed":
                raise ToolError(f"Transcript is {transcript.get('status')}, not completed")

            response = await client.post(
                LLM_GATEWAY_ENDPOINT,
                headers=headers,
                json={
                    "model": model or DEFAULT_LLM_MODEL,
                    "max_tokens": 1500,
                    "messages": [{
                        "role": "user",
                        "content": f"{prompt}\n\nTranscript:\n{transcript.get('text', '')}",
                    }],
                },
            )
            if response.status_code != 200:
                raise ToolError(f"LLM Gateway error (HTTP {response.status_code}): {response.text[:300]}")

            answer = response.json()["choices"][0]["message"]["content"]
            return json.dumps({"transcript_id": transcript_id, "response": answer}, indent=2)

    except ToolError:
        raise
    except httpx.RequestError as e:
        raise ToolError(f"Network error: {str(e)}") from e
    except Exception as e:
        raise ToolError(str(e)) from e


def main():
    """Entry point for the MCP server."""
    # Log to stderr: over stdio, stdout is the JSON-RPC channel.
    if REMOTE:
        # Railway/cloud deployment - use streamable-http transport
        print(f"Starting MCP server with streamable-http transport on {host}:{port}", file=sys.stderr, flush=True)
        mcp.run(transport="streamable-http")
    else:
        # Local development - use stdio transport
        print("Starting MCP server with stdio transport", file=sys.stderr, flush=True)
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
