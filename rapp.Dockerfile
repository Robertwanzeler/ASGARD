# Dockerfile para o plano de controle Python do ASGARD (sem /tmp compartilhado)
FROM python:3.12-slim

WORKDIR /app
COPY src/ /app/src/
COPY requirements-runtime.txt /app/requirements.txt
COPY config/ /app/config/
COPY scripts/ /app/scripts/

RUN pip install --no-cache-dir -r /app/requirements.txt && \
    mkdir -p /work/state /work/sockets /app/runs

# Variáveis de ambiente isoladas por slot/execução
ENV GREENRAN_STATE_DIR=/work/state
ENV GREENRAN_SOCKET_DIR=/work/sockets
ENV GREENRAN_PROJECT_DIR=/app
ENV GREENRAN_RUNS_DIR=/app/runs
ENV PYTHONPATH=/app:/app/src
ENV PYTHONUNBUFFERED=1
ENV OMP_NUM_THREADS=1
ENV MKL_NUM_THREADS=1
ENV OPENBLAS_NUM_THREADS=1
ENV TORCH_NUM_THREADS=1

CMD ["python3", "-V"]
