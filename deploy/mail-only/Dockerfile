# Build using the repository root as the context, with this explicit Dockerfile.
# Same pinned Python base image as the existing OpenJarvis project.
FROM python:3.12.16-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df
WORKDIR /app
COPY deploy/mail-only/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --no-deps --only-binary=:all: -r requirements.txt && pip check
# Do not copy the full codebase, configuration, agent tools or secret files.
COPY src/openjarvis/server/dashboard_mail.py src/openjarvis/server/mail_only.py ./jarvis_mail/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "jarvis_mail.mail_only"]
