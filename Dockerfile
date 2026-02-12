FROM python:3.12-slim

# Set working directory
WORKDIR /app

# Copy all files at once (no optimization issues)
COPY . .

# Install dependencies
RUN pip install --no-cache-dir --upgrade pip setuptools && \
    pip install --no-cache-dir .

# Expose port (Railway will set PORT env var)
EXPOSE 8000

# Start the server
CMD ["python", "-m", "assemblyai_mcp.server"]
