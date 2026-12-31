FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

# This build context is ONLY deploy/bitget-positions. No OpenJarvis runtime,
# shell/agent tools, source checkout, data or secrets are copied into the image.
COPY requirements.txt ./
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt
COPY app.py reader.py ./

USER 10001:10001
EXPOSE 10000
CMD ["python", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "10000", "--no-access-log", "--no-proxy-headers", "--log-level", "warning"]
