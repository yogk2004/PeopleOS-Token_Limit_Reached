# Mock IT / Admin / Finance / Directory APIs. Tiny image, no database.
FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir "fastapi==0.115.14" "uvicorn==0.34.3" "pydantic==2.11.7"
COPY . /app
EXPOSE 8100
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8100"]
