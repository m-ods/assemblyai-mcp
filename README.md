## $\color{red}{\text{Replaced on September 29, 2026 by }}$: https://github.com/AssemblyAI/assemblyai-mcp



# AssemblyAI MCP Server

A Model Context Protocol (MCP) server that integrates with AssemblyAI's transcription API, enabling AI assistants to upload audio/video files and retrieve transcriptions.

## Features

- **File Upload**: Upload local audio/video files up to 2.2GB to AssemblyAI (local/stdio mode)
- **Transcription**: Transcribe uploaded files, public URLs, or files uploaded in ChatGPT, with automatic language detection
- **Speaker Diarization**: Identify and label different speakers in audio
- **Status Checking**: Poll for transcription status and retrieve results
- **Ask the Transcript**: Summarize, extract action items, or ask questions via AssemblyAI's LLM Gateway
- **ChatGPT Ready**: Tool annotations and `openai/fileParams` for the ChatGPT Apps SDK
- **Railway Deployment**: Easy deployment to Railway for remote access

## Prerequisites

- Python 3.10 or higher
- AssemblyAI API key (get one at [assemblyai.com/dashboard](https://www.assemblyai.com/dashboard))

## Installation

### Local Installation

1. Clone the repository:
```bash
git clone <repository-url>
cd assemblyai-mcp
```

2. Install the package:
```bash
pip install -e .
```

3. Set up your API key:
```bash
cp .env.example .env
# Edit .env and add your API key
export ASSEMBLYAI_API_KEY=your_api_key_here
```

### Using with Claude Desktop

Add to your Claude Desktop configuration (`~/Library/Application Support/Claude/claude_desktop_config.json` on macOS):

```json
{
  "mcpServers": {
    "assemblyai": {
      "command": "python",
      "args": ["-m", "assemblyai_mcp.server"],
      "env": {
        "ASSEMBLYAI_API_KEY": "your_api_key_here"
      }
    }
  }
}
```

## Tools

### 1. upload_file

Upload an audio or video file to AssemblyAI.

> Only available in local (stdio) mode. It reads from the disk of the machine running
> the server, so it is not registered on remote deployments; remote clients pass a URL
> or a ChatGPT file to `transcribe` instead.

**Parameters:**
- `file_path` (string, required): Path to the audio/video file

**Returns:**
```json
{
  "upload_url": "https://cdn.assemblyai.com/upload/...",
  "file_name": "audio.mp3",
  "file_size_mb": 5.23
}
```

**Example:**
```python
upload_file("/path/to/audio.mp3")
```

**Supported formats:** MP3, WAV, FLAC, MP4, WebM, OGG, and many others

### 2. transcribe

Submit a file for transcription and wait for completion.

**Parameters** (pass exactly one of `upload_url` or `file`):
- `upload_url` (string, optional): The URL returned from `upload_file()`, or any public audio/video URL
- `file` (object, optional): A file uploaded in ChatGPT (`download_url`, `file_id`, `mime_type`, `file_name`). ChatGPT fills this in automatically via `_meta["openai/fileParams"]`.
- `language_code` (string, optional): Language code ('en', 'es', 'fr', etc.). Auto-detected if not specified.
- `speaker_labels` (boolean, optional): Enable speaker diarization (default: false)

**Returns:**
```json
{
  "status": "completed",
  "transcript_id": "abc123",
  "text": "Hello, how are you?",
  "confidence": 0.95,
  "audio_duration": 120.5,
  "language_code": "en",
  "word_count": 150
}
```

**With speaker labels:**
```json
{
  "status": "completed",
  "transcript_id": "abc123",
  "text": "Speaker A: Hello. Speaker B: Hi there.",
  "utterances": [
    {
      "speaker": "A",
      "text": "Hello.",
      "start": 0,
      "end": 1000
    },
    {
      "speaker": "B",
      "text": "Hi there.",
      "start": 1500,
      "end": 2500
    }
  ]
}
```

Utterances include `speaker`, `text`, `start`, `end`, and `confidence`. Per-word data is omitted to keep responses small.

**On timeout (>10 minutes):**
```json
{
  "status": "timeout",
  "transcript_id": "abc123",
  "message": "Transcription still processing after 600s. Use get_transcript_status('abc123') to check later."
}
```

**Example:**
```python
# Basic transcription
transcribe("https://cdn.assemblyai.com/upload/...")

# With language and speakers
transcribe(
  "https://cdn.assemblyai.com/upload/...",
  language_code="es",
  speaker_labels=True
)
```

### 3. get_transcript_status

Get the status and results of a transcript by ID.

**Parameters:**
- `transcript_id` (string, required): The transcript ID

**Returns:**
```json
{
  "status": "completed",
  "transcript_id": "abc123",
  "text": "Full transcript text...",
  "confidence": 0.95,
  "audio_duration": 120.5,
  "language_code": "en",
  "word_count": 150
}
```

**Possible statuses:**
- `queued`: Waiting in queue
- `processing`: Transcription in progress
- `completed`: Transcription finished successfully
- `error`: Transcription failed

**Example:**
```python
get_transcript_status("abc123")
```

### 4. ask_transcript

Run a prompt over a completed transcript using [AssemblyAI's LLM Gateway](https://www.assemblyai.com/docs/llm-gateway).

**Parameters:**
- `transcript_id` (string, required): ID of a completed transcript
- `prompt` (string, required): What to do, e.g. "Summarize in 3 bullets" or "Draft a follow-up email"
- `model` (string, optional): LLM Gateway model ID. Defaults to the `LLM_MODEL` env var, or `claude-sonnet-4-5-20250929`.

**Returns:**
```json
{
  "transcript_id": "abc123",
  "response": "- Point one\n- Point two\n- Point three"
}
```

## Errors

Tool failures are returned as MCP errors (`isError: true`) with a readable message, so
clients and models can tell a failed call from a successful one.

## Usage Examples

### End-to-End Transcription

```python
# 1. Upload the file
result = upload_file("/Users/john/podcast.mp3")
upload_url = result["upload_url"]

# 2. Transcribe with speaker labels
transcript = transcribe(
  upload_url,
  speaker_labels=True
)

# 3. If timeout occurs, check status later
if transcript["status"] == "timeout":
  transcript_id = transcript["transcript_id"]
  # Wait a bit, then check
  transcript = get_transcript_status(transcript_id)
```

### Multi-Language Support

```python
# Spanish transcription
transcribe(upload_url, language_code="es")

# French transcription
transcribe(upload_url, language_code="fr")

# Auto-detect (default)
transcribe(upload_url)
```

## Railway Deployment

Deploy your MCP server to Railway for remote access:

### 1. Prepare Your Repository

Ensure your code is in a Git repository:
```bash
git init
git add .
git commit -m "Initial commit"
```

### 2. Deploy to Railway

1. Install Railway CLI:
```bash
npm install -g @railway/cli
```

2. Login and deploy:
```bash
railway login
railway init
railway up
```

3. Set environment variables in Railway dashboard:
```
ASSEMBLYAI_API_KEY=your_api_key_here
MCP_SECRET=a_long_random_string   # recommended, e.g. `openssl rand -hex 16`
LLM_MODEL=claude-sonnet-4-5-20250929  # optional, used by ask_transcript
```

A remote deployment spends on the configured API key for every caller. When `MCP_SECRET`
is set, the endpoint moves from `/mcp` to `/mcp/<MCP_SECRET>`, so knowing the host alone
isn't enough to use it. Treat the full URL like a credential.

### 3. Connect to Your Railway Server

The server speaks streamable HTTP at `/mcp` (or `/mcp/<MCP_SECRET>`). Point any MCP
client that supports remote servers at that URL:

```json
{
  "mcpServers": {
    "assemblyai": {
      "type": "http",
      "url": "https://your-app.up.railway.app/mcp/<MCP_SECRET>"
    }
  }
}
```

### 4. Connect from ChatGPT

In ChatGPT, enable developer mode, add a custom connector, and use the same URL
(`https://your-app.up.railway.app/mcp/<MCP_SECRET>`). You can then upload an audio or
video file in the chat and ask for a transcript: `transcribe` declares its `file`
parameter in `_meta["openai/fileParams"]`, so ChatGPT passes the upload's download URL
straight to AssemblyAI.

## Error Handling

The server provides clear error messages for common issues:

### File Errors
- `File not found: /path/to/file` - Check the file path
- `File is empty: /path/to/file` - File has no content
- `File exceeds 2.2GB limit` - Split or compress the file

### API Errors
- `Invalid API key` - Check your `ASSEMBLYAI_API_KEY` environment variable
- `Rate limit exceeded` - Wait or upgrade your plan
- `AssemblyAI service error` - Temporary service issue, try again

### Network Errors
- `Network error: ...` - Check your internet connection

## Development

### Running Tests

```bash
pip install -e ".[dev]"
pytest
```

### Local Testing

Test the server locally using the MCP Inspector:

```bash
npx @modelcontextprotocol/inspector python -m assemblyai_mcp.server
```

## API Rate Limits

AssemblyAI has the following rate limits:
- Free tier: 100 hours/month
- Pro tier: Unlimited (subject to fair use)

See [AssemblyAI pricing](https://www.assemblyai.com/pricing) for details.

## Supported File Formats

The server supports all formats that AssemblyAI accepts:
- Audio: MP3, WAV, FLAC, OGG, AAC, M4A, WMA, OPUS
- Video: MP4, WebM, MOV, AVI, FLV, MKV

Video files will have their audio extracted automatically.

## Security

- API keys are loaded from environment variables, never hardcoded
- `upload_file` (local disk access) is only exposed over stdio, never on remote deployments
- Optional `MCP_SECRET` path for remote deployments
- Files are validated before upload (size, existence, readability)
- All HTTP requests use HTTPS
- No file data is stored on the server (ephemeral processing only)

## Troubleshooting

### "ASSEMBLYAI_API_KEY environment variable is required"
Set your API key:
```bash
export ASSEMBLYAI_API_KEY=your_key_here
```

### "Invalid API key"
- Verify your API key at https://www.assemblyai.com/dashboard
- Check for typos or extra spaces
- Ensure the key is active and not expired

### "File exceeds 2.2GB limit"
Split your file or compress it:
```bash
# Split with ffmpeg
ffmpeg -i large_file.mp3 -f segment -segment_time 3600 -c copy output_%03d.mp3

# Compress with ffmpeg
ffmpeg -i input.mp3 -b:a 64k output.mp3
```

### Timeout After 10 Minutes
Long files may timeout. Use the returned `transcript_id` to check status:
```python
get_transcript_status("your_transcript_id")
```

## Contributing

Contributions are welcome! Please open an issue or submit a pull request.

## License

MIT License - see LICENSE file for details.

## Links

- [AssemblyAI API Documentation](https://www.assemblyai.com/docs)
- [Model Context Protocol](https://modelcontextprotocol.io)
- [FastMCP Documentation](https://github.com/jlowin/fastmcp)

## Support

- Issues: Open a GitHub issue
- Email: support@assemblyai.com (for API-related questions)
- Docs: https://www.assemblyai.com/docs
