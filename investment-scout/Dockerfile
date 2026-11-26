FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd -m scout && mkdir -p /app/data && chown -R scout /app/data
USER scout
ENV SCOUT_MODE=research
EXPOSE 8000
CMD ["python", "-m", "scout.api.server"]
