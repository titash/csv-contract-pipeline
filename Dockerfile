# One image with the GUI and all six engines.
#
#   docker build -t csv-contract-pipeline .
#   docker build --build-arg ENGINES=python -t csv-contract-pipeline:slim .
#
# ENGINES=all (default) adds Polars, DuckDB, the Rust binary and the C#
# binary, so the GUI's engine picker and "Compare engines" have them all.
# ENGINES=python keeps the image small: Python engines only.

ARG ENGINES=all

# ---- Rust engine ---------------------------------------------------------
FROM rust:1-slim-trixie AS rust
WORKDIR /src
COPY engines/rust/ .
RUN cargo build --release --locked \
    && strip target/release/csv-contract

# ---- C# engine: self-contained, so the final image needs no .NET -------
FROM mcr.microsoft.com/dotnet/sdk:10.0 AS csharp
ARG TARGETARCH
ENV DOTNET_CLI_TELEMETRY_OPTOUT=1
WORKDIR /src
COPY engines/csharp/CsvContract.csproj engines/csharp/Program.cs ./
RUN RID=$([ "$TARGETARCH" = "arm64" ] && echo linux-arm64 || echo linux-x64) \
    && dotnet publish -c Release -r "$RID" --self-contained \
       -p:PublishSingleFile=true -p:PublishTrimmed=true \
       -p:DebugType=none -o /out

# ---- Python app ------------------------------------------------------------
FROM python:3.13-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CSV_HOST=0.0.0.0 \
    CSV_PORT=8000 \
    CSV_OUT=/data
RUN useradd --create-home --uid 10001 app \
    && mkdir /data && chown app /data
WORKDIR /app
COPY requirements-db.txt requirements-engines.txt ./
RUN pip install --no-cache-dir -r requirements-db.txt

FROM base AS engines-python
FROM base AS engines-all
RUN pip install --no-cache-dir -r requirements-engines.txt
COPY --from=rust /src/target/release/csv-contract /opt/engines/csv-contract
COPY --from=csharp /out/CsvContract /opt/engines/CsvContract
ENV CSV_RUST_BIN=/opt/engines/csv-contract \
    CSV_CSHARP_BIN=/opt/engines/CsvContract

FROM engines-${ENGINES}
COPY --chown=app csv_contract/ csv_contract/
COPY --chown=app contracts/ contracts/
COPY --chown=app samples/ samples/
COPY --chown=app web/ web/
COPY --chown=app app.py .

USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
CMD ["python", "app.py"]
