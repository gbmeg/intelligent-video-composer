# Intelligent Video Composer - the web page. Python standard library only. Agent 2, 2026-12-17.
FROM python:3.12-slim
WORKDIR /app
COPY server.py page.html template_config.json /app/
COPY static/ /app/static/
ENV PYTHONUNBUFFERED=1
CMD ["python3", "-B", "/app/server.py"]
