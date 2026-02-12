"""AssemblyAI MCP Server - Main implementation."""

import asyncio
import json
import os
from pathlib import Path
from typing import Optional

import httpx
from mcp.server.fastmcp import FastMCP

# Constants
BASE_URL = "https://api.assemblyai.com/v2"
UPLOAD_ENDPOINT = f"{BASE_URL}/upload"
TRANSCRIPT_ENDPOINT = f"{BASE_URL}/transcript"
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
# Use 0.0.0.0 if PORT is set (Railway/cloud), otherwise 127.0.0.1 (local)
host = "0.0.0.0" if os.getenv("PORT") else "127.0.0.1"
port = int(os.getenv("PORT", "8000"))

mcp = FastMCP(
    name="AssemblyAI",
    host=host,
    port=port,
    json_response=True,
    stateless_http=True,
)


@mcp.tool()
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
        return f"Error: {str(e)}"


@mcp.tool()
async def transcribe(
    upload_url: str,
    language_code: Optional[str] = None,
    speaker_labels: bool = False,
) -> str:
    """
    Submit a file for transcription and wait for completion.

    This tool submits an uploaded file (from upload_file()) for transcription
    and polls until the transcription is complete or times out (10 minutes).

    Args:
        upload_url: The URL returned from upload_file()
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

        # Submit transcription job
        transcript_id = await _submit_transcription(
            upload_url,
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
            response["utterances"] = result.get("utterances")

        # Include word-level data
        if result.get("words"):
            response["word_count"] = len(result.get("words"))
            # Don't include full words array to keep response manageable
            # Users can get it via get_transcript_status if needed

        return json.dumps(response, indent=2)

    except Exception as e:
        return f"Error: {str(e)}"


@mcp.tool()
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
                return "Error: Invalid API key"

            if response.status_code == 404:
                return f"Error: Transcript not found: {transcript_id}"

            if response.status_code != 200:
                return f"Error: Failed to get transcript (HTTP {response.status_code})"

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
                    response_data["utterances"] = result.get("utterances")

            elif status == "error":
                response_data["error"] = result.get("error", "Unknown error")
            else:
                # queued or processing
                response_data["message"] = f"Transcript is {status}"

            return json.dumps(response_data, indent=2)

    except httpx.RequestError as e:
        return f"Error: Network error: {str(e)}"
    except Exception as e:
        return f"Error: {str(e)}"


def main():
    """Entry point for the MCP server."""
    # Detect transport based on PORT environment variable
    if os.getenv("PORT"):
        # Railway/cloud deployment - use streamable-http transport
        print(f"Starting MCP server with streamable-http transport on {host}:{port}", flush=True)
        mcp.run(transport="streamable-http")
    else:
        # Local development - use stdio transport
        print("Starting MCP server with stdio transport", flush=True)
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
