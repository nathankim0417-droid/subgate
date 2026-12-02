FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY pyproject.toml README.md plans.toml ./
COPY src ./src
RUN pip install --no-cache-dir --no-deps .

# Mount a volume at /data so the database survives restarts.
ENV DATABASE_URL=sqlite:////data/subgate.db
RUN useradd --create-home app && mkdir /data && chown app /data
USER app

EXPOSE 8000
CMD ["python", "-m", "subgate"]
