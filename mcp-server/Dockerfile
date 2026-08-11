FROM python:3.12-slim
WORKDIR /app

RUN useradd --create-home --uid 1000 mcp
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ .
USER mcp

EXPOSE 8000
CMD ["python", "server.py"]
