FROM python:3.12-slim
WORKDIR /api
COPY . .
RUN pip install --no-cache-dir .
CMD ["python", "-m", "app.worker"]
